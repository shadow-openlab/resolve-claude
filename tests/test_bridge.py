"""Offline tests: run the real bridge code against a FAKE Resolve in a temp app folder.
Never touches the live bridge, Resolve, or any project. Run with the venv python: -m unittest discover -s tests -v
"""
import ast, json, os, socket, sys, tempfile, threading, time, unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BRIDGE_SRC = (ROOT / "bridge" / "resolve_bridge.py").read_text(encoding="utf-8")
SERVER_SRC = (ROOT / "server" / "mcp_server.py").read_text(encoding="utf-8")


class FakeTimeline:
    def __init__(self):
        self.markers = {}
    def GetName(self): return "T1"
    def AddMarker(self, f, c, n, note, d): self.markers[f] = (c, n); return True
    def GetMarkers(self): return self.markers


class FakeProject:
    def __init__(self): self.tl = FakeTimeline()
    def GetName(self): return "FakeProject"
    def GetCurrentTimeline(self): return self.tl
    def GetTimelineCount(self): return 1
    def GetSetting(self, k): return {"timelineFrameRate": "30", "timelineResolutionWidth": "1920",
                                     "timelineResolutionHeight": "1080"}.get(k)


class FakeResolve:
    def __init__(self): self.proj = FakeProject()
    def GetProductName(self): return "FakeResolve"
    def GetVersionString(self): return "0.0.0"
    def GetCurrentPage(self): return "edit"
    def GetProjectManager(self):
        outer = self
        class PM:
            def GetCurrentProject(self): return outer.proj
        return PM()


def rpc(port, payload):
    with socket.create_connection(("127.0.0.1", port), timeout=5) as s:
        s.sendall((json.dumps(payload) + "\n").encode())
        buf = b""
        while not buf.endswith(b"\n"):
            c = s.recv(65536)
            if not c: break
            buf += c
    return json.loads(buf.decode())


class BridgeProtocol(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        old = os.environ.get("LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = cls.tmp.name
        ns = {"resolve": FakeResolve(), "__name__": "bridge_test"}
        cls.thread = threading.Thread(target=lambda: exec(compile(BRIDGE_SRC, "resolve_bridge.py", "exec"), ns), daemon=True)
        cls.thread.start()
        cls.app = Path(cls.tmp.name) / "ResolveClaude"
        cfg = cls.app / "bridge.json"
        for _ in range(50):
            if cfg.exists(): break
            time.sleep(0.1)
        if old is None: del os.environ["LOCALAPPDATA"]
        else: os.environ["LOCALAPPDATA"] = old
        cls.cfg = json.loads(cfg.read_text())

    @classmethod
    def tearDownClass(cls):
        (cls.app / "stop.flag").write_text("stop")
        cls.thread.join(5)
        cls.tmp.cleanup()

    def call(self, op, token=None, **args):
        return rpc(self.cfg["port"], {"token": token or self.cfg["token"], "op": op, "args": args})

    def test_status(self):
        r = self.call("status")
        self.assertTrue(r["ok"]); self.assertEqual(r["result"]["project"], "FakeProject")

    def test_bad_token_rejected(self):
        r = self.call("status", token="wrong")
        self.assertFalse(r["ok"]); self.assertEqual(r["error"], "bad token")

    def test_unknown_and_dangerous_ops_rejected(self):
        for op in ("eval", "exec", "os_system", "nope"):
            self.assertFalse(self.call(op)["ok"], op)

    def test_marker_color_validated(self):
        self.assertFalse(self.call("add_marker", frame=1, color="Neon")["ok"])
        r = self.call("add_marker", frame=5, color="Red")
        self.assertTrue(r["ok"] and r["result"]["present"])

    def test_loopback_only_and_token_file(self):
        self.assertIn("token", self.cfg); self.assertGreaterEqual(len(self.cfg["token"]), 32)
        self.assertIn('bind(("127.0.0.1"', BRIDGE_SRC)

    def test_oplog_written_without_token(self):
        self.call("status")
        log = (self.app / "oplog.jsonl").read_text()
        self.assertIn('"op": "status"', log); self.assertNotIn(self.cfg["token"], log)


class StaticChecks(unittest.TestCase):
    def test_every_server_tool_has_a_bridge_op(self):
        ops = {n.name[3:] for n in ast.walk(ast.parse(BRIDGE_SRC)) if isinstance(n, ast.FunctionDef) and n.name.startswith("op_")}
        called = {n.args[0].value for n in ast.walk(ast.parse(SERVER_SRC))
                  if isinstance(n, ast.Call) and getattr(n.func, "id", "") == "call" and n.args and isinstance(n.args[0], ast.Constant)}
        self.assertTrue(called); self.assertEqual(called - ops, set())

    def test_no_eval_exec_in_bridge(self):
        for n in ast.walk(ast.parse(BRIDGE_SRC)):
            if isinstance(n, ast.Call) and getattr(n.func, "id", "") in ("eval", "exec", "compile", "__import__"):
                self.fail("forbidden call in bridge: %s" % n.func.id)

    def test_no_network_imports_in_server(self):
        for bad in ("requests", "urllib", "http.client", "httpx", "aiohttp"):
            self.assertNotIn("import " + bad, SERVER_SRC)


@unittest.skipUnless((Path(os.environ.get("LOCALAPPDATA", "")) / "ResolveClaude" / "bridge.json").exists(), "live bridge not running")
class LiveReadOnly(unittest.TestCase):
    def test_live_status(self):
        sys.path.insert(0, str(ROOT / "server"))
        import mcp_server
        r = mcp_server.call("status")
        self.assertTrue(r["ok"], r)


if __name__ == "__main__":
    unittest.main()
