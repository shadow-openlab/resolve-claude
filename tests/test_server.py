"""MCP server layer: tool registry and the bridge-down error path (no Resolve needed)."""
import asyncio, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
import mcp_server  # noqa: E402

EXPECTED = {"bridge_status", "project_info", "list_media", "list_timelines", "timeline_overview",
            "import_media", "create_bin", "create_timeline", "duplicate_timeline", "add_marker",
            "append_clips", "set_clip_transform", "cut_between_cameras", "backup_project",
            "edit_list_get", "edit_list_build", "set_retime_quality", "analyze_clips",
            "set_cdl", "set_lut", "copy_grade", "export_frame", "insert_title", "render", "render_status",
            "make_slow_motion", "make_speed_ramp", "make_transition_clip", "process_audio", "measure_loudness",
            "make_lut", "preview_look", "set_project_resolution", "save_project"}


class ServerTests(unittest.TestCase):
    def test_registered_tools(self):
        tools = asyncio.run(mcp_server.mcp.list_tools())
        names = {t.name for t in tools}
        self.assertEqual(names, EXPECTED)
        for t in tools:
            self.assertTrue(t.description, "tool %s has no description" % t.name)

    def test_bridge_down_gives_actionable_error(self):
        orig = mcp_server.CONFIG_FILE
        mcp_server.CONFIG_FILE = ROOT / "tests" / "definitely_missing.json"
        try:
            r = mcp_server.call("status")
        finally:
            mcp_server.CONFIG_FILE = orig
        self.assertFalse(r["ok"]); self.assertIn("resolve_bridge", r["error"])

    def test_analyze_clips_rejects_bad_paths(self):
        r = mcp_server.analyze_clips([r"C:\definitely\missing.mp4"])
        self.assertFalse(r["ok"])
        r = mcp_server.analyze_clips([str(Path(__file__))])      # exists but not a video extension
        self.assertFalse(r["ok"])

    @unittest.skipUnless(shutil.which("ffmpeg"), "ffmpeg not installed")
    def test_analyze_clips_end_to_end(self):
        with tempfile.TemporaryDirectory() as d:
            clip = Path(d) / "t.mp4"
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=duration=4:size=320x240:rate=30",
                            "-f", "lavfi", "-i", "sine=frequency=440:duration=4", "-shortest", "-pix_fmt", "yuv420p", str(clip)],
                           check=True)
            r = mcp_server.analyze_clips([str(clip)], segment_seconds=2.0, top=1, out_dir=str(Path(d) / "out"))
            self.assertTrue(r["ok"], r)
            c = r["result"]["clips_ranked_best_first"][0]
            self.assertEqual(c["fps"], 30.0); self.assertTrue(c["has_audio"])
            self.assertEqual(len(c["best_segments"]), 1)
            self.assertTrue(Path(c["sheet"]).exists())
            self.assertNotIn("per_second", c)


if __name__ == "__main__":
    unittest.main()
