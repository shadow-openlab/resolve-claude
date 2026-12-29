"""Behavioural tests for every bridge op, against the fake Resolve (see harness.py).
Run: .venv\\Scripts\\python.exe -I -m unittest discover -s tests -v"""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent))
from harness import RunningBridge, Clip

S = 108000  # fake timeline start frame


class Ops(unittest.TestCase):
    def setUp(self):
        self.b = RunningBridge()
        pool = self.b.resolve.proj.pool
        self.A, self.B = Clip("camA.mp4", 600), Clip("camB.mp4", 600)
        self.V = Clip("silent.mp4", 300, audio=False)
        pool.root.clips += [self.A, self.B, self.V]

    def tearDown(self): self.b.stop()

    # ---- read-only
    def test_read_ops(self):
        self.assertEqual(self.b.result("project_info")["resolution"], "1920x1080")
        media = self.b.result("list_media")
        self.assertEqual({m["name"] for m in media}, {"camA.mp4", "camB.mp4", "silent.mp4"})
        self.assertEqual(self.b.result("list_timelines")[0]["name"], "Timeline 1")
        ov = self.b.result("timeline_overview")
        self.assertEqual(len(ov["video"]), 1)

    # ---- append_clips
    def test_append_exclusive_end_and_audio(self):
        r = self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 90}])
        self.assertTrue(r["ok"]); self.assertEqual(r["items_added"], 2)
        ov = self.b.result("timeline_overview")
        it = ov["video"][0]["items"][0]
        self.assertEqual(it["end"] - it["start"], 90)
        self.assertEqual(len(ov["audio"][0]["items"]), 1)

    def test_append_creates_missing_track_regression(self):
        """Regression: clips aimed at a non-existent track used to vanish while ok:true was returned."""
        r = self.b.result("append_clips", clips=[{"clip": "camB.mp4", "start": 0, "end": 60,
                                                  "track": 2, "record": S, "media": 1}])
        self.assertTrue(r["ok"], r)
        ov = self.b.result("timeline_overview")
        self.assertEqual(len(ov["video"]), 2)
        self.assertEqual(len(ov["video"][1]["items"]), 1)

    def test_append_detects_silent_drop(self):
        """If Resolve places nothing, ok must be False (read-back, not the handle count)."""
        pool = self.b.resolve.proj.pool
        orig = pool.AppendToTimeline
        pool.AppendToTimeline = lambda infos: [object() for _ in infos]  # handles, nothing placed
        try:
            r = self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 30}])
        finally:
            pool.AppendToTimeline = orig
        self.assertFalse(r["ok"]); self.assertEqual(r["items_added"], 0)

    def test_append_unknown_clip_errors(self):
        self.assertFalse(self.b.call("append_clips", clips=[{"clip": "nope", "start": 0, "end": 5}])["ok"])

    def test_append_audio_track_created(self):
        r = self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 30,
                                                  "track": 2, "media": 2}])
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(self.b.result("timeline_overview")["audio"]), 2)

    # ---- transforms
    def test_transform_readback_and_whitelist(self):
        self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 60}])
        item = self.b.result("timeline_overview")["video"][0]["items"][0]["id"]
        r = self.b.result("set_clip_transform", track=1, item_id=item, props={"ZoomX": 1.2, "Pan": 10})
        self.assertTrue(r["ZoomX"]["ok"] and r["Pan"]["ok"])
        self.assertFalse(self.b.call("set_clip_transform", track=1, item_id=item, props={"Foo": 1})["ok"])
        self.assertFalse(self.b.call("set_clip_transform", track=1, item_id="missing", props={"Pan": 1})["ok"])

    # ---- markers / bins / timelines / import / backup
    def test_marker_bin_timeline_duplicate(self):
        self.assertTrue(self.b.result("add_marker", frame=5, color="Green")["present"])
        self.assertTrue(self.b.result("create_bin", name="b1")["ok"])
        self.assertTrue(self.b.result("create_timeline", name="T2")["ok"])
        self.assertEqual(self.b.result("status")["timeline"], "T2")
        self.assertFalse(self.b.result("create_timeline", name="T2")["ok"])  # name in use
        d = self.b.result("duplicate_timeline", name="T2 copy")
        self.assertTrue(d["ok"])
        self.assertEqual(self.b.result("status")["timeline"], "T2")  # stays on original

    def test_import_media(self):
        f = Path(self.b.tmp.name) / "x.mp4"; f.write_bytes(b"x")
        r = self.b.result("import_media", paths=[str(f)])
        self.assertTrue(r["ok"] and r["imported"] == 1)
        self.assertFalse(self.b.call("import_media", paths=[str(f), "C:\\nope.mp4"])["ok"])

    def test_backup(self):
        r = self.b.result("backup_project")
        self.assertTrue(r["ok"] and Path(r["path"]).exists())

    # ---- project settings
    def test_set_resolution_only_on_empty_project(self):
        proj = self.b.resolve.proj
        self.assertFalse(self.b.call("set_project_resolution", width=1080, height=1920)["ok"])  # has a timeline
        proj.timelines.clear()
        self.assertFalse(self.b.call("set_project_resolution", width=10, height=1920)["ok"])
        r = self.b.result("set_project_resolution", width=1080, height=1920)
        self.assertTrue(r["ok"]); self.assertEqual(r["resolution"], "1080x1920")
        self.assertEqual(self.b.result("project_info")["resolution"], "1080x1920")

    def test_set_resolution_detects_ignored_setting(self):
        proj = self.b.resolve.proj
        proj.timelines.clear()
        proj.SetSetting = lambda k, v: True  # accepted but not applied
        self.assertFalse(self.b.result("set_project_resolution", width=1080, height=1920)["ok"])

    def test_save_project(self):
        self.assertTrue(self.b.result("save_project")["ok"])
        self.assertTrue(self.b.resolve.saved)

    # ---- cut_between_cameras
    def _two_cams(self, frames=120):
        self.b.result("append_clips", clips=[
            {"clip": "camA.mp4", "start": 0, "end": frames, "track": 1, "record": S},
            {"clip": "camB.mp4", "start": 0, "end": frames, "track": 2, "record": S, "media": 1}])

    def test_cut_between_cameras_alternates_and_keeps_original(self):
        self._two_cams()
        before = self.b.result("timeline_overview")
        r = self.b.result("cut_between_cameras", track_a=1, track_b=2, segment_seconds=1.0,
                          audio_from="a", name="cut1")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["segments_planned"], 4)
        new = self.b.result("timeline_overview")
        names = [i["clip_name"] for i in new["video"][0]["items"]]
        self.assertEqual(names, ["camA.mp4", "camB.mp4", "camA.mp4", "camB.mp4"])
        spans = [(i["start"] - S, i["end"] - S) for i in new["video"][0]["items"]]
        self.assertEqual(spans, [(0, 30), (30, 60), (60, 90), (90, 120)])
        self.assertEqual(len(new["audio"][0]["items"]), 1)
        orig = [t for t in self.b.resolve.proj.timelines if t.name == "Timeline 1"][0]
        self.assertEqual(sum(len(t) for t in orig.tracks["video"]), 2)  # original untouched
        self.assertEqual(before["name"], "Timeline 1")

    def test_cut_between_cameras_needs_both_tracks(self):
        self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 60}])
        self.assertFalse(self.b.call("cut_between_cameras", track_a=1, track_b=2)["ok"])

    def test_delete_items_removes_only_named_and_empty_tracks(self):
        self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 60, "media": 1},
                                             {"clip": "camB.mp4", "start": 0, "end": 30, "track": 2, "media": 1}])
        v = self.b.result("timeline_overview")["video"]
        keep, drop = v[0]["items"][0]["id"], v[1]["items"][0]["id"]
        self.assertFalse(self.b.call("delete_items", ids=[])["ok"])
        self.assertFalse(self.b.call("delete_items", ids=[drop, "nope"])["ok"])   # nothing removed on a bad id
        r = self.b.result("delete_items", ids=[drop], remove_empty_video_tracks=True)
        self.assertEqual((r["deleted"], r["removed_tracks"], r["ok"]), (1, [2], True))
        v = self.b.result("timeline_overview")["video"]
        self.assertEqual([i["id"] for t in v for i in t["items"]], [keep])

    # ---- edit lists
    def test_edit_list_build_sequential_and_roundtrip(self):
        items = [{"clip": "camA.mp4", "start": 30, "end": 90},
                 {"clip": "camB.mp4", "start": 100, "end": 130},
                 {"clip": "camA.mp4", "start": 200, "end": 260}]
        r = self.b.result("edit_list_build", name="E1", items=items)
        self.assertTrue(r["ok"], r); self.assertEqual(r["total_frames"], 150)
        self.assertEqual(self.b.result("status")["timeline"], "E1")
        lst = self.b.result("edit_list_get")
        vids = [i for i in lst["items"] if i["kind"] == "video"]
        self.assertEqual([(i["clip_name"], i["start"], i["end"], i["record"]) for i in vids],
                         [("camA.mp4", 30, 90, 0), ("camB.mp4", 100, 130, 60), ("camA.mp4", 200, 260, 90)])
        self.assertEqual(len([i for i in lst["items"] if i["kind"] == "audio"]), 3)

    def test_edit_list_build_validates_before_creating(self):
        n = len(self.b.resolve.proj.timelines)
        self.assertFalse(self.b.call("edit_list_build", name="E2", items=[{"clip": "nope", "start": 0, "end": 5}])["ok"])
        self.assertFalse(self.b.call("edit_list_build", name="E2", items=[{"clip": "camA.mp4", "start": 9, "end": 9}])["ok"])
        self.assertFalse(self.b.call("edit_list_build", name="E2", items=[])["ok"])
        self.assertEqual(len(self.b.resolve.proj.timelines), n)   # no half-built timeline left behind

    def test_edit_list_build_name_in_use_and_original_untouched(self):
        self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 30}])
        self.assertFalse(self.b.call("edit_list_build", name="Timeline 1",
                                     items=[{"clip": "camA.mp4", "start": 0, "end": 5}])["ok"])
        orig = self.b.resolve.proj.timelines[0]
        self.assertEqual(sum(len(t) for t in orig.tracks["video"]), 1)

    def test_edit_list_build_two_tracks_explicit_record(self):
        r = self.b.result("edit_list_build", name="E3", items=[
            {"clip": "camA.mp4", "start": 0, "end": 60, "track": 1},
            {"clip": "camB.mp4", "start": 0, "end": 60, "track": 2, "media": 1}])
        self.assertTrue(r["ok"], r)
        ov = self.b.result("timeline_overview")
        self.assertEqual([len(t["items"]) for t in ov["video"]], [1, 1])
        self.assertEqual(ov["video"][1]["items"][0]["start"], S)

    # ---- retime quality
    def test_set_retime_quality(self):
        self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 60}])
        item = self.b.result("timeline_overview")["video"][0]["items"][0]["id"]
        r = self.b.result("set_retime_quality", track=1, item_id=item, process="optical_flow", motion="enhanced_better")
        self.assertTrue(r["RetimeProcess"]["ok"] and r["MotionEstimation"]["ok"])
        self.assertEqual(r["RetimeProcess"]["value"], 3)
        self.assertFalse(self.b.call("set_retime_quality", track=1, item_id=item, process="bogus")["ok"])
        self.assertFalse(self.b.call("set_retime_quality", track=1, item_id=item)["ok"])
        self.assertFalse(self.b.call("set_retime_quality", track=1, item_id="missing", process="nearest")["ok"])

    # ---- grading
    def _item(self):
        self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 60}])
        return self.b.result("timeline_overview")["video"][0]["items"][0]["id"]

    def test_set_cdl_and_validation(self):
        item = self._item()
        r = self.b.result("set_cdl", track=1, item_id=item, node_index=2, slope=[1.1, 1.0, 0.9], offset=-0.02,
                          power=[1, 1, 1.05], saturation=1.2)
        self.assertTrue(r["ok"]); self.assertEqual(r["cdl"]["NodeIndex"], "2")
        self.assertEqual(r["cdl"]["Slope"], "1.1000 1.0000 0.9000"); self.assertEqual(r["cdl"]["Offset"], "-0.0200 -0.0200 -0.0200")
        for bad in ({"slope": 9}, {"offset": [0, 0]}, {"power": 0}, {"saturation": -1}, {"node_index": 5}):
            self.assertFalse(self.b.call("set_cdl", track=1, item_id=item, **bad)["ok"], bad)
        self.assertFalse(self.b.call("set_cdl", track=1, item_id="missing")["ok"])

    def test_set_lut_requires_real_cube_and_reads_back(self):
        item = self._item()
        lut = Path(self.b.tmp.name) / "x.cube"; lut.write_text("LUT_3D_SIZE 2")
        r = self.b.result("set_lut", track=1, item_id=item, lut_path=str(lut), node_index=1)
        self.assertTrue(r["ok"]); self.assertEqual(r["lut"], str(lut))
        self.assertFalse(self.b.call("set_lut", track=1, item_id=item, lut_path=str(lut) + ".missing")["ok"])
        (Path(self.b.tmp.name) / "x.txt").write_text("x")
        self.assertFalse(self.b.call("set_lut", track=1, item_id=item, lut_path=str(Path(self.b.tmp.name) / "x.txt"))["ok"])

    def test_copy_grade(self):
        self.b.result("append_clips", clips=[{"clip": "camA.mp4", "start": 0, "end": 30}, {"clip": "camB.mp4", "start": 0, "end": 30}])
        its = self.b.result("timeline_overview")["video"][0]["items"]
        r = self.b.result("copy_grade", src_track=1, src_item_id=its[0]["id"], dst=[{"track": 1, "item_id": its[1]["id"]}])
        self.assertTrue(r["ok"] and r["copied_to"] == 1)

    # ---- stills / titles / render
    def test_export_frame(self):
        self._item()
        r = self.b.result("export_frame", frame=15, name="../evil name")
        self.assertTrue(r["ok"]); self.assertEqual(r["timecode"], "01:00:00:15")
        self.assertTrue(Path(r["path"]).exists())
        self.assertEqual(Path(r["path"]).parent, self.b.app / "frames")        # name cannot escape the folder
        self.assertEqual(self.b.resolve.proj.cur.tc, "01:00:00:15")

    def test_insert_title_sets_text(self):
        r = self.b.result("insert_title", text="Hello", frame=30)
        self.assertTrue(r["ok"] and r["text_set"], r)

    def test_render_needs_confirm_and_valid_format(self):
        self.assertFalse(self.b.call("render", name="x")["ok"])
        self.assertFalse(self.b.call("render", name="x", confirm=False)["ok"])
        self.assertFalse(self.b.call("render", name="x", confirm=True, format="nope")["ok"])
        self.assertFalse(self.b.call("render", name="x", confirm=True, codec="nope")["ok"])
        self.assertIsNone(getattr(self.b.resolve.proj, "started", None))      # nothing started without a valid confirm
        r = self.b.result("render", name="my out", confirm=True)
        self.assertTrue(r["ok"] and r["job_id"] == "job-1" and r["codec"] == "H264" and r["format"] == "mp4")
        self.assertEqual(self.b.resolve.proj.render_settings["CustomName"], "my out")
        self.assertTrue(self.b.result("render_status", job_id="job-1")["status"]["JobStatus"] == "Complete")


if __name__ == "__main__":
    unittest.main()
