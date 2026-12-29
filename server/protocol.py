"""Shared constants for the Resolve bridge <-> MCP server link."""
import os
from pathlib import Path

APP_DIR = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ResolveClaude"
CONFIG_FILE = APP_DIR / "bridge.json"   # {"port": int, "token": str, "pid": int}
STOP_FILE = APP_DIR / "stop.flag"
OPLOG = APP_DIR / "oplog.jsonl"
BACKUP_DIR = APP_DIR / "backups"
