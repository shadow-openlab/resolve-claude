---
name: resolve-claude
description: Use the resolve-claude MCP tools to inspect and edit DaVinci Resolve Free projects safely.
---
# Using the Resolve tools safely
1. Always call `bridge_status` first. If it fails, tell the user to start Workspace > Scripts > Utility > resolve_bridge.
2. Inspect before changing: `project_info`, `list_media`, `timeline_overview`.
3. Before any write session: `backup_project`, and `duplicate_timeline` if modifying a real timeline's context.
4. Prefer new timelines over changing existing ones. `cut_between_cameras` already does this.
5. Frames: `append_clips` end is EXCLUSIVE; marker frames are relative to timeline start.
6. Every write returns requested/actual/ok. If `ok` is false, report it; do not assume success.
7. Resolve 21.0 has no razor/trim/transition/speed API: rebuild via a new timeline from frame ranges.
8. Studio-only features (transcription, Magic Mask) fail on Free; say so rather than retrying.
9. Never render or delete anything without the user's explicit OK.
