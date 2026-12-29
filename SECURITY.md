# Threat model

**Assets:** your Resolve projects and media. **Attackers considered:** other local processes, web pages (CSRF/DNS rebinding), a prompt-injected Claude.

| Control | Detail |
|---|---|
| Loopback only | Bridge binds `127.0.0.1` on a random port. No CORS, no HTTP. |
| Token | Random 48-hex-char token per bridge session, in `%LOCALAPPDATA%\ResolveClaude\bridge.json` (user profile ACLs). Checked with constant-time compare. Token never logged. |
| Whitelist | Only `op_*` functions run. No eval/exec/shell/arbitrary-file tool (enforced by a test). |
| Validated writes | Marker colors and Inspector property names are allow-listed; writes are read back and reported. |
| Non-destructive edits | No delete/trim of existing timeline items. Camera cuts build a new timeline. `duplicate_timeline` and `backup_project` exist for safety. |
| Audit log | Every authenticated call: `%LOCALAPPDATA%\ResolveClaude\oplog.jsonl` (time, op, ok). |
| Local analysis only | `analyze_clips` runs the local `tools/analyze_clips.py` (ffmpeg/ffprobe, `python -I`) on video files you name (extension-checked, must exist); read-only on sources; writes only to `%LOCALAPPDATA%\ResolveClaude\analysis` (or a chosen folder). No upload. |
| Pre-render effects | `make_slow_motion`, `make_speed_ramp`, `make_transition_clip`, `process_audio`, `make_lut`, `preview_look` call fixed ffmpeg argument lists (no shell, no user-supplied filter strings) on existing, extension-checked files; results are written only inside the app `media` folder with sanitised names; sources are never modified (tests assert byte-identical hashes). |
| Gated output | `render` refuses unless `confirm=true`; `export_frame` only writes PNGs inside the app `frames` folder (name sanitised); `set_lut` only accepts existing .cube/.3dl/.dat files; `set_cdl` ranges are validated. |
| No network | Server and bridge make no outbound connections; no telemetry. |
| Kill switch | `resolve_bridge_stop` script or quit Resolve. Bridge removes its token file on exit. |

**Residual risks:** any process running as you can read `bridge.json` and use the bridge while it runs (stop it when idle). `import_media` accepts any existing path you give it (read-only import into the pool). The oplog does not record arguments.
