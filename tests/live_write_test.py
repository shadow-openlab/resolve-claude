"""OPT-IN live test against REAL Resolve through the running bridge.
Additive only: creates timelines/bins named ZZ_TEST_*, imports generated/derived files, writes frames. Deletes nothing.
Backs up the project first. Run on a scratch project:
    .venv\\Scripts\\python.exe -I tests\\live_write_test.py <clip-A> <clip-B> [--render]
clip-A/B: two ~4 s+ clips (same fps, with audio). --render also queues a tiny render of a test timeline (needs your OK).
"""
import os, re, subprocess, sys, tempfile, time
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "server"))
import mcp_server as m  # noqa: E402

fails, warns = [], []


def check(label, cond, detail=""):
    print(("PASS " if cond else "FAIL ") + label, "" if cond else detail)
    if not cond:
        fails.append(label)


def warn(label, detail=""):
    print("WARN " + label, detail)
    warns.append(label)


def res(op, **a):
    r = m.call(op, **a)
    if not r.get("ok"):
        print("  call failed:", op, str(r.get("error"))[:300]); return None
    return r["result"]


def tool(fn, **a):
    r = fn(**a)
    if not r.get("ok"):
        print("  tool failed:", fn.__name__, str(r.get("error"))[:300]); return None
    return r["result"]


def stats(png):
    """YAVG and SATAVG of an image via ffmpeg signalstats."""
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(png), "-vf",
                        "signalstats,metadata=print:file=-", "-f", "null", "-"], capture_output=True, text=True)
    g = lambda k: float(re.search(r"lavfi\.signalstats\.%s=([0-9.]+)" % k, p.stdout).group(1))
    return g("YAVG"), g("SATAVG")


def frames(item):
    return item["end"] - item["start"]


def main(a_path, b_path, do_render):
    st = res("status"); check("bridge status", bool(st), st)
    check("backup", (res("backup_project") or {}).get("ok"))
    tmp = Path(tempfile.mkdtemp(prefix="zz_live_"))
    ids = {}
    for p in (a_path, b_path):
        r = res("import_media", paths=[p]); check("import " + os.path.basename(p), bool(r and r["ok"]), r)
        ids[p] = r["clips"][0]["id"] if r and r["clips"] else None
    A, B = ids[a_path], ids[b_path]
    tag = time.strftime("%H%M%S")

    # --- core editing
    check("create_timeline", (res("create_timeline", name="ZZ_TEST_%s" % tag) or {}).get("ok"))
    S = res("timeline_overview")["start_frame"]
    r = res("append_clips", clips=[{"clip": A, "start": 0, "end": 60}]); check("append A", r and r["ok"], r)
    r = res("append_clips", clips=[{"clip": B, "start": 0, "end": 60, "track": 2, "record": S, "media": 1}])
    check("append B on new track 2", r and r["ok"], r)
    ov = res("timeline_overview")
    check("two video tracks populated", len(ov["video"]) >= 2 and all(t["items"] for t in ov["video"][:2]), ov["video"])
    t = res("set_clip_transform", track=1, item_id=ov["video"][0]["items"][0]["id"], props={"ZoomX": 1.1, "ZoomY": 1.1})
    check("transform read-back", t and all(v["ok"] for v in t.values()), t)
    mk = res("add_marker", frame=10, color="Blue", name="zz"); check("marker", mk and mk["present"], mk)
    cut = res("cut_between_cameras", track_a=1, track_b=2, segment_seconds=0.5, audio_from="a", name="ZZ_TEST_cut_%s" % tag)
    check("cut_between_cameras", cut and cut["ok"], cut)
    check("duplicate_timeline", (res("duplicate_timeline", name="ZZ_TEST_dup_%s" % tag) or {}).get("ok"))
    check("create_bin", (res("create_bin", name="ZZ_TEST_bin_%s" % tag) or {}).get("ok"))

    # --- edit list build + retime quality
    eb = res("edit_list_build", name="ZZ_TEST_edl_%s" % tag, items=[
        {"clip": A, "start": 10, "end": 40}, {"clip": B, "start": 20, "end": 50}, {"clip": A, "start": 60, "end": 90}])
    check("edit_list_build", eb and eb["ok"] and eb["total_frames"] == 90, eb)
    el = res("edit_list_get")
    vids = [i for i in (el or {"items": []})["items"] if i["kind"] == "video"]
    check("edit_list_get round-trip", [(i["start"], i["end"], i["record"]) for i in vids] ==
          [(10, 40, 0), (20, 50, 30), (60, 90, 60)], vids)
    ov2 = res("timeline_overview")
    first = ov2["video"][0]["items"][0]["id"]
    rq = res("set_retime_quality", track=1, item_id=first, process="optical_flow", motion="enhanced_better")
    check("set_retime_quality read-back", rq and all(v["ok"] for v in rq.values()), rq)

    # --- grading, verified by exporting frames and measuring them
    f0 = res("export_frame", frame=15, name="zz_before_%s" % tag)
    check("export_frame", f0 and f0["ok"], f0)
    if f0 and f0["ok"]:
        y0, s0 = stats(f0["path"])
        c = res("set_cdl", track=1, item_id=first, node_index=1, slope=[1.7, 1.7, 1.7], offset=0.0, power=1.0, saturation=1.0)
        check("set_cdl accepted", c and c["ok"], c)
        f1 = res("export_frame", frame=15, name="zz_cdl_%s" % tag)
        y1, _ = stats(f1["path"]) if f1 and f1["ok"] else (y0, 0)
        check("CDL slope 1.7 brightened the frame (%.1f -> %.1f)" % (y0, y1), y1 > y0 + 5)
        lut = tool(m.make_lut, look="bw_contrast", strength=1.0)
        sl = res("set_lut", track=1, item_id=first, lut_path=lut["path"], node_index=1) if lut else None
        check("set_lut applied + read back", sl and sl["ok"], sl)
        f2 = res("export_frame", frame=15, name="zz_lut_%s" % tag)
        if f2 and f2["ok"]:
            _, s2 = stats(f2["path"])
            check("B&W LUT removed colour (sat %.1f -> %.1f)" % (s0, s2), s2 < max(3.0, s0 * 0.25))
    cg = res("copy_grade", src_track=1, src_item_id=first, dst=[{"track": 1, "item_id": ov2["video"][0]["items"][1]["id"]}])
    check("copy_grade", cg and cg["ok"], cg)

    # --- slow motion / transition / audio pre-renders, placed by edit list, verified by frame counts
    hi = tmp / "hi60.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=duration=4:size=640x360:rate=60",
                    "-pix_fmt", "yuv420p", str(hi)], check=True)
    sm = tool(m.make_slow_motion, src=str(hi), start_seconds=0.5, end_seconds=2.5, speed_percent=50)
    check("make_slow_motion (4.0 s expected)", sm and abs(sm["duration"] - 4.0) < 0.15, sm)
    if sm:
        imp = res("import_media", paths=[sm["path"]])
        check("import slow-mo clip", imp and imp["ok"], imp)
        n = imp["clips"][0]["frames"] if imp else "0"
        eb2 = res("edit_list_build", name="ZZ_TEST_slow_%s" % tag, items=[{"clip": imp["clips"][0]["id"], "start": 0, "end": int(n)}]) if imp else None
        check("slow-mo clip placed (%s frames)" % n, eb2 and eb2["ok"], eb2)
    tr = tool(m.make_transition_clip, clip_a=a_path, a_out_seconds=3.0, clip_b=b_path, b_in_seconds=0.5, kind="dissolve", duration=0.5)
    check("make_transition_clip (0.5 s)", tr and abs(tr["duration"] - 0.5) < 0.1, tr)
    if tr:
        imp = res("import_media", paths=[tr["path"]])
        fps = 30
        a_end = int(round(tr["place_A_until_seconds"] * fps)); b_start = int(round(tr["place_B_from_seconds"] * fps))
        tf = int(imp["clips"][0]["frames"]) if imp else 0
        eb3 = res("edit_list_build", name="ZZ_TEST_trans_%s" % tag, items=[
            {"clip": A, "start": 0, "end": a_end}, {"clip": imp["clips"][0]["id"], "start": 0, "end": tf},
            {"clip": B, "start": b_start, "end": b_start + 30}]) if imp else None
        check("A + transition + B built (%d frames)" % (a_end + tf + 30), eb3 and eb3["ok"] and eb3["total_frames"] == a_end + tf + 30, eb3)
        mid = a_end + tf // 2
        fr = res("export_frame", frame=mid, name="zz_trans_%s" % tag)
        check("transition frame exported", fr and fr["ok"], fr)
    au = tool(m.process_audio, src=a_path, preset="normalize", target_lufs=-14.0)
    check("process_audio normalize to -14 LUFS", au and abs(au["after_lufs"] + 14.0) < 1.0, au)
    if au:
        imp = res("import_media", paths=[au["path"]]); check("import processed audio file", imp and imp["ok"], imp)

    # --- titles (best effort) and render (opt-in)
    ti = res("insert_title", text="ZZ TEST", frame=0)
    if ti and ti.get("text_set"):
        check("insert_title with text", True)
    elif ti:
        warn("insert_title inserted but text could not be set", ti)
    else:
        warn("insert_title not available on this build")
    check("render refuses without confirm", m.call("render", name="x").get("ok") is False or
          m.call("render", name="x")["ok"] is False)
    if do_render:
        rr = res("render", name="zz_live_%s" % tag, confirm=True)
        check("render started", rr and rr["ok"], rr)
        if rr:
            for _ in range(120):
                s = res("render_status", job_id=rr["job_id"])
                if s and not s["in_progress"]:
                    break
                time.sleep(1)
            check("render finished", s and "Complete" in str(s["status"]), s)
    print("\n%d failure(s), %d warning(s)" % (len(fails), len(warns)))
    return 1 if fails else 0


if __name__ == "__main__":
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    if len(args) != 2:
        sys.exit(__doc__)
    sys.exit(main(os.path.normpath(args[0]), os.path.normpath(args[1]), "--render" in sys.argv))
