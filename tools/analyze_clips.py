"""Find the best clips / best segments in a set of video files. READ-ONLY on the sources.
Uses only the local ffmpeg/ffprobe already installed (no downloads, no network).

  python analyze_clips.py OUTDIR clip1.mp4 clip2.mp4 ...  [--seg 3.0] [--top 2]

Writes OUTDIR/report.json and OUTDIR/<clip>_sheet.png (12 evenly spaced frames, left-to-right,
top-to-bottom) so a human/assistant can eyeball the winners. Metrics are *proxies*: they find sharp, well-exposed,
moving, audible footage. They cannot judge content, faces, emotion or story: always look at the sheets.
"""
import json, math, re, subprocess, sys
from pathlib import Path

SAMPLE_FPS = 4          # analysis samples per second
WIN = 1.0               # scoring window (seconds)


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.stdout, p.stderr, p.returncode


def probe(path):
    out, _, rc = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)])
    j = json.loads(out)
    v = next(s for s in j["streams"] if s["codec_type"] == "video")
    num, den = v["avg_frame_rate"].split("/")
    fps = float(num) / float(den) if float(den) else 0.0
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        rot = sd.get("rotation", rot)
    w, h = int(v["width"]), int(v["height"])
    if abs(int(rot)) in (90, 270):
        w, h = h, w
    return {"fps": round(fps, 3), "width": w, "height": h, "duration": float(j["format"]["duration"]),
            "has_audio": any(s["codec_type"] == "audio" for s in j["streams"])}


def metadata_series(cmd):
    """Run an ffmpeg graph ending in metadata=print:file=- and return [(pts_time, {key: float})]."""
    out, _, _ = run(cmd)
    series, cur = [], None
    for line in out.splitlines():
        if line.startswith("frame:"):
            m = re.search(r"pts_time:([0-9.eE+-]+)", line)
            cur = (float(m.group(1)) if m else 0.0, {})
            series.append(cur)
        elif "=" in line and cur is not None:
            k, v = line.split("=", 1)
            try:
                cur[1][k.strip()] = float(v)
            except ValueError:
                pass
    return series


def video_stats(path):
    base = ["ffmpeg", "-v", "error", "-i", str(path), "-an", "-vf"]
    sharp = metadata_series(base + ["fps=%d,scale=640:-2,blurdetect,signalstats,metadata=print:file=-" % SAMPLE_FPS, "-f", "null", "-"])
    motion = metadata_series(base + ["fps=%d,scale=160:-2,format=gray,tblend=all_mode=difference,signalstats,"
                                     "metadata=print:key=lavfi.signalstats.YAVG:file=-" % SAMPLE_FPS, "-f", "null", "-"])
    return sharp, motion


def audio_stats(path):
    return metadata_series(["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-af",
                            "astats=metadata=1:reset=1:length=0.25,ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
                            "-f", "null", "-"])


def scene_cuts(path, thr=0.35):
    _, err, _ = run(["ffmpeg", "-v", "info", "-i", str(path), "-an", "-vf",
                     "select='gt(scene,%s)',showinfo" % thr, "-f", "null", "-"])
    return [float(m.group(1)) for m in re.finditer(r"pts_time:([0-9.]+)", err)]


def bucket(series, key, dur, default=None):
    n = max(1, int(math.ceil(dur / WIN)))
    acc = [[] for _ in range(n)]
    for t, d in series:
        if key in d and math.isfinite(d[key]):
            acc[min(n - 1, int(t / WIN))].append(d[key])
    return [sum(a) / len(a) if a else default for a in acc]


def clamp(x, lo=0.0, hi=1.0): return max(lo, min(hi, x))


def analyze(path, seg, top, outdir):
    info = probe(path)
    dur = info["duration"]
    sharp, motion = video_stats(path)
    blur = bucket(sharp, "lavfi.blur", dur)
    yavg = bucket(sharp, "lavfi.signalstats.YAVG", dur)
    mot = bucket(motion, "lavfi.signalstats.YAVG", dur, 0.0)
    aud = bucket(audio_stats(path), "lavfi.astats.Overall.RMS_level", dur, -90.0) if info["has_audio"] else None
    cuts = scene_cuts(path)
    n = len(blur)
    valid_blur = [b for b in blur if b is not None]
    bmin, bmax = (min(valid_blur), max(valid_blur)) if valid_blur else (0, 1)
    scores = []
    for i in range(n):
        b = blur[i] if blur[i] is not None else bmax
        s_sharp = 1.0 - (b - bmin) / (bmax - bmin) if bmax > bmin else 0.5
        y = yavg[i] if yavg[i] is not None else 0
        s_exp = clamp(1.0 - max(0, 50 - y) / 50) * clamp(1.0 - max(0, y - 205) / 50)
        m = mot[i] or 0.0
        s_mot = clamp(m / 6.0) * (1.0 if m < 25 else clamp(1.0 - (m - 25) / 25))   # some motion good, shake bad
        if aud is not None:
            s_aud = clamp((aud[i] + 50) / 30)                                        # -50 dB..-20 dB
            sc = 0.35 * s_sharp + 0.25 * s_exp + 0.25 * s_mot + 0.15 * s_aud
        else:
            sc = 0.40 * s_sharp + 0.30 * s_exp + 0.30 * s_mot
        scores.append(sc)
    L = max(1, int(round(min(seg, dur))))
    cands = []
    for s in range(0, max(1, n - L + 1)):
        a, b = float(s), float(min(dur, s + L))
        if any(a + 0.2 < c < b - 0.2 for c in cuts):        # never straddle a scene cut
            continue
        cands.append((sum(scores[s:s + L]) / L, a, b))
    cands.sort(reverse=True)
    picked = []
    for sc, a, b in cands:
        if all(b <= pa or a >= pb for _, pa, pb in picked):
            picked.append((sc, a, b))
        if len(picked) >= top:
            break
    sheet = Path(outdir) / (Path(path).stem + "_sheet.png")
    interval = max(dur / 12.0, 0.1)
    run(["ffmpeg", "-v", "error", "-y", "-i", str(path), "-an", "-vf",
         "fps=1/%f,scale=240:-2,tile=4x3:padding=4:margin=4" % interval, "-frames:v", "1", str(sheet)])
    notes = []
    if info["fps"] >= 50: notes.append("high-fps (%.0f): slow-motion candidate" % info["fps"])
    if min(info["width"], info["height"]) < 480: notes.append("low resolution (%dx%d)" % (info["width"], info["height"]))
    if dur < 3: notes.append("very short")
    if not info["has_audio"]: notes.append("no audio")
    return {"file": str(path), **info, "mean_score": round(sum(scores) / n, 3), "scene_cuts": [round(c, 2) for c in cuts],
            "best_segments": [{"start": round(a, 2), "end": round(b, 2), "score": round(sc, 3)} for sc, a, b in picked],
            "per_second": [round(x, 2) for x in scores], "sheet": str(sheet), "sheet_interval_s": round(interval, 2),
            "notes": notes}


def main(argv):
    if len(argv) < 3: sys.exit(__doc__)
    seg, top, args = 3.0, 2, []
    i = 1
    while i < len(argv):
        if argv[i] == "--seg": seg = float(argv[i + 1]); i += 2
        elif argv[i] == "--top": top = int(argv[i + 1]); i += 2
        else: args.append(argv[i]); i += 1
    outdir, files = Path(args[0]), args[1:]
    outdir.mkdir(parents=True, exist_ok=True)
    rep = []
    for f in files:
        try:
            r = analyze(f, seg, top, outdir)
            rep.append(r)
            print("%-34s %5.1fs %4.0ffps %dx%d  score %.2f  best %s" % (
                Path(f).name[:34], r["duration"], r["fps"], r["width"], r["height"], r["mean_score"],
                ", ".join("%.1f-%.1f(%.2f)" % (s["start"], s["end"], s["score"]) for s in r["best_segments"])))
        except Exception as e:
            print("FAILED", f, e)
    rep.sort(key=lambda r: r["best_segments"][0]["score"] if r["best_segments"] else 0, reverse=True)
    (outdir / "report.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    print("report ->", outdir / "report.json")


if __name__ == "__main__":
    main(sys.argv)
