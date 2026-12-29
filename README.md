# resolve-claude: our own Claude -> DaVinci Resolve (Free) bridge

Small, auditable, no third-party code except the official `mcp` SDK. Tested against Resolve 21.0.4.5 (Free).
**Do not auto-update Resolve**: Free 21.1+ removed Python from the Scripts menu, which this design needs.

```
Claude --MCP stdio--> server/mcp_server.py --JSON + token, 127.0.0.1--> bridge/resolve_bridge.py (inside Resolve) --> Resolve API
```

## Setup (once)
1. `powershell -ExecutionPolicy Bypass -File .\scripts\install.ps1`  (copies the bridge into Resolve's Scripts\Utility, creates `.venv`, installs `mcp`)
2. `claude mcp add resolve-claude -- "<repo>\.venv\Scripts\python.exe" "<repo>\server\mcp_server.py"`

## Each session
1. Open Resolve and your project.
2. Workspace > Scripts > Utility > **resolve_bridge** (leave it running; it blocks by design).
3. Ask Claude to call `bridge_status`.
4. To stop: Workspace > Scripts > Utility > **resolve_bridge_stop**, or quit Resolve.

## Tools (32)
Read-only: `bridge_status`, `project_info`, `list_media`, `list_timelines`, `timeline_overview`, `edit_list_get`, `measure_loudness`, `render_status`
Build/edit (additive; originals never modified): `import_media`, `create_bin`, `create_timeline`, `duplicate_timeline`, `edit_list_build`, `append_clips`, `cut_between_cameras`, `set_clip_transform`, `set_retime_quality`, `add_marker`, `insert_title`
Grade/look: `set_cdl`, `set_lut`, `copy_grade`, `export_frame`, `make_lut`, `preview_look`
Local ffmpeg pre-render (new files only): `make_slow_motion`, `make_speed_ramp`, `make_transition_clip`, `process_audio`; analysis: `analyze_clips`
Safety/output: `backup_project`, `render` (needs confirm=true)

Still manual in Resolve 21.0 (no API): native transitions/keyframes, Resolve's own speed %, Fairlight mixer, qualifiers/windows/tracking, Studio AI.

## Behaviour notes
- `append_clips` creates missing video/audio tracks, then **reads the timeline back**; `ok` is true only if items really appeared (`items_added`). Resolve silently drops clips aimed at a missing track, so never trust a bare "placed" count.
- Writes are additive. There is no delete/trim tool; clean up `ZZ_TEST_*` items in Resolve by hand.

## Tests
- Offline (fake Resolve; `LiveReadOnly` needs Resolve open with the bridge running): `.venv\Scripts\python.exe -I -m unittest discover -s tests -v`
- Live, opt-in, additive (scratch project only): `.venv\Scripts\python.exe -I tests\live_write_test.py <clipA> <clipB> [--render]`

See SECURITY.md and SKILL.md.

## Tools
`tools/analyze_clips.py OUTDIR clip... [--seg 3] [--top 2]`: local ffmpeg analysis (read-only) that scores clips/segments and writes contact sheets. 

## License and trademarks
MIT (see LICENSE). Not affiliated with or endorsed by Blackmagic Design. DaVinci Resolve is their trademark.
