"""tools/media_fx.py: slow motion, speed ramps, transitions, audio, LUT looks. Real ffmpeg on tiny generated clips;
results go to a temp WORK folder; sources must stay byte-identical."""
import hashlib, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))
import media_fx as fx  # noqa: E402

HAVE = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def make(path, rate, secs=4, audio_db=-20, kind="testsrc2", tone=330):
    af = ["-af", "volume=%gdB" % audio_db] if audio_db is not None else []
    cmd = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "%s=duration=%d:size=320x180:rate=%d" % (kind, secs, rate)]
    if audio_db is not None:
        cmd += ["-f", "lavfi", "-i", "sine=frequency=%d:duration=%d" % (tone, secs), *af, "-shortest"]
    subprocess.run([*cmd, "-pix_fmt", "yuv420p", str(path)], check=True)


def sha(p): return hashlib.sha256(Path(p).read_bytes()).hexdigest()


@unittest.skipUnless(HAVE, "ffmpeg/ffprobe not installed")
class FxTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        d = Path(cls.tmp.name)
        cls.old_work, fx.WORK = fx.WORK, d / "work"
        cls.hi60, cls.lo30, cls.b30, cls.silent = d / "hi60.mp4", d / "lo30.mp4", d / "b30.mp4", d / "silent.mp4"
        make(cls.hi60, 60); make(cls.lo30, 30, audio_db=-35); make(cls.b30, 30, kind="smptebars", tone=550)
        make(cls.silent, 30, audio_db=None)
        cls.music = d / "music.wav"
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=220:duration=4", str(cls.music)], check=True)
        cls.hashes = {p: sha(p) for p in (cls.hi60, cls.lo30, cls.b30, cls.music)}

    @classmethod
    def tearDownClass(cls):
        for p, h in cls.hashes.items():
            assert sha(p) == h, "source modified: %s" % p
        fx.WORK = cls.old_work
        cls.tmp.cleanup()

    # ---- slow motion
    def test_slow_motion_true_on_high_fps(self):
        r = fx.slow_motion(self.hi60, 1, 3, 50)
        self.assertIn("true slow motion", r["method"])
        self.assertAlmostEqual(r["duration"], 4.0, delta=0.1); self.assertEqual(r["fps"], 30.0)
        self.assertTrue(Path(r["path"]).is_file()); self.assertTrue(Path(r["path"]).is_relative_to(fx.WORK))

    def test_slow_motion_interpolates_on_30fps(self):
        r = fx.slow_motion(self.lo30, 1, 3, 50)
        self.assertIn("interpolation", r["method"]); self.assertAlmostEqual(r["duration"], 4.0, delta=0.25)

    def test_slow_motion_speed_up_and_blend(self):
        r = fx.slow_motion(self.lo30, 0, 4, 200)                      # 2x fast
        self.assertAlmostEqual(r["duration"], 2.0, delta=0.15)
        r = fx.slow_motion(self.lo30, 0, 2, 50, interpolate="blend")
        self.assertIn("blend", r["method"])

    def test_slow_motion_validation(self):
        for args in ((self.hi60, 0, 3, 1), (self.hi60, 0, 3, 900), (self.hi60, 3, 1, 50), (self.hi60, 0, 99, 50)):
            with self.assertRaises(fx.FxError): fx.slow_motion(*args)
        with self.assertRaises(fx.FxError): fx.slow_motion(Path(self.tmp.name) / "nope.mp4", 0, 1, 50)
        with self.assertRaises(fx.FxError): fx.slow_motion(self.music, 0, 1, 50)      # not a video extension

    # ---- speed ramp
    def test_speed_ramp_duration_and_order_checks(self):
        r = fx.speed_ramp(self.hi60, 0, 4, 1.5, 2.5, 40, ease=0.4)
        self.assertAlmostEqual(r["duration"], r["expected_duration"], delta=r["expected_duration"] * 0.06)
        self.assertGreater(r["duration"], 4.0)                                           # slower than real time overall
        with self.assertRaises(fx.FxError): fx.speed_ramp(self.hi60, 0, 4, 0.2, 2.5, 40, ease=0.4)   # ease before start
        with self.assertRaises(fx.FxError): fx.speed_ramp(self.hi60, 0, 4, 2.5, 1.5, 40)

    # ---- transitions
    def test_transition_clip_and_trim_points(self):
        r = fx.transition(self.lo30, 3.5, self.b30, 1.0, "dissolve", 0.6)
        self.assertAlmostEqual(r["duration"], 0.6, delta=0.07); self.assertTrue(r["audio"])
        self.assertAlmostEqual(r["place_A_until_seconds"], 2.9); self.assertAlmostEqual(r["place_B_from_seconds"], 1.6)
        for kind in ("fadeblack", "wipeleft", "circleopen"):
            self.assertAlmostEqual(fx.transition(self.lo30, 3, self.b30, 0, kind, 0.4)["duration"], 0.4, delta=0.07)

    def test_transition_without_audio_and_validation(self):
        self.assertFalse(fx.transition(self.silent, 3, self.b30, 0, "fade", 0.5)["audio"])
        for args in ((self.lo30, 3, self.b30, 0, "nope", 0.5), (self.lo30, 0.2, self.b30, 0, "fade", 0.5),
                     (self.lo30, 3, self.b30, 3.9, "fade", 0.5), (self.lo30, 3, self.b30, 0, "fade", 9)):
            with self.assertRaises(fx.FxError): fx.transition(*args)

    # ---- audio
    def test_normalize_hits_target(self):
        self.assertLess(fx.loudness(self.lo30)["integrated_lufs"], -30)
        r = fx.audio_fx(self.lo30, "normalize", -14)
        self.assertAlmostEqual(r["after_lufs"], -14.0, delta=0.8); self.assertLessEqual(r["after_true_peak_db"], -1.0)
        r16 = fx.audio_fx(self.lo30, "normalize", -16)
        self.assertAlmostEqual(r16["after_lufs"], -16.0, delta=0.8)

    def test_dialogue_and_music_duck(self):
        r = fx.audio_fx(self.lo30, "dialogue", -14)
        self.assertAlmostEqual(r["after_lufs"], -14.0, delta=1.0)
        self.assertEqual(fx.probe(r["path"])["has_video"], True)                         # video stream kept
        r = fx.audio_fx(self.lo30, "music_duck", -14, music=self.music, music_db=-18)
        self.assertAlmostEqual(r["after_lufs"], -14.0, delta=1.0)

    def test_audio_validation(self):
        with self.assertRaises(fx.FxError): fx.audio_fx(self.silent, "normalize")        # no audio
        with self.assertRaises(fx.FxError): fx.audio_fx(self.lo30, "music_duck")         # missing music
        with self.assertRaises(fx.FxError): fx.audio_fx(self.lo30, "bogus")
        with self.assertRaises(fx.FxError): fx.audio_fx(self.lo30, "normalize", 5)

    # ---- LUTs
    def _read_cube(self, path):
        lines = Path(path).read_text().splitlines()
        n = int(next(l.split()[1] for l in lines if l.startswith("LUT_3D_SIZE")))
        data = [tuple(map(float, l.split())) for l in lines if l and l[0] in "0123456789"]
        return n, data

    def test_every_look_is_a_valid_cube(self):
        for look in fx.LOOKS:
            n, data = self._read_cube(fx.make_lut(look, 0.7, size=17)["path"])
            self.assertEqual(n, 17); self.assertEqual(len(data), 17 ** 3)
            self.assertTrue(all(0.0 <= c <= 1.0 for row in data for c in row), look)

    def test_lut_strength_zero_is_identity_and_teal_orange_direction(self):
        n, data = self._read_cube(fx.make_lut("teal_orange", 0.0, size=17)["path"])
        for i in (0, 100, 17 * 17 * 17 - 1, 2000):
            r, g, b = i % 17, (i // 17) % 17, i // 289
            for got, want in zip(data[i], (r / 16, g / 16, b / 16)): self.assertAlmostEqual(got, want, places=5)
        n, data = self._read_cube(fx.make_lut("teal_orange", 1.0, size=17)["path"])
        dark, bright = data[2 + 2 * 17 + 2 * 289], data[13 + 13 * 17 + 13 * 289]       # ~0.125 grey and ~0.81 grey
        self.assertGreater(dark[2], dark[0])                                            # shadows lean blue/teal
        self.assertGreater(bright[0], bright[2])                                        # highlights lean warm/orange
        bw = self._read_cube(fx.make_lut("bw_contrast", 1.0, size=17)["path"])[1][5 + 9 * 17 + 3 * 289]
        self.assertAlmostEqual(bw[0], bw[1]); self.assertAlmostEqual(bw[1], bw[2])

    def test_lut_validation_and_preview(self):
        for args in (("nope",), ("teal_orange", 2.0), ("teal_orange", 1.0, 5)):
            with self.assertRaises(fx.FxError): fx.make_lut(*args)
        lut = fx.make_lut("warm_golden", 1.0, size=17)["path"]
        png = fx.preview_look(self.lo30, lut, 1.0)["path"]
        self.assertTrue(Path(png).is_file() and Path(png).stat().st_size > 500)
        with self.assertRaises(fx.FxError): fx.preview_look(self.lo30, str(self.music))


if __name__ == "__main__":
    unittest.main()
