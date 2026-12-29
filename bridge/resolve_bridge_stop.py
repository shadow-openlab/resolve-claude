# Workspace > Scripts > Utility > resolve_bridge_stop : asks the running bridge to exit.
import os
from pathlib import Path

d = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ResolveClaude"
d.mkdir(parents=True, exist_ok=True)
(d / "stop.flag").write_text("stop")
print("[ResolveClaude] stop requested")
