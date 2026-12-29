# -*- coding: utf-8 -*-
"""
Claude <-> DaVinci Resolve bridge. Runs INSIDE Resolve (Workspace > Scripts > Utility).

Security: binds 127.0.0.1 only, random per-session token, whitelisted ops only,
no eval/exec. Every call is logged to %LOCALAPPDATA%\\ResolveClaude\\oplog.jsonl.
Blocking loop on the script's main thread (Resolve kills background threads).
Stop: run resolve_bridge_stop, or quit Resolve.
"""
import json, os, socket, secrets, time, traceback
from pathlib import Path

APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ResolveClaude"
CONFIG_FILE = APP_DIR / "bridge.json"
STOP_FILE = APP_DIR / "stop.flag"
OPLOG = APP_DIR / "oplog.jsonl"
BACKUP_DIR = APP_DIR / "backups"
APP_DIR.mkdir(parents=True, exist_ok=True)

try:
    _resolve = resolve  # injected by Resolve when launched from the Scripts menu
except NameError:
    raise SystemExit("Run this from Resolve: Workspace > Scripts")

COLORS = {"Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia",
          "Rose", "Lavender", "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream"}
TRANSFORM_KEYS = {"Pan", "Tilt", "ZoomX", "ZoomY", "ZoomGang", "RotationAngle",
                  "AnchorPointX", "AnchorPointY", "Pitch", "Yaw", "FlipX", "FlipY",
                  "CropLeft", "CropRight", "CropTop", "CropBottom", "Opacity"}


def _project():
    p = _resolve.GetProjectManager().GetCurrentProject()
    if not p:
        raise RuntimeError("No project is open in Resolve")
    return p


def _timeline():
    t = _project().GetCurrentTimeline()
    if not t:
        raise RuntimeError("No timeline is open")
    return t


def _walk(folder, path=""):
    """Yield (path, folder) for folder and all subfolders."""
    here = path or folder.GetName()
    yield here, folder
    for sub in folder.GetSubFolderList() or []:
        yield from _walk(sub, here + "/" + sub.GetName())


def _clip_info(c):
    props = c.GetClipProperty() or {}
    return {"name": c.GetName(), "id": c.GetUniqueId(),
            "path": props.get("File Path", ""), "type": props.get("Type", ""),
            "fps": props.get("FPS", ""), "frames": props.get("Frames", ""),
            "duration": props.get("Duration", ""), "resolution": props.get("Resolution", "")}


def _find_clip(name_or_id):
    pool = _project().GetMediaPool()
    for _, f in _walk(pool.GetRootFolder()):
        for c in f.GetClipList() or []:
            if c.GetUniqueId() == name_or_id or c.GetName() == name_or_id:
                return c
    raise RuntimeError("Clip not found in media pool: %s" % name_or_id)


def _items(tl, kind, idx):
    out = []
    for it in tl.GetItemListInTrack(kind, idx) or []:
        mpi = it.GetMediaPoolItem()
        out.append({"id": it.GetUniqueId(), "name": it.GetName(),
                    "start": it.GetStart(), "end": it.GetEnd(),
                    "duration": it.GetDuration(),
                    "source_start": it.GetLeftOffset(),
                    "clip": mpi.GetUniqueId() if mpi else None,
                    "clip_name": mpi.GetName() if mpi else None})
    return out


def _count_items(tl):
    n = 0
    for kind in ("video", "audio"):
        for i in range(1, tl.GetTrackCount(kind) + 1):
            n += len(tl.GetItemListInTrack(kind, i) or [])
    return n


def _ensure_track(tl, kind, idx):
    """Create tracks up to idx; Resolve silently drops clips aimed at a missing track."""
    while tl.GetTrackCount(kind) < idx:
        ok = tl.AddTrack(kind, "stereo") if kind == "audio" else tl.AddTrack(kind)
        if not ok:
            raise RuntimeError("Could not add %s track %d" % (kind, idx))


# ---------------- ops (each is whitelisted by its op_ prefix) ----------------
def op_status(a):
    p = _resolve.GetProjectManager().GetCurrentProject()
    t = p.GetCurrentTimeline() if p else None
    return {"product": _resolve.GetProductName(), "version": _resolve.GetVersionString(),
            "project": p.GetName() if p else None, "timeline": t.GetName() if t else None,
            "page": _resolve.GetCurrentPage()}


def op_project_info(a):
    p = _project()
    return {"name": p.GetName(), "timeline_count": p.GetTimelineCount(),
            "fps": p.GetSetting("timelineFrameRate"),
            "resolution": "%sx%s" % (p.GetSetting("timelineResolutionWidth"),
                                     p.GetSetting("timelineResolutionHeight"))}


def op_set_project_resolution(a):
    """Set the timeline resolution of the current project, only while it has no timelines. a: width, height. Read back."""
    p = _project()
    w, h = int(a["width"]), int(a["height"])
    if not (240 <= w <= 7680 and 240 <= h <= 7680):
        raise RuntimeError("width and height must be 240..7680")
    if p.GetTimelineCount():
        raise RuntimeError("Project already has timelines; change the resolution in Project Settings")
    out = {}
    for key, val in (("timelineResolutionWidth", w), ("timelineResolutionHeight", h)):
        p.SetSetting(key, str(val))
        out[key] = p.GetSetting(key)
    ok = str(out["timelineResolutionWidth"]) == str(w) and str(out["timelineResolutionHeight"]) == str(h)
    return {"ok": ok, "resolution": "%sx%s" % (out["timelineResolutionWidth"], out["timelineResolutionHeight"])}


def op_save_project(a):
    """Save the current project (same as Ctrl+S)."""
    return {"ok": bool(_resolve.GetProjectManager().SaveProject()), "project": _project().GetName()}


def op_link_proxy(a):
    """Link (or with an empty path, unlink) a proxy file to a media pool clip. Proxy files must be inside the
    app proxies folder. a: clip (name or id), path. Returns the proxy properties read back from the clip."""
    c = _find_clip(a["clip"])
    path = str(a.get("path") or "")
    if path:
        f = Path(path).resolve()
        root = (APP_DIR / "proxies").resolve()
        if root not in f.parents or not f.is_file():
            raise RuntimeError("Proxy must be an existing file inside %s" % root)
        ok = c.LinkProxyMedia(str(f))
    else:
        ok = c.UnlinkProxyMedia()
    props = c.GetClipProperty() or {}
    return {"ok": bool(ok), "clip": c.GetName(), "proxy": props.get("Proxy", ""),
            "proxy_path": props.get("Proxy Media Path", "")}


def op_list_media(a):
    pool = _project().GetMediaPool()
    res = []
    for path, f in _walk(pool.GetRootFolder()):
        for c in f.GetClipList() or []:
            d = _clip_info(c)
            d["bin"] = path
            res.append(d)
    return res


def op_list_timelines(a):
    p = _project()
    cur = p.GetCurrentTimeline()
    curname = cur.GetName() if cur else None
    out = []
    for i in range(1, p.GetTimelineCount() + 1):
        n = p.GetTimelineByIndex(i).GetName()
        out.append({"index": i, "name": n, "current": n == curname})
    return out


def op_timeline_overview(a):
    t = _timeline()
    video = [{"track": i, "items": _items(t, "video", i)}
             for i in range(1, t.GetTrackCount("video") + 1)]
    audio = [{"track": i, "items": _items(t, "audio", i)}
             for i in range(1, t.GetTrackCount("audio") + 1)]
    return {"name": t.GetName(), "start_frame": t.GetStartFrame(), "end_frame": t.GetEndFrame(),
            "fps": t.GetSetting("timelineFrameRate"), "video": video, "audio": audio,
            "markers": t.GetMarkers()}


def op_import_media(a):
    paths = a["paths"]
    for p in paths:
        if not os.path.exists(p):
            raise RuntimeError("File not found: %s" % p)
    pool = _project().GetMediaPool()
    got = []
    for p in paths:  # one per call: dict form is unreliable for plain files
        r = pool.ImportMedia([p]) or []
        got += [_clip_info(c) for c in r]
    return {"requested": len(paths), "imported": len(got), "ok": len(got) == len(paths), "clips": got}


def op_create_bin(a):
    pool = _project().GetMediaPool()
    f = pool.AddSubFolder(pool.GetCurrentFolder(), a["name"])
    return {"ok": bool(f), "name": a["name"]}


def op_create_timeline(a):
    pool = _project().GetMediaPool()
    t = pool.CreateEmptyTimeline(a["name"])
    if t:
        _project().SetCurrentTimeline(t)
    return {"ok": bool(t), "name": a["name"]}


def op_duplicate_timeline(a):
    t = _timeline()
    name = a.get("name") or (t.GetName() + " (backup)")
    d = t.DuplicateTimeline(name)
    _project().SetCurrentTimeline(t)  # stay on the original
    return {"ok": bool(d), "name": name}


def op_add_marker(a):
    t = _timeline()
    color = a.get("color", "Blue")
    if color not in COLORS:
        raise RuntimeError("Bad color; use one of %s" % sorted(COLORS))
    frame = int(a["frame"])  # relative to timeline start
    ok = t.AddMarker(frame, color, a.get("name", ""), a.get("note", ""), int(a.get("duration", 1)))
    return {"ok": bool(ok), "frame": frame, "present": frame in (t.GetMarkers() or {})}


def _place(tl, clips):
    """Place clips on timeline `tl` and verify by reading the timeline back. clips: [{clip,start,end,track?,record?,media?}]"""
    pool = _project().GetMediaPool()
    infos = []
    for c in clips:
        ci = {"mediaPoolItem": _find_clip(c["clip"]), "startFrame": int(c["start"]),
              "endFrame": int(c["end"])}
        if "track" in c:
            ci["trackIndex"] = int(c["track"])
            kind = "audio" if c.get("media") == 2 else "video"
            _ensure_track(tl, kind, ci["trackIndex"])
        if "record" in c:
            ci["recordFrame"] = int(c["record"])
        if c.get("media") in (1, 2):
            ci["mediaType"] = c["media"]
        infos.append(ci)
    before = _count_items(tl)
    r = pool.AppendToTimeline(infos) or []
    present = _count_items(tl) - before
    # Read-back: Resolve can return item handles for clips it did not really place.
    return {"requested": len(infos), "placed": len(r), "items_added": present,
            "ok": len(r) == len(infos) and present >= len(infos)}


def op_append_clips(a):
    """a['clips']: [{clip, start, end, track?, record?, media?}]  end is EXCLUSIVE."""
    return _place(_timeline(), a["clips"])


def op_delete_items(a):
    """Remove items from the CURRENT timeline (media pool and files untouched). a: ids [item ids],
    remove_empty_video_tracks (optional). No ripple; verified by reading the timeline back."""
    t = _timeline()
    want = set(a.get("ids") or [])
    if not want:
        raise RuntimeError("No item ids given")
    found = {}
    for kind in ("video", "audio"):
        for i in range(1, t.GetTrackCount(kind) + 1):
            for it in t.GetItemListInTrack(kind, i) or []:
                if it.GetUniqueId() in want:
                    found[it.GetUniqueId()] = it
    if want - set(found):
        raise RuntimeError("Items not on this timeline: %s" % sorted(want - set(found)))
    before = _count_items(t)
    if not t.DeleteClips(list(found.values()), False):
        raise RuntimeError("Resolve refused to delete the items")
    deleted = before - _count_items(t)
    removed = []
    if a.get("remove_empty_video_tracks"):
        for i in range(t.GetTrackCount("video"), 1, -1):
            if not (t.GetItemListInTrack("video", i) or []) and t.DeleteTrack("video", i):
                removed.append(i)
    return {"requested": len(want), "deleted": deleted, "removed_tracks": removed, "ok": deleted == len(want)}


def op_edit_list_get(a):
    """Export the current timeline as an edit list (source in/out in source frames, record frames relative to
    timeline start). Assumes 1:1 speed (retimed items will report their timeline duration)."""
    t = _timeline()
    t0 = t.GetStartFrame()
    items = []
    for kind in ("video", "audio"):
        for i in range(1, t.GetTrackCount(kind) + 1):
            for it in t.GetItemListInTrack(kind, i) or []:
                mpi = it.GetMediaPoolItem()
                items.append({"kind": kind, "track": i, "clip": mpi.GetUniqueId() if mpi else None,
                              "clip_name": mpi.GetName() if mpi else None,
                              "start": it.GetLeftOffset(), "end": it.GetLeftOffset() + it.GetDuration(),
                              "record": it.GetStart() - t0, "duration": it.GetDuration()})
    return {"timeline": t.GetName(), "fps": t.GetSetting("timelineFrameRate"), "items": items}


def op_edit_list_build(a):
    """Build a NEW timeline from an edit list. a: name, items [{clip,start,end,track?,record?,media?}],
    sequential (default true): items without 'record' are laid back-to-back per track from timeline start.
    Nothing existing is modified. Clips are validated before the timeline is created."""
    items = a["items"]
    if not items:
        raise RuntimeError("Empty edit list")
    for c in items:
        _find_clip(c["clip"])
        if int(c["end"]) <= int(c["start"]):
            raise RuntimeError("end must be greater than start for %s" % c["clip"])
    p = _project()
    new = p.GetMediaPool().CreateEmptyTimeline(a["name"])
    if not new:
        raise RuntimeError("Could not create timeline (name in use?)")
    p.SetCurrentTimeline(new)
    n0 = new.GetStartFrame()
    cursor = {}
    placed = []
    for c in items:
        c = dict(c)
        key = (c.get("track", 1), c.get("media"))
        if a.get("sequential", True) and "record" not in c:
            c["record"] = n0 + cursor.get(key, 0)
        cursor[key] = cursor.get(key, 0) + int(c["end"]) - int(c["start"])
        placed.append(c)
    res = _place(new, placed)
    res.update({"timeline": a["name"], "total_frames": max(cursor.values()) if cursor else 0})
    return res


RETIME = {"project": ("RETIME_USE_PROJECT", 0), "nearest": ("RETIME_NEAREST", 1),
          "frame_blend": ("RETIME_FRAME_BLEND", 2), "optical_flow": ("RETIME_OPTICAL_FLOW", 3)}
MOTION = {"project": ("MOTION_EST_USE_PROJECT", 0), "standard_faster": ("MOTION_EST_STANDARD_FASTER", 1),
          "standard_better": ("MOTION_EST_STANDARD_BETTER", 2), "enhanced_faster": ("MOTION_EST_ENHANCED_FASTER", 3),
          "enhanced_better": ("MOTION_EST_ENHANCED_BETTER", 4), "speed_warp_better": ("MOTION_EST_SPEED_WARP_BETTER", 5),
          "speed_warp_faster": ("MOTION_EST_SPEED_WARP_FASTER", 6)}


def op_set_retime_quality(a):
    """Set RetimeProcess / MotionEstimation on a video timeline item (speed % itself is NOT scriptable in 21.0).
    a: track, item_id, process? (project|nearest|frame_blend|optical_flow), motion? (see MOTION). Read back."""
    t = _timeline()
    it = next((i for i in (t.GetItemListInTrack("video", int(a["track"])) or [])
               if i.GetUniqueId() == a["item_id"]), None)
    if not it:
        raise RuntimeError("Timeline item not found")
    out = {}
    for key, table, arg in (("RetimeProcess", RETIME, a.get("process")), ("MotionEstimation", MOTION, a.get("motion"))):
        if arg is None:
            continue
        if arg not in table:
            raise RuntimeError("%s must be one of %s" % (key, sorted(table)))
        const, fallback = table[arg]
        val = getattr(_resolve, const, fallback)
        it.SetProperty(key, val)
        actual = it.GetProperty(key)
        out[key] = {"requested": arg, "value": val, "actual": actual, "ok": actual == val}
    if not out:
        raise RuntimeError("Nothing to set: pass process and/or motion")
    return out


def op_set_clip_transform(a):
    t = _timeline()
    items = t.GetItemListInTrack("video", int(a["track"])) or []
    it = next((i for i in items if i.GetUniqueId() == a["item_id"]), None)
    if not it:
        raise RuntimeError("Timeline item not found")
    out = {}
    for k, v in a["props"].items():
        if k not in TRANSFORM_KEYS:
            raise RuntimeError("Property not allowed: %s" % k)
        it.SetProperty(k, v)
        actual = it.GetProperty(k)
        try:
            good = abs(float(actual) - float(v)) < 1e-3
        except (TypeError, ValueError):
            good = False
        out[k] = {"requested": v, "actual": actual, "ok": good}
    return out


def op_cut_between_cameras(a):
    """Alternate between two aligned video tracks, on a NEW timeline. Original untouched.
    a: track_a, track_b, segment_seconds, audio_from ('a'|'b'|None), name"""
    p = _project()
    src = _timeline()
    fps = float(src.GetSetting("timelineFrameRate"))
    ta, tb = int(a["track_a"]), int(a["track_b"])
    seg = max(1, int(round(float(a.get("segment_seconds", 4)) * fps)))
    tstart, tend = src.GetStartFrame(), src.GetEndFrame()
    items = {ta: src.GetItemListInTrack("video", ta) or [],
             tb: src.GetItemListInTrack("video", tb) or []}
    if not items[ta] or not items[tb]:
        raise RuntimeError("Both tracks need clips")

    def cover(track, f):
        for it in items[track]:
            if it.GetStart() <= f < it.GetEnd():
                return it
        return None

    plan, f, n = [], tstart, 0
    while f < tend:
        e = min(f + seg, tend)
        tr = ta if n % 2 == 0 else tb
        it = cover(tr, f) or cover(tb if tr == ta else ta, f)
        if it and it.GetEnd() >= e:  # segment must fit inside one clip
            s0 = it.GetLeftOffset() + (f - it.GetStart())
            plan.append({"item": it, "src_start": s0, "src_end": s0 + (e - f), "rec": f})
        f, n = e, n + 1
    if not plan:
        raise RuntimeError("Nothing to cut: no aligned footage found")

    name = a.get("name") or (src.GetName() + " - camera cut")
    pool = p.GetMediaPool()
    new = pool.CreateEmptyTimeline(name)
    if not new:
        raise RuntimeError("Could not create timeline (name in use?)")
    p.SetCurrentTimeline(new)
    nstart = new.GetStartFrame()
    infos = [{"mediaPoolItem": s["item"].GetMediaPoolItem(), "startFrame": s["src_start"],
              "endFrame": s["src_end"], "mediaType": 1, "trackIndex": 1,
              "recordFrame": nstart + (s["rec"] - tstart)} for s in plan]
    placed = pool.AppendToTimeline(infos) or []
    audio_placed = 0
    af = (a.get("audio_from") or "").lower()
    if af in ("a", "b"):
        atr = ta if af == "a" else tb
        ainfos = []
        for it in items[atr]:
            ainfos.append({"mediaPoolItem": it.GetMediaPoolItem(), "startFrame": it.GetLeftOffset(),
                           "endFrame": it.GetLeftOffset() + it.GetDuration(), "mediaType": 2,
                           "trackIndex": 1, "recordFrame": nstart + (it.GetStart() - tstart)})
        audio_placed = len(pool.AppendToTimeline(ainfos) or [])
    got = new.GetItemListInTrack("video", 1) or []
    return {"new_timeline": name, "segments_planned": len(plan), "video_placed": len(placed),
            "video_readback": len(got), "audio_placed": audio_placed,
            "ok": len(placed) == len(plan) == len(got),
            "note": "Original timeline '%s' was not modified." % src.GetName()}


def op_backup_project(a):
    p = _project()
    BACKUP_DIR.mkdir(parents=True, exist_ok=True)
    path = BACKUP_DIR / ("%s_%d.drp" % (p.GetName(), int(time.time())))
    ok = _resolve.GetProjectManager().ExportProject(p.GetName(), str(path))
    return {"ok": bool(ok), "path": str(path)}


# ---- grading, stills, titles, rendering (documented Resolve scripting API) ----
def _find_item(tl, track, item_id, kind="video"):
    it = next((i for i in (tl.GetItemListInTrack(kind, int(track)) or []) if i.GetUniqueId() == item_id), None)
    if not it:
        raise RuntimeError("Timeline item not found")
    return it


def _tc(abs_frame, fps):
    f = int(round(fps))  # non-drop-frame timecode
    s, ff = divmod(int(abs_frame), f)
    return "%02d:%02d:%02d:%02d" % (s // 3600, s // 60 % 60, s % 60, ff)


def _nums(v, lo, hi, n, label):
    vals = [float(x) for x in (v if isinstance(v, (list, tuple)) else [v] * n)]
    if len(vals) != n or any(not (lo <= x <= hi) for x in vals):
        raise RuntimeError("%s needs %d numbers in [%g, %g]" % (label, n, lo, hi))
    return vals


def op_set_cdl(a):
    """ASC CDL on a node: slope/offset/power are 3 numbers (R G B) or one number for all; saturation is one number.
    Resolve has no CDL getter, so verify with export_frame."""
    it = _find_item(_timeline(), a["track"], a["item_id"])
    graph = it.GetNodeGraph()
    nodes = graph.GetNumNodes()
    node = int(a.get("node_index", 1))
    if not 1 <= node <= nodes:
        raise RuntimeError("node_index must be 1..%d" % nodes)
    sl = _nums(a.get("slope", 1.0), 0.0, 4.0, 3, "slope")
    of = _nums(a.get("offset", 0.0), -1.0, 1.0, 3, "offset")
    pw = _nums(a.get("power", 1.0), 0.1, 4.0, 3, "power")
    sat = _nums(a.get("saturation", 1.0), 0.0, 4.0, 1, "saturation")[0]
    cdl = {"NodeIndex": str(node), "Slope": "%.4f %.4f %.4f" % tuple(sl), "Offset": "%.4f %.4f %.4f" % tuple(of),
           "Power": "%.4f %.4f %.4f" % tuple(pw), "Saturation": "%.4f" % sat}
    ok = it.SetCDL(cdl)
    return {"ok": bool(ok), "node_index": node, "nodes": nodes, "cdl": cdl}


def op_set_lut(a):
    """Apply a .cube LUT file to a node. Read back via GetLUT."""
    it = _find_item(_timeline(), a["track"], a["item_id"])
    path = str(a["lut_path"])
    if not path.lower().endswith((".cube", ".3dl", ".dat")) or not os.path.isfile(path):
        raise RuntimeError("lut_path must be an existing .cube/.3dl/.dat file")
    graph = it.GetNodeGraph()
    node = int(a.get("node_index", 1))
    if not 1 <= node <= graph.GetNumNodes():
        raise RuntimeError("node_index must be 1..%d" % graph.GetNumNodes())
    ok = graph.SetLUT(node, path)
    got = graph.GetLUT(node)
    return {"ok": bool(ok) and bool(got), "node_index": node, "lut": got}


def op_copy_grade(a):
    """Copy the grade of one timeline item to others. dst: [{track, item_id}]"""
    tl = _timeline()
    src = _find_item(tl, a["src_track"], a["src_item_id"])
    dst = [_find_item(tl, d["track"], d["item_id"]) for d in a["dst"]]
    ok = src.CopyGrades(dst)
    return {"ok": bool(ok), "copied_to": len(dst)}


def op_export_frame(a):
    """Export one timeline frame as a PNG into the ResolveClaude/frames app folder so the result can be looked at."""
    t = _timeline()
    fps = float(t.GetSetting("timelineFrameRate"))
    abs_frame = t.GetStartFrame() + int(a.get("frame", 0))
    if not t.SetCurrentTimecode(_tc(abs_frame, fps)):
        raise RuntimeError("Could not move the playhead (is a Cut/Edit/Color/Fairlight/Deliver page open?)")
    name = "".join(c if c.isalnum() or c in "-_" else "_" for c in str(a.get("name", "frame"))) or "frame"
    folder = APP_DIR / "frames"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (name + ".png")
    ok = _project().ExportCurrentFrameAsStill(str(path))
    return {"ok": bool(ok) and path.exists(), "path": str(path), "timecode": _tc(abs_frame, fps)}


def op_insert_title(a):
    """Insert a Fusion title (default Text+) at the given timeline frame and try to set its text."""
    t = _timeline()
    fps = float(t.GetSetting("timelineFrameRate"))
    if "frame" in a:
        t.SetCurrentTimecode(_tc(t.GetStartFrame() + int(a["frame"]), fps))
    item = t.InsertFusionTitleIntoTimeline(a.get("title", "Text+"))
    if not item:
        raise RuntimeError("Could not insert title %s" % a.get("title", "Text+"))
    out = {"ok": True, "inserted": a.get("title", "Text+"), "text_set": False}
    text = a.get("text")
    if text:
        try:
            comp = item.GetFusionCompByIndex(1)
            tool = comp.FindTool("Template") or comp.FindToolByID("TextPlus")
            tool.SetInput("StyledText", str(text))
            out["text_set"] = str(tool.GetInput("StyledText")) == str(text)
        except Exception as e:
            out["text_error"] = str(e)
    return out


def op_render(a):
    """Queue and start a render of the CURRENT timeline. Needs confirm=true. Output goes to target_dir
    (default: the ResolveClaude/renders app folder). Poll with render_status."""
    if a.get("confirm") is not True:
        raise RuntimeError("Rendering needs confirm=true: ask the user first")
    p = _project()
    folder = Path(a["target_dir"]) if a.get("target_dir") else APP_DIR / "renders"
    folder.mkdir(parents=True, exist_ok=True)
    fmt_want = str(a.get("format", "mp4")).lower()
    formats = p.GetRenderFormats() or {}
    fmt = next((v for k, v in formats.items() if k.lower() == fmt_want or str(v).lower() == fmt_want), None)
    if not fmt:
        raise RuntimeError("Unknown render format %r; available: %s" % (fmt_want, sorted(formats)))
    codec_want = str(a.get("codec", "H.264")).lower().replace(".", "").replace(" ", "")
    codecs = p.GetRenderCodecs(fmt) or {}
    codec = next((v for k, v in codecs.items() if k.lower().replace(".", "").replace(" ", "") == codec_want
                  or str(v).lower().replace(".", "") == codec_want), None)
    if not codec:
        raise RuntimeError("Unknown codec %r for %s; available: %s" % (codec_want, fmt, sorted(codecs)))
    p.SetCurrentRenderFormatAndCodec(fmt, codec)
    name = "".join(c if c.isalnum() or c in "-_ " else "_" for c in str(a.get("name", "render"))) or "render"
    settings = {"SelectAllFrames": True, "TargetDir": str(folder), "CustomName": name}
    if a.get("width") and a.get("height"):          # smaller output, for quick check renders
        settings.update(FormatWidth=int(a["width"]), FormatHeight=int(a["height"]))
    if not p.SetRenderSettings(settings):
        raise RuntimeError("Resolve rejected the render settings")
    job = p.AddRenderJob()
    if not job:
        raise RuntimeError("Could not add the render job")
    started = p.StartRendering(job)
    return {"ok": bool(started), "job_id": job, "format": fmt, "codec": codec, "target_dir": str(folder), "name": name}


def op_render_status(a):
    p = _project()
    return {"status": p.GetRenderJobStatus(a["job_id"]), "in_progress": bool(p.IsRenderingInProgress())}


FUSION_DIR = APP_DIR / "fusion"
FPS_OK = ("23.976", "24", "25", "29.97", "30", "48", "50", "59.94", "60")


def op_set_project_fps(a):
    """Set the project's timeline frame rate (only while it has no timelines). a: fps (one of FPS_OK). Read back."""
    p = _project()
    fps = str(a["fps"])
    if fps not in FPS_OK:
        raise RuntimeError("fps must be one of %s" % (FPS_OK,))
    if p.GetTimelineCount():
        raise RuntimeError("Project already has timelines; change the frame rate in Project Settings")
    p.SetSetting("timelineFrameRate", fps)
    p.SetSetting("timelinePlaybackFrameRate", fps)
    got = p.GetSetting("timelineFrameRate")
    return {"ok": abs(float(got) - float(fps)) < 0.01, "fps": got}


def _video_item(t, track, index):
    its = sorted(t.GetItemListInTrack("video", int(track)) or [], key=lambda i: i.GetStart())
    i = int(index)
    if not 1 <= i <= len(its):
        raise RuntimeError("No video item %d on track %s (has %d)" % (i, track, len(its)))
    return its[i - 1]


def _comp_tools(comp):
    out = []
    tools = comp.GetToolList(False) or {}
    for k in sorted(tools):
        try:
            at = tools[k].GetAttrs()
            out.append({"name": at.get("TOOLS_Name"), "id": at.get("TOOLS_RegID")})
        except Exception:
            out.append({"name": str(tools[k])})
    return out


def op_import_fusion_comp(a):
    """Import a Fusion composition file (.comp inside %LOCALAPPDATA%\\ResolveClaude\\fusion) onto a video item of the
    CURRENT timeline and make it the active comp. a: path, index (1-based, items of the track sorted by start), track (1),
    name (optional comp name; an existing comp with that name is replaced). Returns the tool list as read-back."""
    t = _timeline()
    path = Path(a["path"]).resolve()
    if path.suffix.lower() != ".comp" or FUSION_DIR.resolve() not in path.parents or not path.is_file():
        raise RuntimeError("path must be an existing .comp file inside %s" % FUSION_DIR)
    item = _video_item(t, a.get("track", 1), a["index"])
    name = str(a.get("name") or path.stem)
    if name in (item.GetFusionCompNameList() or []):
        item.DeleteFusionCompByName(name)
    before = list(item.GetFusionCompNameList() or [])
    comp = item.ImportFusionComp(str(path))
    if not comp:
        raise RuntimeError("Resolve rejected the comp file (syntax?)")
    after = list(item.GetFusionCompNameList() or [])
    new = [n for n in after if n not in before]
    if new:
        item.RenameFusionCompByName(new[0], name)
    loaded = bool(item.LoadFusionCompByName(name))
    comp = item.GetFusionCompByName(name) or comp
    return {"ok": True, "item": item.GetName(), "comp": name, "loaded": loaded,
            "comps": list(item.GetFusionCompNameList() or []), "tools": _comp_tools(comp)}


def op_fusion_info(a):
    """Read-only: comps and tools of a video item. a: index, track (1), optional tool + inputs [names] to read values."""
    t = _timeline()
    item = _video_item(t, a.get("track", 1), a["index"])
    names = list(item.GetFusionCompNameList() or [])
    out = {"item": item.GetName(), "comps": names, "count": item.GetFusionCompCount()}
    if names:
        comp = item.GetFusionCompByIndex(1) if not a.get("comp") else item.GetFusionCompByName(a["comp"])
        out["tools"] = _comp_tools(comp)
        if a.get("tool"):
            tool = comp.FindTool(a["tool"])
            out["inputs"] = {n: str(tool.GetInput(n)) for n in a.get("inputs", [])} if tool else None
    return out


def _input(tool, key):
    """The Input object of a Fusion tool with the given ID, or None."""
    for inp in (tool.GetInputList() or {}).values():
        if inp.GetAttrs().get("INPS_ID") == key:
            return inp
    return None


def op_create_fusion_clip(a):
    """Turn every video item that starts at the CURRENT timeline's first frame into ONE Fusion clip (all clips become
    MediaIn nodes of one composition). Other items are untouched. Read back by item count."""
    t = _timeline()
    start = t.GetStartFrame()
    items = [it for i in range(1, t.GetTrackCount("video") + 1) for it in (t.GetItemListInTrack("video", i) or [])
             if it.GetStart() == start]
    if len(items) < 2:
        raise RuntimeError("Need at least two video items at the timeline start")
    before = _count_items(t)
    new = t.CreateFusionClip(items)
    if not new:
        raise RuntimeError("Resolve did not create the Fusion clip")
    removed = before - _count_items(t)
    return {"ok": removed == len(items) - 1, "merged": len(items), "name": new.GetName(), "duration": new.GetDuration()}


def op_fusion_build(a):
    """Add and wire Fusion nodes in the comp of one video item. a: index, track, nodes: [{name, type?, pos?, inputs?,
    expr?, connect?}]. A node whose name already exists is reused. connect maps input ID to a node name."""
    t = _timeline()
    item = _video_item(t, a.get("track", 1), a["index"])
    comp = item.GetFusionCompByIndex(1)
    if not comp:
        raise RuntimeError("That item has no Fusion composition")
    problems, made = [], 0
    comp.Lock()
    try:
        for n in a["nodes"]:
            tool = comp.FindTool(n["name"])
            if not tool:
                pos = n.get("pos", [0, 0])
                tool = comp.AddTool(n["type"], pos[0], pos[1])
                if not tool:
                    problems.append("%s: could not add %s" % (n["name"], n["type"]))
                    continue
                tool.SetAttrs({"TOOLS_Name": n["name"]})
                made += 1
            for key, val in (n.get("inputs") or {}).items():
                if isinstance(val, list):
                    val = {i + 1: v for i, v in enumerate(val)}
                tool.SetInput(key, val)
            for key, src_name in (n.get("connect") or {}).items():
                source = comp.FindTool(src_name)
                if not source or not tool.ConnectInput(key, source):
                    problems.append("%s.%s: not connected to %s" % (n["name"], key, src_name))
            for key, text in (n.get("expr") or {}).items():
                inp = _input(tool, key)
                if not inp:
                    problems.append("%s: no input %s" % (n["name"], key))
                    continue
                inp.SetExpression(str(text))
    finally:
        comp.Unlock()
    return {"ok": not problems, "added": made, "problems": problems[:40], "tools": _comp_tools(comp)}


def op_fusion_media(a):
    """Read-only: the MediaIn nodes of one video item's comp with what Resolve says about their source. a: index, track."""
    t = _timeline()
    comp = _video_item(t, a.get("track", 1), a["index"]).GetFusionCompByIndex(1)
    out = []
    for tool in (comp.GetToolList(False, "MediaIn") or {}).values():
        attrs = tool.GetAttrs()
        info = {"name": attrs.get("TOOLS_Name"), "clip": attrs.get("TOOLS_Clip_Name"),
                "width": attrs.get("TOOLI_ImageWidth"), "height": attrs.get("TOOLI_ImageHeight")}
        for key in ("MediaID", "Layer", "ClipTimeStart", "ClipTimeEnd", "GlobalIn", "GlobalOut"):
            info[key] = str(tool.GetInput(key))
        data = tool.GetData()
        info["data"] = str(data)[:600] if data else None
        out.append(info)
    return {"nodes": sorted(out, key=lambda i: (len(i["name"]), i["name"]))}


def op_open_page(a):
    """Switch the Resolve page (edit or fusion only)."""
    page = str(a["page"])
    if page not in ("edit", "fusion"):
        raise RuntimeError("page must be edit or fusion")
    return {"ok": bool(_resolve.OpenPage(page)), "page": _resolve.GetCurrentPage()}


def op_export_fusion_comp(a):
    """Write one video item's Fusion composition to a .comp file inside the app fusion folder. a: index, track, name."""
    t = _timeline()
    name = "".join(c for c in str(a.get("name", "export")) if c.isalnum() or c in "-_") or "export"
    FUSION_DIR.mkdir(parents=True, exist_ok=True)
    path = FUSION_DIR / (name + ".comp")
    ok = _video_item(t, a.get("track", 1), a["index"]).ExportFusionComp(str(path), 1)
    return {"ok": bool(ok) and path.exists(), "path": str(path)}


OPS = {k[3:]: v for k, v in list(globals().items()) if k.startswith("op_")}


def _log(entry):
    try:
        with open(OPLOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def _handle(conn, token):
    conn.settimeout(10)
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            return
        buf += chunk
        if len(buf) > 4000000:
            return
    req = json.loads(buf.split(b"\n", 1)[0].decode("utf-8"))
    if not secrets.compare_digest(str(req.get("token", "")), token):
        resp = {"ok": False, "error": "bad token"}
    else:
        op = req.get("op")
        try:
            if op not in OPS:
                raise RuntimeError("Unknown op: %s" % op)
            resp = {"ok": True, "result": OPS[op](req.get("args") or {})}
        except Exception as e:
            resp = {"ok": False, "error": str(e), "trace": traceback.format_exc(limit=3)}
        _log({"t": time.time(), "op": op, "ok": resp["ok"]})
    conn.sendall((json.dumps(resp, default=str) + "\n").encode("utf-8"))


def main():
    token = secrets.token_hex(24)
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.bind(("127.0.0.1", 0))
    srv.listen(4)
    srv.settimeout(0.5)
    port = srv.getsockname()[1]
    try:
        STOP_FILE.unlink()
    except OSError:
        pass
    CONFIG_FILE.write_text(json.dumps({"port": port, "token": token, "pid": os.getpid()}))
    print("[ResolveClaude] bridge UP on 127.0.0.1:%d" % port)
    try:
        while not STOP_FILE.exists():
            try:
                conn, _ = srv.accept()
            except socket.timeout:
                continue
            try:
                _handle(conn, token)
            except Exception as e:
                print("[ResolveClaude] request error: %s" % e)
            finally:
                conn.close()
    finally:
        srv.close()
        for f in (CONFIG_FILE, STOP_FILE):
            try:
                f.unlink()
            except OSError:
                pass
        print("[ResolveClaude] bridge stopped")


main()
