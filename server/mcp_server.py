"""MCP server: exposes DaVinci Resolve tools to Claude. Talks only to the local bridge
(127.0.0.1, token from %LOCALAPPDATA%\\ResolveClaude\\bridge.json). No other network use."""
import json
import socket
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from protocol import CONFIG_FILE  # noqa: E402

from mcp.server.fastmcp import FastMCP  # noqa: E402

mcp = FastMCP("resolve-claude")


def call(op: str, **args):
    try:
        cfg = json.loads(CONFIG_FILE.read_text())
    except Exception:
        return {"ok": False, "error": "Bridge not running. In Resolve: Workspace > Scripts > Utility > resolve_bridge"}
    try:
        with socket.create_connection(("127.0.0.1", int(cfg["port"])), timeout=5) as s:
            s.settimeout(120)
            s.sendall((json.dumps({"token": cfg["token"], "op": op, "args": args}) + "\n").encode())
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(65536)
                if not chunk:
                    break
                buf += chunk
        return json.loads(buf.decode())
    except Exception as e:
        return {"ok": False, "error": "Cannot reach bridge (%s). Restart it from Resolve's Scripts menu." % e}


@mcp.tool()
def bridge_status() -> dict:
    """Resolve version, open project, current timeline and page. Call this first."""
    return call("status")


@mcp.tool()
def project_info() -> dict:
    """Current project name, timeline count, frame rate, resolution."""
    return call("project_info")


@mcp.tool()
def list_media() -> dict:
    """All clips in the media pool with ids, paths, fps, frames, bin."""
    return call("list_media")


@mcp.tool()
def list_timelines() -> dict:
    """All timelines in the project."""
    return call("list_timelines")


@mcp.tool()
def timeline_overview() -> dict:
    """Current timeline: every video/audio track with items (start/end frames, source offsets, clip ids) and markers."""
    return call("timeline_overview")


@mcp.tool()
def import_media(paths: list[str]) -> dict:
    """Import media files (absolute paths) into the media pool."""
    return call("import_media", paths=paths)


@mcp.tool()
def create_bin(name: str) -> dict:
    """Create a bin (folder) in the current media pool folder."""
    return call("create_bin", name=name)


@mcp.tool()
def create_timeline(name: str) -> dict:
    """Create an empty timeline and make it current."""
    return call("create_timeline", name=name)


@mcp.tool()
def duplicate_timeline(name: str = "") -> dict:
    """Duplicate the current timeline as a backup (stays on the original)."""
    return call("duplicate_timeline", name=name)


@mcp.tool()
def add_marker(frame: int, color: str = "Blue", name: str = "", note: str = "", duration: int = 1) -> dict:
    """Add a marker on the current timeline. frame is relative to timeline start."""
    return call("add_marker", frame=frame, color=color, name=name, note=note, duration=duration)


@mcp.tool()
def append_clips(clips: list[dict]) -> dict:
    """Place clips on the CURRENT timeline. Each: {clip: id-or-name, start, end (exclusive, source frames),
    track?, record? (timeline frame), media? (1=video only, 2=audio only)}."""
    return call("append_clips", clips=clips)


@mcp.tool()
def set_clip_transform(track: int, item_id: str, props: dict) -> dict:
    """Set Inspector values (Pan, Tilt, ZoomX, ZoomY, RotationAngle, Opacity, Crop*...) on a video timeline item; values are read back."""
    return call("set_clip_transform", track=track, item_id=item_id, props=props)


@mcp.tool()
def cut_between_cameras(track_a: int, track_b: int, segment_seconds: float = 4.0,
                        audio_from: str = "a", name: str = "") -> dict:
    """Alternate between two aligned video tracks every N seconds, building a NEW timeline.
    The original timeline is never modified. audio_from: 'a', 'b' or '' for none."""
    return call("cut_between_cameras", track_a=track_a, track_b=track_b,
                segment_seconds=segment_seconds, audio_from=audio_from, name=name)


@mcp.tool()
def edit_list_get() -> dict:
    """Export the current timeline as an edit list: per item kind, track, clip id/name, source start/end
    (source frames, end exclusive), record frame (relative to timeline start), duration."""
    return call("edit_list_get")


@mcp.tool()
def edit_list_build(name: str, items: list[dict], sequential: bool = True) -> dict:
    """Build a NEW timeline from an edit list (the way to 'cut', 'trim', reorder or remove sections; nothing existing
    changes). items: [{clip: id-or-name, start, end (source frames, end exclusive), track?, record? (timeline frame
    relative to start), media? (1=video only, 2=audio only)}]. sequential=True lays items without 'record' back to back
    per track. Verified by read-back (items_added)."""
    return call("edit_list_build", name=name, items=items, sequential=sequential)


@mcp.tool()
def set_retime_quality(track: int, item_id: str, process: str = "", motion: str = "") -> dict:
    """Set retime interpolation on a video timeline item. process: project|nearest|frame_blend|optical_flow.
    motion: project|standard_faster|standard_better|enhanced_faster|enhanced_better|speed_warp_better|speed_warp_faster
    (speed_warp is Studio only). The speed PERCENTAGE cannot be set by the API (do that in Resolve with R / Ctrl+R)."""
    args = {"track": track, "item_id": item_id}
    if process:
        args["process"] = process
    if motion:
        args["motion"] = motion
    return call("set_retime_quality", **args)


_VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".mxf", ".mts", ".m2ts"}


@mcp.tool()
def analyze_clips(paths: list[str], segment_seconds: float = 3.0, top: int = 2, out_dir: str = "") -> dict:
    """Shortlist the best clips and best segments in video files (READ-ONLY, local ffmpeg only, no network).
    Scores sharpness/exposure/motion/audio per second, avoids scene cuts, flags high-fps (slow-motion) clips,
    and writes a 12-frame contact sheet PNG per clip (sheet frame i is at i*sheet_interval_s seconds). The score is
    a proxy: ALWAYS look at the sheets before choosing."""
    import subprocess
    from protocol import APP_DIR
    files = []
    for p in paths:
        f = Path(p)
        if f.suffix.lower() not in _VIDEO_EXT or not f.is_file():
            return {"ok": False, "error": "Not an existing video file: %s" % p}
        files.append(str(f))
    if not files:
        return {"ok": False, "error": "No paths given"}
    out = Path(out_dir) if out_dir else APP_DIR / "analysis"
    out.mkdir(parents=True, exist_ok=True)
    tool = Path(__file__).resolve().parent.parent / "tools" / "analyze_clips.py"
    try:
        proc = subprocess.run([sys.executable, "-I", str(tool), str(out), *files, "--seg", str(segment_seconds),
                               "--top", str(int(top))], capture_output=True, text=True, timeout=1800)
    except Exception as e:
        return {"ok": False, "error": "Analyzer failed: %s (is ffmpeg on PATH?)" % e}
    rep_file = out / "report.json"
    if proc.returncode != 0 or not rep_file.exists():
        return {"ok": False, "error": (proc.stderr or proc.stdout)[-500:]}
    report = json.loads(rep_file.read_text(encoding="utf-8"))
    for r in report:
        r.pop("per_second", None)
    return {"ok": True, "result": {"out_dir": str(out), "clips_ranked_best_first": report}}


# ---- grading / stills / titles / render (bridge) ----
@mcp.tool()
def set_cdl(track: int, item_id: str, node_index: int = 1, slope: list[float] | float = 1.0,
            offset: list[float] | float = 0.0, power: list[float] | float = 1.0, saturation: float = 1.0) -> dict:
    """Apply an ASC CDL grade to a node of a video timeline item. slope (0-4, gain-like), offset (-1..1, lift-like),
    power (0.1-4, gamma-like): each 3 numbers [R,G,B] or one number; saturation 0-4. Resolve cannot read CDL back:
    verify with export_frame and look at the PNG."""
    return call("set_cdl", track=track, item_id=item_id, node_index=node_index, slope=slope, offset=offset,
                power=power, saturation=saturation)


@mcp.tool()
def set_lut(track: int, item_id: str, lut_path: str, node_index: int = 1) -> dict:
    """Apply a .cube/.3dl LUT file (e.g. from make_lut) to a node of a video timeline item; read back."""
    return call("set_lut", track=track, item_id=item_id, lut_path=lut_path, node_index=node_index)


@mcp.tool()
def copy_grade(src_track: int, src_item_id: str, dst: list[dict]) -> dict:
    """Copy one item's grade onto others. dst: [{track, item_id}]. Use for shot matching / one look across clips."""
    return call("copy_grade", src_track=src_track, src_item_id=src_item_id, dst=dst)


@mcp.tool()
def export_frame(frame: int = 0, name: str = "frame") -> dict:
    """Export one frame (relative to timeline start) of the current timeline as a PNG so you can LOOK at the result
    (grade, titles, transitions). Returns the file path; open it with an image viewer/Read."""
    return call("export_frame", frame=frame, name=name)


@mcp.tool()
def insert_title(text: str, frame: int = 0, title: str = "Text+") -> dict:
    """Insert a Fusion title (default Text+) at a timeline frame and try to set its text (best effort; check export_frame)."""
    return call("insert_title", text=text, frame=frame, title=title)


@mcp.tool()
def render(name: str, confirm: bool = False, format: str = "mp4", codec: str = "H.264", target_dir: str = "") -> dict:
    """Queue and start a render of the CURRENT timeline. Requires confirm=true: ask the user first. Returns a job_id for
    render_status. Default output folder: the ResolveClaude/renders app folder."""
    args = {"name": name, "confirm": confirm, "format": format, "codec": codec}
    if target_dir:
        args["target_dir"] = target_dir
    return call("render", **args)


@mcp.tool()
def render_status(job_id: str) -> dict:
    """Progress/status of a render job started with render."""
    return call("render_status", job_id=job_id)


# ---- local pre-render effects (ffmpeg; new files only; then import_media + edit_list_build) ----
def _fx(fn, *a, **k):
    from media_fx import FxError  # noqa: WPS433
    try:
        return {"ok": True, "result": fn(*a, **k)}
    except FxError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:  # ffmpeg missing, etc.
        return {"ok": False, "error": "%s (is ffmpeg on PATH?)" % e}


sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
import media_fx  # noqa: E402


@mcp.tool()
def make_slow_motion(src: str, start_seconds: float, end_seconds: float, speed_percent: float = 50.0,
                     timeline_fps: float = 30.0, interpolate: str = "auto") -> dict:
    """Render a NEW clip of src[start:end] at an exact speed (50 = half speed), muted. High-fps sources (e.g. 60 fps)
    give true slow motion; others use optical-flow (interpolate: auto|blend|none). Then import_media the returned path.
    Sources are never modified."""
    return _fx(media_fx.slow_motion, src, start_seconds, end_seconds, speed_percent, timeline_fps, interpolate)


@mcp.tool()
def make_speed_ramp(src: str, start_seconds: float, end_seconds: float, slow_start: float, slow_end: float,
                    speed_percent: float = 40.0, ease_seconds: float = 0.4, timeline_fps: float = 30.0) -> dict:
    """Render a NEW clip: normal speed, eased down to speed_percent between slow_start and slow_end (source seconds),
    eased back to normal. Needs start <= slow_start-ease < slow_end <= end-ease. Muted. Then import_media the path."""
    return _fx(media_fx.speed_ramp, src, start_seconds, end_seconds, slow_start, slow_end, speed_percent,
               ease_seconds, timeline_fps)


@mcp.tool()
def make_transition_clip(clip_a: str, a_out_seconds: float, clip_b: str, b_in_seconds: float, kind: str = "dissolve",
                         duration: float = 0.5, fps: float = 30.0) -> dict:
    """Render a transition clip blending the last `duration` s before A's out point into B from its in point. kinds: dissolve,
    fadeblack, fadewhite, wipeleft, wiperight, slideleft, slideright, slideup, circleopen, circleclose, pixelize,
    zoomin, radial, smoothleft, horzopen, distance. The result says where to trim A and B so the edit list is
    A[..place_A_until] + this clip + B[place_B_from..]."""
    return _fx(media_fx.transition, clip_a, a_out_seconds, clip_b, b_in_seconds, kind, duration, fps)


@mcp.tool()
def process_audio(src: str, preset: str = "dialogue", target_lufs: float = -14.0, music: str = "",
                  music_db: float = -18.0) -> dict:
    """Render a NEW file with processed audio (video copied untouched). preset: normalize | dialogue (high-pass 100 Hz,
    light denoise, 3:1 compression, de-ess, loudness) | music_duck (src = voice, music = bed ducked under it). Reports
    before/after LUFS and true peak. Then import_media the returned path."""
    return _fx(media_fx.audio_fx, src, preset, target_lufs, music or None, music_db)


@mcp.tool()
def measure_loudness(path: str) -> dict:
    """Integrated loudness (LUFS), true peak and LRA of a file's audio (read-only)."""
    def run(p):
        r = media_fx.loudness(p)
        return {k: v for k, v in r.items() if k != "_raw"}
    return _fx(run, path)


@mcp.tool()
def make_lut(look: str, strength: float = 1.0) -> dict:
    """Write a NEW .cube LUT of our own formulas. looks: teal_orange, warm_golden, bleach_bypass, film_fade, cool_clean,
    bw_contrast. strength 0-1. Apply with set_lut, or preview with preview_look."""
    return _fx(media_fx.make_lut, look, strength)


@mcp.tool()
def preview_look(image_or_video: str, lut_path: str, at_seconds: float = 1.0) -> dict:
    """Apply a .cube LUT to one frame and write a PNG so a look can be judged before touching the timeline."""
    return _fx(media_fx.preview_look, image_or_video, lut_path, at_seconds)


@mcp.tool()
def backup_project() -> dict:
    """Export the current project as a .drp backup under %LOCALAPPDATA%\\ResolveClaude\\backups."""
    return call("backup_project")


@mcp.tool()
def set_project_resolution(width: int, height: int) -> dict:
    """Set the current project's timeline resolution (e.g. 1080 x 1920 for vertical). Only works while the project
    has no timelines. Read back."""
    return call("set_project_resolution", width=width, height=height)


@mcp.tool()
def save_project() -> dict:
    """Save the current project (same as Ctrl+S)."""
    return call("save_project")


if __name__ == "__main__":
    mcp.run()
