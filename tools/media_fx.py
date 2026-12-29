"""Local media effects that Resolve's scripting API cannot do (exact speed %, speed ramps, transitions,
audio loudness/cleanup/ducking) plus procedural colour looks (.cube LUTs). Pure Python + local ffmpeg/ffprobe.

Rules: sources are NEVER modified; every result is a NEW file inside WORK (%LOCALAPPDATA%\\ResolveClaude\\media);
no network. Import the result into Resolve (import_media) and place it with edit_list_build / append_clips.
CLI:  python media_fx.py <command> ...   (see main())
"""
import json, math, os, re, subprocess, sys, time
from pathlib import Path

WORK = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "ResolveClaude" / "media"
VIDEO_EXT = {".mp4", ".mov", ".mkv", ".avi", ".m4v", ".webm", ".mxf", ".mts", ".m2ts"}
AUDIO_EXT = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".aif", ".aiff"}


class FxError(RuntimeError):
    pass


# ---------------------------------------------------------------- helpers
def _ff(args, tool="ffmpeg"):
    p = subprocess.run([tool, "-hide_banner", "-v", "error", *args], capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        raise FxError("%s failed: %s" % (tool, (p.stderr or p.stdout).strip()[-600:]))
    return p


def probe(path):
    p = _ff(["-print_format", "json", "-show_streams", "-show_format", str(path)], "ffprobe")
    j = json.loads(p.stdout)
    v = next((s for s in j["streams"] if s["codec_type"] == "video"), None)
    out = {"duration": float(j["format"]["duration"]),
           "has_audio": any(s["codec_type"] == "audio" for s in j["streams"]), "has_video": v is not None}
    if v:
        n, d = v["avg_frame_rate"].split("/")
        out.update(fps=float(n) / float(d) if float(d) else 0.0, width=int(v["width"]), height=int(v["height"]))
        for sd in v.get("side_data_list", []) or []:
            if abs(int(sd.get("rotation", 0))) in (90, 270):
                out["width"], out["height"] = out["height"], out["width"]
    return out


def _check_in(path, exts):
    f = Path(path)
    if f.suffix.lower() not in exts or not f.is_file():
        raise FxError("Not an existing %s file: %s" % ("/".join(sorted(exts)), path))
    return f


def _out(name, ext):
    WORK.mkdir(parents=True, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", name or "fx").strip("._") or "fx"
    f = WORK / ("%s_%d%s" % (stem, int(time.time() * 1000) % 10**10, ext))
    return f


VENC = ["-c:v", "libx264", "-crf", "14", "-preset", "medium", "-pix_fmt", "yuv420p"]


# ---------------------------------------------------------------- slow motion / speed ramp
def _speed_filters(src_fps, factor, timeline_fps, interpolate):
    """Filter chain for one piece slowed by `factor` (>1 = slower). Real slow-mo needs no invented frames."""
    chain = ["setpts=(PTS-STARTPTS)*%.6f" % factor]
    effective = src_fps / factor
    need_interp = effective < timeline_fps * 0.98 and factor > 1.0001
    if need_interp and interpolate != "none":
        mode = "blend" if interpolate == "blend" else "mci"
        mi = "minterpolate=fps=%g:mi_mode=%s" % (timeline_fps, mode)
        if mode == "mci":
            mi += ":mc_mode=aobmc:me_mode=bidir:vsbmc=1"
        chain.append(mi)
        method = "optical-flow interpolation" if mode == "mci" else "frame blend"
    else:
        chain.append("fps=%g" % timeline_fps)
        method = "true slow motion (source frames only)" if factor > 1.0001 else "normal speed"
    return chain, method


def slow_motion(src, start, end, speed_percent, timeline_fps=30.0, interpolate="auto", out_name=None):
    """Make a NEW video of src[start:end] at speed_percent (50 = half speed). No audio (mute under slow-mo)."""
    f = _check_in(src, VIDEO_EXT)
    if not 5 <= speed_percent <= 400:
        raise FxError("speed_percent must be between 5 and 400")
    info = probe(f)
    if not (0 <= start < end <= info["duration"] + 0.05):
        raise FxError("Bad range %.2f-%.2f for a %.2f s clip" % (start, end, info["duration"]))
    factor = 100.0 / speed_percent
    chain, method = _speed_filters(info["fps"], factor, timeline_fps, interpolate)
    out = _out(out_name or (f.stem + "_slow%d" % speed_percent), ".mp4")
    _ff(["-ss", "%.3f" % start, "-t", "%.3f" % (end - start), "-i", str(f), "-an", "-vf", ",".join(chain), *VENC, str(out)])
    o = probe(out)
    return {"path": str(out), "method": method, "source_fps": info["fps"], "speed_percent": speed_percent,
            "expected_duration": round((end - start) * factor, 3), "duration": round(o["duration"], 3),
            "fps": o["fps"], "frames": int(round(o["duration"] * o["fps"]))}


def speed_ramp(src, start, end, slow_start, slow_end, speed_percent, ease=0.4, timeline_fps=30.0,
               interpolate="auto", out_name=None):
    """NEW video of src[start:end]: normal speed, eased into speed_percent between slow_start..slow_end, eased back out.
    Ease is built from short steps of intermediate speeds. No audio."""
    f = _check_in(src, VIDEO_EXT)
    info = probe(f)
    if not (0 <= start <= slow_start - ease and slow_start < slow_end <= end - ease and end <= info["duration"] + 0.05):
        raise FxError("Need start <= slow_start-ease < slow_end <= end-ease <= duration (%.2f s)" % info["duration"])
    steps = 5
    pieces = [(start, slow_start - ease, 100.0)] if slow_start - ease > start else []
    for i in range(steps):                                  # ease in: 100 -> speed_percent
        a = slow_start - ease + ease * i / steps
        b = slow_start - ease + ease * (i + 1) / steps
        pieces.append((a, b, 100.0 + (speed_percent - 100.0) * (i + 1) / steps))
    pieces.append((slow_start, slow_end, float(speed_percent)))
    for i in range(steps):                                  # ease out: speed_percent -> 100
        a = slow_end + ease * i / steps
        b = slow_end + ease * (i + 1) / steps
        pieces.append((a, b, speed_percent + (100.0 - speed_percent) * (i + 1) / steps))
    if end > slow_end + ease:
        pieces.append((slow_end + ease, end, 100.0))
    parts, labels, methods, expected = [], [], set(), 0.0
    for k, (a, b, pct) in enumerate(pieces):
        chain, m = _speed_filters(info["fps"], 100.0 / pct, timeline_fps, interpolate)
        methods.add(m)
        expected += (b - a) * 100.0 / pct
        parts.append("[0:v]trim=start=%.4f:end=%.4f,%s[v%d]" % (a, b, ",".join(chain), k))
        labels.append("[v%d]" % k)
    graph = ";".join(parts) + ";" + "".join(labels) + "concat=n=%d:v=1:a=0[vout]" % len(pieces)
    out = _out(out_name or (f.stem + "_ramp"), ".mp4")
    _ff(["-i", str(f), "-an", "-filter_complex", graph, "-map", "[vout]", *VENC, str(out)])
    o = probe(out)
    return {"path": str(out), "methods": sorted(methods), "expected_duration": round(expected, 3),
            "duration": round(o["duration"], 3), "fps": o["fps"], "frames": int(round(o["duration"] * o["fps"]))}


# ---------------------------------------------------------------- transitions
XFADE = {"dissolve": "fade", "fade": "fade", "fadeblack": "fadeblack", "fadewhite": "fadewhite",
         "wipeleft": "wipeleft", "wiperight": "wiperight", "slideleft": "slideleft", "slideright": "slideright",
         "slideup": "slideup", "circleopen": "circleopen", "circleclose": "circleclose", "pixelize": "pixelize",
         "zoomin": "zoomin", "radial": "radial", "smoothleft": "smoothleft", "horzopen": "horzopen",
         "distance": "distance", "dip_to_black": "fadeblack", "dip_to_white": "fadewhite"}


def transition(clip_a, a_out, clip_b, b_in, kind="dissolve", duration=0.5, fps=30.0, size=None, out_name=None):
    """Render a transition clip of `duration` seconds blending the last `duration` s before A's out point (a_out)
    into the first `duration` s of B from its in point (b_in). To use it: place A up to a_out-duration, then this clip,
    then B from b_in+duration. Returns those trim points."""
    if kind not in XFADE:
        raise FxError("kind must be one of %s" % sorted(XFADE))
    fa, fb = _check_in(clip_a, VIDEO_EXT), _check_in(clip_b, VIDEO_EXT)
    ia, ib = probe(fa), probe(fb)
    if not 0.1 <= duration <= 3:
        raise FxError("duration must be 0.1-3 s")
    if a_out - duration < 0 or a_out > ia["duration"] + 0.05:
        raise FxError("A needs at least %.2f s before its out point" % duration)
    if b_in < 0 or b_in + duration > ib["duration"] + 0.05:
        raise FxError("B needs at least %.2f s after its in point" % duration)
    w, h = size or (ia["width"], ia["height"])
    w, h = w - w % 2, h - h % 2
    norm = "scale=%d:%d:force_original_aspect_ratio=decrease,pad=%d:%d:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=%g,format=yuv420p,settb=AVTB" % (w, h, w, h, fps)
    both_audio = ia["has_audio"] and ib["has_audio"]
    g = "[0:v]%s[a];[1:v]%s[b];[a][b]xfade=transition=%s:duration=%.3f:offset=0[v]" % (norm, norm, XFADE[kind], duration)
    args = ["-ss", "%.3f" % (a_out - duration), "-t", "%.3f" % duration, "-i", str(fa),
            "-ss", "%.3f" % b_in, "-t", "%.3f" % duration, "-i", str(fb)]
    maps = ["-map", "[v]"]
    if both_audio:
        g += ";[0:a]aresample=48000,aformat=channel_layouts=stereo[x];[1:a]aresample=48000,aformat=channel_layouts=stereo[y];[x][y]acrossfade=d=%.3f[aout]" % duration
        maps += ["-map", "[aout]", "-c:a", "aac", "-b:a", "192k"]
    else:
        maps += ["-an"]
    out = _out(out_name or ("%s_%s_%s" % (kind, fa.stem[:12], fb.stem[:12])), ".mp4")
    _ff([*args, "-filter_complex", g, *maps, *VENC, "-t", "%.3f" % duration, str(out)])
    o = probe(out)
    return {"path": str(out), "kind": kind, "duration": round(o["duration"], 3), "audio": both_audio,
            "place_A_until_seconds": round(a_out - duration, 3), "place_B_from_seconds": round(b_in + duration, 3),
            "edit_list_hint": "A[..%.3f] + this clip + B[%.3f..]" % (a_out - duration, b_in + duration)}


# ---------------------------------------------------------------- audio
def loudness(path):
    """Integrated loudness (LUFS) and true peak of a file's audio."""
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af",
                        "loudnorm=I=-14:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    m = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr, re.S)
    if not m:
        raise FxError("Could not measure loudness: %s" % p.stderr[-300:])
    j = json.loads(m.group(0))
    return {"integrated_lufs": float(j["input_i"]), "true_peak_db": float(j["input_tp"]), "lra": float(j["input_lra"]),
            "_raw": j}


DIALOGUE = "highpass=f=100,afftdn=nr=10:nf=-40,acompressor=threshold=-24dB:ratio=3:attack=10:release=150:makeup=2,deesser=i=0.25"


def _pre_graph(preset, music_db):
    """Filter graph that ends in the label [pre] (audio before the final loudness stage)."""
    if preset == "normalize":
        return "[0:a]anull[pre]"
    if preset == "dialogue":
        return "[0:a]%s[pre]" % DIALOGUE
    return ("[0:a]aresample=48000,aformat=channel_layouts=stereo,asplit=2[voice][key];"
            "[1:a]aresample=48000,aformat=channel_layouts=stereo,volume=%gdB[mus];"
            "[mus][key]sidechaincompress=threshold=0.03:ratio=8:attack=30:release=350[ducked];"
            "[voice][ducked]amix=inputs=2:duration=first:normalize=0[pre]" % music_db)


def audio_fx(src, preset="dialogue", target_lufs=-14.0, music=None, music_db=-18.0, out_name=None):
    """NEW file with processed audio. preset: 'normalize' (loudness only), 'dialogue' (high-pass 100 Hz, light denoise,
    3:1 compression, de-ess, loudness), 'music_duck' (src = voice, music = bed ducked under the voice, loudness).
    Video stream (if any) is copied untouched. Two-pass loudnorm for an accurate target; true peak <= -1.5 dBTP."""
    if preset not in ("normalize", "dialogue", "music_duck"):
        raise FxError("preset must be normalize, dialogue or music_duck")
    f = _check_in(src, VIDEO_EXT | AUDIO_EXT)
    info = probe(f)
    if not info["has_audio"]:
        raise FxError("Source has no audio")
    if not -30 <= target_lufs <= -8:
        raise FxError("target_lufs must be between -30 and -8")
    inputs = ["-i", str(f)]
    if preset == "music_duck":
        if not music:
            raise FxError("music_duck needs a music file")
        inputs += ["-stream_loop", "-1", "-i", str(_check_in(music, VIDEO_EXT | AUDIO_EXT))]
    pre = _pre_graph(preset, music_db)
    dur = "%.3f" % info["duration"]
    p = subprocess.run(["ffmpeg", "-hide_banner", "-nostats", *inputs, "-vn", "-filter_complex",
                        pre + ";[pre]loudnorm=I=%g:TP=-1.5:LRA=11:print_format=json[o]" % target_lufs,
                        "-map", "[o]", "-t", dur, "-f", "null", "-"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    mm = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", p.stderr, re.S)
    if p.returncode != 0 or not mm:
        raise FxError("loudness measure failed: %s" % p.stderr[-400:])
    j = json.loads(mm.group(0))
    ln = ("loudnorm=I=%g:TP=-1.5:LRA=11:measured_I=%s:measured_TP=%s:measured_LRA=%s:measured_thresh=%s:offset=%s:linear=true"
          % (target_lufs, j["input_i"], j["input_tp"], j["input_lra"], j["input_thresh"], j["target_offset"]))
    graph = pre + ";[pre]" + ln + "[a]"
    out = _out(out_name or (f.stem + "_" + preset), ".mp4" if info["has_video"] else ".wav")
    cmd = [*inputs, "-filter_complex", graph]
    if info["has_video"]:
        cmd += ["-map", "0:v", "-map", "[a]", "-c:v", "copy", "-c:a", "aac", "-b:a", "192k"]
    else:
        cmd += ["-map", "[a]", "-ar", "48000"]
    _ff([*cmd, "-t", dur, str(out)])
    res = loudness(out)
    return {"path": str(out), "preset": preset, "before_lufs": float(j["input_i"]), "after_lufs": res["integrated_lufs"],
            "after_true_peak_db": res["true_peak_db"], "target_lufs": target_lufs}


# ---------------------------------------------------------------- colour looks (.cube LUTs)
def _clamp(x): return 0.0 if x < 0 else 1.0 if x > 1 else x
def _smooth(x): x = _clamp(x); return x * x * (3 - 2 * x)
def _scurve(x, k): return x + k * (_smooth(x) - x)
def _luma(r, g, b): return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _sat(r, g, b, s):
    y = _luma(r, g, b)
    return y + (r - y) * s, y + (g - y) * s, y + (b - y) * s


def _look_teal_orange(r, g, b):
    y = _luma(r, g, b)
    sh, hi = (1 - _smooth(y * 1.6)), _smooth((y - 0.35) * 1.6)
    r, g, b = r - 0.045 * sh + 0.05 * hi, g + 0.012 * sh - 0.006 * hi, b + 0.06 * sh - 0.05 * hi
    r, g, b = (_scurve(c, 0.35) for c in (r, g, b))
    return _sat(r, g, b, 1.06)


def _look_warm_golden(r, g, b):
    y = _luma(r, g, b)
    hi = _smooth((y - 0.25) * 1.5)
    r, g, b = r + 0.06 * hi + 0.01, g + 0.025 * hi, b - 0.05 * hi
    r, g, b = (_scurve(c, 0.2) * 0.97 + 0.02 for c in (r, g, b))
    return _sat(r, g, b, 1.04)


def _look_bleach_bypass(r, g, b):
    y = _luma(r, g, b)
    r, g, b = _sat(r, g, b, 0.6)
    r, g, b = (_scurve(c, 0.55) for c in (r, g, b))
    r, g, b = (c * 0.8 + y * 0.2 for c in (r, g, b))
    return r, g, b


def _look_film_fade(r, g, b):
    y = _luma(r, g, b)
    sh, hi = 1 - _smooth(y * 2), _smooth((y - 0.5) * 2)
    r, g, b = r - 0.01 * sh + 0.02 * hi, g + 0.005 * sh, b + 0.02 * sh - 0.015 * hi
    r, g, b = (0.045 + 0.93 * _scurve(c, 0.18) for c in (r, g, b))
    return _sat(r, g, b, 0.9)


def _look_cool_clean(r, g, b):
    r, g, b = r - 0.015, g, b + 0.025
    r, g, b = (_scurve(c, 0.25) for c in (r, g, b))
    return _sat(r, g, b, 1.02)


def _look_bw_contrast(r, g, b):
    y = _scurve(_luma(r, g, b), 0.5)
    return y, y, y


LOOKS = {"teal_orange": _look_teal_orange, "warm_golden": _look_warm_golden, "bleach_bypass": _look_bleach_bypass,
         "film_fade": _look_film_fade, "cool_clean": _look_cool_clean, "bw_contrast": _look_bw_contrast}


def make_lut(look, strength=1.0, size=33, out_name=None):
    """Write a 3D .cube LUT for a named look (our own formulas; Rec.709-ish input). strength 0..1 blends with identity."""
    if look not in LOOKS:
        raise FxError("look must be one of %s" % sorted(LOOKS))
    if not 0.0 <= strength <= 1.0:
        raise FxError("strength must be 0..1")
    if not 17 <= size <= 65:
        raise FxError("size must be 17..65")
    fn, n = LOOKS[look], size
    out = _out(out_name or ("%s_%d" % (look, int(strength * 100))), ".cube")
    lines = ["TITLE \"%s %d%%\"" % (look, int(strength * 100)), "LUT_3D_SIZE %d" % n, "DOMAIN_MIN 0.0 0.0 0.0", "DOMAIN_MAX 1.0 1.0 1.0"]
    for bi in range(n):
        for gi in range(n):
            for ri in range(n):                      # red varies fastest (.cube convention)
                r0, g0, b0 = ri / (n - 1), gi / (n - 1), bi / (n - 1)
                r1, g1, b1 = fn(r0, g0, b0)
                lines.append("%.6f %.6f %.6f" % (_clamp(r0 + strength * (r1 - r0)), _clamp(g0 + strength * (g1 - g0)),
                                                 _clamp(b0 + strength * (b1 - b0))))
    out.write_text("\n".join(lines) + "\n", encoding="ascii")
    return {"path": str(out), "look": look, "strength": strength, "size": n}


def preview_look(image_or_video, lut, at=1.0, out_name=None):
    """Apply a .cube LUT to one frame (at seconds) and write a PNG, so the look can be judged without Resolve."""
    f = _check_in(image_or_video, VIDEO_EXT | {".png", ".jpg", ".jpeg"})
    l = Path(lut)
    if l.suffix.lower() != ".cube" or not l.is_file():
        raise FxError("lut must be an existing .cube file")
    out = _out(out_name or (f.stem + "_look"), ".png")
    lutp = str(l).replace("\\", "/").replace(":", "\\:")
    pre = ["-ss", "%.2f" % at] if f.suffix.lower() in VIDEO_EXT else []
    _ff([*pre, "-i", str(f), "-frames:v", "1", "-vf", "lut3d=file='%s'" % lutp, str(out)])
    return {"path": str(out)}


# ---------------------------------------------------------------- CLI
def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    cmd, a = argv[1], argv[2:]
    try:
        if cmd == "slow":       r = slow_motion(a[0], float(a[1]), float(a[2]), float(a[3]))
        elif cmd == "ramp":     r = speed_ramp(a[0], float(a[1]), float(a[2]), float(a[3]), float(a[4]), float(a[5]))
        elif cmd == "transition": r = transition(a[0], float(a[1]), a[2], float(a[3]), a[4], float(a[5]))
        elif cmd == "audio":    r = audio_fx(a[0], a[1], float(a[2]) if len(a) > 2 else -14.0, a[3] if len(a) > 3 else None)
        elif cmd == "lut":      r = make_lut(a[0], float(a[1]) if len(a) > 1 else 1.0)
        elif cmd == "loudness": r = {k: v for k, v in loudness(a[0]).items() if k != "_raw"}
        else: sys.exit(__doc__)
    except FxError as e:
        sys.exit("ERROR: %s" % e)
    print(json.dumps(r, indent=1))


if __name__ == "__main__":
    main(sys.argv)
