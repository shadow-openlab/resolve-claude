"""Test harness: a fake Resolve rich enough to exercise every bridge op, and a launcher that runs the
REAL bridge source against it in a temp app folder (never touches the live bridge or any project)."""
import json, os, socket, tempfile, threading, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRIDGE_SRC = (ROOT / "bridge" / "resolve_bridge.py").read_text(encoding="utf-8")


class Clip:
    def __init__(self, name, frames=300, fps=30.0, audio=True):
        self.name, self.frames, self.fps, self.audio = name, frames, fps, audio
        self.id = "clip-" + name
    def GetName(self): return self.name
    def GetUniqueId(self): return self.id
    def GetClipProperty(self, k=None):
        p = {"File Path": "C:\\fake\\" + self.name, "Type": "Video + Audio", "FPS": self.fps,
             "Frames": str(self.frames), "Duration": "", "Resolution": "1920x1080"}
        return p if k is None else p.get(k)


class Item:
    _n = 0
    def __init__(self, clip, start, end, offset):
        Item._n += 1
        self.clip, self.start, self.end, self.offset = clip, start, end, offset
        self.id, self.props = "item-%d" % Item._n, {}
    def GetUniqueId(self): return self.id
    def GetName(self): return self.clip.name
    def GetStart(self): return self.start
    def GetEnd(self): return self.end
    def GetDuration(self): return self.end - self.start
    def GetLeftOffset(self): return self.offset
    def GetMediaPoolItem(self): return self.clip
    def SetProperty(self, k, v): self.props[k] = v; return True
    def GetProperty(self, k): return self.props.get(k, 0.0)
    # grading
    def GetNodeGraph(self):
        if not hasattr(self, "_graph"): self._graph = Graph()
        return self._graph
    def SetCDL(self, cdl): self.cdl = cdl; return True
    def CopyGrades(self, targets): self.copied = list(targets); return True
    # titles (fusion)
    def GetFusionCompByIndex(self, i): return Comp()


class Graph:
    def __init__(self): self.luts, self.nodes = {}, 2
    def GetNumNodes(self): return self.nodes
    def SetLUT(self, n, path): self.luts[n] = path; return True
    def GetLUT(self, n): return self.luts.get(n, "")


class Tool:
    def __init__(self): self.inputs = {}
    def SetInput(self, k, v): self.inputs[k] = v
    def GetInput(self, k): return self.inputs.get(k)


class Comp:
    def __init__(self): self.tool = Tool()
    def FindTool(self, name): return self.tool
    def FindToolByID(self, name): return self.tool


class Timeline:
    START = 108000
    def __init__(self, name):
        self.name, self.markers = name, {}
        self.tracks = {"video": [[]], "audio": [[]]}
    def GetName(self): return self.name
    def GetStartFrame(self): return self.START
    def GetEndFrame(self):
        ends = [i.end for k in self.tracks for t in self.tracks[k] for i in t]
        return max(ends) if ends else self.START
    def GetSetting(self, k): return "30" if k == "timelineFrameRate" else None
    def GetTrackCount(self, kind): return len(self.tracks[kind])
    def AddTrack(self, kind, *a): self.tracks[kind].append([]); return True
    def DeleteClips(self, items, ripple=False):
        for tracks in self.tracks.values():
            for t in tracks:
                t[:] = [i for i in t if not any(i is x for x in items)]
        return True
    def DeleteTrack(self, kind, idx): del self.tracks[kind][idx - 1]; return True
    def GetItemListInTrack(self, kind, idx):
        return list(self.tracks[kind][idx - 1]) if 1 <= idx <= len(self.tracks[kind]) else []
    def AddMarker(self, f, c, n, note, d): self.markers[f] = {"color": c, "name": n}; return True
    def GetMarkers(self): return self.markers
    def DuplicateTimeline(self, name): return Timeline(name)
    def SetCurrentTimecode(self, tc): self.tc = tc; return True
    def InsertFusionTitleIntoTimeline(self, name):
        it = Item(Clip("title-" + name), self.START, self.START + 150, 0)
        self.tracks["video"][0].append(it); return it


class Folder:
    def __init__(self, name): self.name, self.clips, self.subs = name, [], []
    def GetName(self): return self.name
    def GetClipList(self): return self.clips
    def GetSubFolderList(self): return self.subs


class MediaPool:
    def __init__(self, project):
        self.project, self.root = project, Folder("Master")
        self.cur = self.root
    def GetRootFolder(self): return self.root
    def GetCurrentFolder(self): return self.cur
    def AddSubFolder(self, parent, name):
        f = Folder(name); parent.subs.append(f); return f
    def ImportMedia(self, paths):
        out = []
        for p in paths:
            c = Clip(os.path.basename(p)); self.root.clips.append(c); out.append(c)
        return out
    def CreateEmptyTimeline(self, name):
        if any(t.name == name for t in self.project.timelines):
            return None
        t = Timeline(name); self.project.timelines.append(t); return t
    def AppendToTimeline(self, infos):
        """Mimics Resolve: returns a handle per clip, but silently drops clips aimed at a missing track."""
        tl, handles = self.project.cur, []
        for ci in infos:
            clip, s, e = ci["mediaPoolItem"], ci["startFrame"], ci["endFrame"]
            idx = ci.get("trackIndex", 1)
            rec = ci.get("recordFrame")
            mt = ci.get("mediaType")
            kinds = [k for k, want in (("video", 1), ("audio", 2)) if mt in (None, want) and (k == "video" or clip.audio)]
            for k in kinds:
                if idx <= len(tl.tracks[k]):
                    track = tl.tracks[k][idx - 1]
                    r = rec if rec is not None else max([i.end for i in track] + [tl.START])
                    track.append(Item(clip, r, r + (e - s), s))
            handles.append(object())
        return handles


class Project:
    def __init__(self):
        self.timelines = [Timeline("Timeline 1")]
        self.cur = self.timelines[0]
        self.pool = MediaPool(self)
    def GetName(self): return "FakeProject"
    def GetMediaPool(self): return self.pool
    def GetCurrentTimeline(self): return self.cur
    def SetCurrentTimeline(self, t): self.cur = t; return True
    def GetTimelineCount(self): return len(self.timelines)
    def GetTimelineByIndex(self, i): return self.timelines[i - 1]
    # stills + render queue
    def ExportCurrentFrameAsStill(self, path): Path(path).write_bytes(b"png"); return True
    def GetRenderFormats(self): return {"MP4": "mp4", "QuickTime": "mov"}
    def GetRenderCodecs(self, fmt): return {"H.264": "H264", "H.265": "H265"} if fmt == "mp4" else {"ProRes 422": "ProRes422"}
    def SetCurrentRenderFormatAndCodec(self, f, c): self.render_fmt = (f, c); return True
    def SetRenderSettings(self, d): self.render_settings = d; return True
    def AddRenderJob(self): return "job-1"
    def StartRendering(self, *a, **k): self.started = a; return True
    def GetRenderJobStatus(self, j): return {"JobStatus": "Complete", "CompletionPercentage": 100}
    def IsRenderingInProgress(self): return False
    def GetSetting(self, k):
        base = {"timelineFrameRate": "30", "timelineResolutionWidth": "1920", "timelineResolutionHeight": "1080"}
        return getattr(self, "settings", {}).get(k, base.get(k))
    def SetSetting(self, k, v):
        self.settings = dict(getattr(self, "settings", {}), **{k: v}); return True


class FakeResolve:
    def __init__(self):
        self.proj = Project()
        outer = self
        class PM:
            def GetCurrentProject(self): return outer.proj
            def ExportProject(self, name, path): Path(path).write_text("drp"); return True
            def SaveProject(self): outer.saved = True; return True
        self._pm = PM()
    def GetProductName(self): return "FakeResolve"
    def GetVersionString(self): return "0.0.0"
    def GetCurrentPage(self): return "edit"
    def GetProjectManager(self): return self._pm


def rpc(port, payload):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall((json.dumps(payload) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            c = s.recv(65536)
            if not c: break
            buf += c
    return json.loads(buf.decode())


class RunningBridge:
    """Runs the real bridge source against a FakeResolve in a temp LOCALAPPDATA."""
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.resolve = FakeResolve()
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = self.tmp.name
        ns = {"resolve": self.resolve, "__name__": "bridge_test"}
        self.thread = threading.Thread(
            target=lambda: exec(compile(BRIDGE_SRC, "resolve_bridge.py", "exec"), ns), daemon=True)
        self.thread.start()
        self.app = Path(self.tmp.name) / "ResolveClaude"
        for _ in range(60):
            if (self.app / "bridge.json").exists(): break
            time.sleep(0.1)
        if old is None: del os.environ["LOCALAPPDATA"]
        else: os.environ["LOCALAPPDATA"] = old
        self.cfg = json.loads((self.app / "bridge.json").read_text())

    def call(self, op, **args):
        return rpc(self.cfg["port"], {"token": self.cfg["token"], "op": op, "args": args})

    def result(self, op, **args):
        r = self.call(op, **args)
        if not r["ok"]:
            raise AssertionError("%s failed: %s" % (op, r.get("error")))
        return r["result"]

    def stop(self):
        (self.app / "stop.flag").write_text("stop")
        self.thread.join(5)
        self.tmp.cleanup()
