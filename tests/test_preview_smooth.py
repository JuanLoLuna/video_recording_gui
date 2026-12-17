"""satellite preview, smooth mode: persistent decoder fed every unit, resync at the next IDR, rate limit,
RGB picture, the satellite window's settings; keyframes mode (the laptop window) unchanged."""
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "satellite"))
import preview_logic as pl  # noqa: E402
import camera_pc_logic as cl  # noqa: E402
import window_logic as wl  # noqa: E402

try:
    import av  # noqa: F401
    import numpy  # noqa: F401
    HAVE_AV = True
except Exception:  # noqa: BLE001
    HAVE_AV = False

SC = b"\x00\x00\x00\x01"
IDR, P = SC + b"\x65xyz", SC + b"\x41pp"


class FakeControl:
    connected = False
    _thread = None


class FakeDecoder:
    """Records what it was given; no PyAV."""
    instances = []

    def __init__(self):
        self.calls, self.resets = [], 0
        FakeDecoder.instances.append(self)

    def reset(self):
        self.resets += 1

    def decode(self, data, want, width=640):
        self.calls.append((data, want))
        return (2, 2, 8, b"\x07" * 16) if want else None


def worker(mode="smooth", fps=12.0, t=None, **kw):
    import preview
    clock = t if t is not None else (lambda: 100.0)
    return preview.PreviewWorker(FakeControl(), "sat_cam1", fps, clock=clock, mode=mode,
                                 decoder_factory=FakeDecoder, **kw)


def drain(w, n=None):
    out = []
    while not w.q.empty() and (n is None or len(out) < n):
        out.append(w.q.get_nowait())
    return out


class SmoothQueueTests(unittest.TestCase):
    def test_waits_for_first_idr_then_everything_is_queued(self):
        w = worker()
        w.on_image(12, P, 1.0)
        w.on_image(12, P, 1.1)
        self.assertTrue(w.q.empty())                               # P-frames before the first IDR are skipped
        w.on_image(12, IDR, 1.2)
        w.on_image(12, P, 1.3)
        w.on_image(12, P, 1.4)
        items = drain(w)
        self.assertEqual([d for d, _ in items], [IDR, P, P])      # ALL access units, not only keyframes
        self.assertEqual([f for _, f in items], [True, False, False])   # only the first starts the decoder afresh
        self.assertEqual(w.dropped, 2)

    def test_queue_full_drops_until_next_idr_and_marks_restart(self):
        w = worker(queue_len=3)
        for i, d in enumerate([IDR, P, P, P, P, P]):               # 4th unit finds the queue full
            w.on_image(12, d, i)
        self.assertEqual(len(drain(w)), 3)
        w.on_image(12, P, 7.0)                                     # gap in the chain: still dropped
        self.assertTrue(w.q.empty())
        w.on_image(12, IDR, 8.0)
        w.on_image(12, P, 8.1)
        items = drain(w)
        self.assertEqual([(d, f) for d, f in items], [(IDR, True), (P, False)])   # IDR restarts the decoder

    def test_on_image_never_blocks_when_full(self):
        w = worker(queue_len=1)
        t0 = time.perf_counter()
        for i in range(1000):
            w.on_image(12, IDR if i == 0 else P, i)
        self.assertLess(time.perf_counter() - t0, 0.5)

    def test_not_h264_and_off_texts_unchanged(self):
        w = worker()
        w.on_image(3, b"zz", 1.0)
        self.assertIn("not H264", w.snapshot(1.0)["error"])
        self.assertTrue(w.q.empty())
        w.set_enabled(False)
        self.assertEqual(w.snapshot(2.0)["error"], "preview off")
        self.assertEqual(pl.picture_caption(None, None), "no picture (waiting for the first keyframe)")

    def test_resubscribe_and_enable_restart_at_idr(self):
        w = worker()
        w.on_image(12, IDR, 1.0)
        drain(w)
        w.set_enabled(False)
        w.set_enabled(True)
        w.on_image(12, P, 2.0)
        self.assertTrue(w.q.empty())


class SmoothDecodeLoopTests(unittest.TestCase):
    def run_loop(self, w, items):
        for it in items:
            w.q.put_nowait(it)
        th = threading.Thread(target=w._decode_loop, daemon=True)
        th.start()
        end = time.monotonic() + 5
        while time.monotonic() < end and not w.q.empty():
            time.sleep(0.01)
        time.sleep(0.1)
        w.stop_flag.set()
        th.join(2)

    def test_every_unit_decoded_only_rate_limited_ones_shown(self):
        FakeDecoder.instances.clear()

        def clock():                  # 30 units/s: time follows the number of units decoded so far
            return (len(FakeDecoder.instances[-1].calls) if FakeDecoder.instances else 0) / 30
        w = worker(fps=12.0, t=clock, queue_len=200)
        self.run_loop(w, [(IDR if i == 0 else P, i == 0) for i in range(90)])   # 3 s
        dec = FakeDecoder.instances[0]
        self.assertEqual(len(dec.calls), 90)                       # decoded all
        shown = sum(1 for _, want in dec.calls if want)
        self.assertIn(shown, range(35, 38))                        # 12/s over 3 s
        self.assertEqual(w.picture_seq, shown)

    def test_fresh_flag_resets_decoder(self):
        FakeDecoder.instances.clear()
        w = worker()
        self.run_loop(w, [(IDR, True), (P, False), (IDR, True), (P, False)])
        self.assertEqual(FakeDecoder.instances[0].resets, 1)       # created at the first, reset at the second

    def test_decode_error_text_and_resync(self):
        class Boom(FakeDecoder):
            def decode(self, data, want, width=640):
                raise ValueError("bad")
        import preview
        w = preview.PreviewWorker(FakeControl(), "sat_cam1", 12.0, mode="smooth", decoder_factory=Boom)
        self.run_loop(w, [(IDR, True)])
        self.assertEqual(w.error, "decode failed: ValueError: bad")
        w.on_image(12, P, 1.0)                                     # waits for an IDR again
        self.assertTrue(w.q.empty())

    def test_paced_limiter_gives_requested_rate(self):
        r = pl.RateLimiter(12.0, paced=True)
        n = sum(r.allow(i / 30) for i in range(300))               # 10 s of 30 frames/s
        self.assertIn(n, range(119, 122))
        self.assertFalse(pl.RateLimiter(0, paced=True).allow(1.0))
        old = pl.RateLimiter(12.0)                                 # default behaviour unchanged
        self.assertEqual(sum(old.allow(i / 30) for i in range(300)), 100)


class RgbAndSettingsTests(unittest.TestCase):
    def test_snapshot_format_by_mode(self):
        self.assertEqual(worker("smooth").snapshot(0.0)["picture_format"], "rgb888")
        self.assertEqual(worker("keyframes").snapshot(0.0)["picture_format"], "gray")
        self.assertEqual(worker("keyframes").q.maxsize, 1)         # keyframes mode unchanged
        self.assertEqual(worker("nonsense").mode, "keyframes")

    def test_satellite_mode_and_rate(self):
        f = cl.preview_mode_fps
        every = ("smooth", 1000.0)
        self.assertEqual(f(cl.DEFAULT_SETTINGS), every)
        self.assertEqual(f({"preview_max_fps": 1}), every)                 # settings file from before the smooth preview
        self.assertEqual(f({"preview_fps": 12}), ("smooth", 12.0))
        self.assertEqual(f({"preview_max_fps": 0}), ("smooth", 0.0))       # off stays off
        self.assertEqual(f({"preview_fps": 0}), ("smooth", 0.0))
        self.assertEqual(f({"preview_mode": "keyframes", "preview_max_fps": 1}), ("keyframes", 1.0))
        self.assertEqual(f({"preview_mode": "bogus", "preview_fps": "x"}), ("smooth", 0.0))

    def test_every_frame_shown_at_30(self):
        lim = pl.RateLimiter(cl.preview_mode_fps(cl.DEFAULT_SETTINGS)[1], paced=True)
        jitter = [0, 0.012, -0.011, 0.02, -0.004]
        self.assertEqual(sum(lim.allow(i / 30 + jitter[i % 5]) for i in range(300)), 300)

    def test_width_follows_the_shown_size(self):
        self.assertEqual([cl.preview_width(x) for x in (50, 961, 1264.4, 2400)], [160, 960, 1264, 1280])
        w = worker()
        w.set_width(1200)
        self.assertEqual(w.width, 1200)
        self.assertEqual(w.latest(), (0, None, "rgb888"))

    def test_laptop_window_stays_grey(self):
        self.assertEqual(wl.DEFAULTS["preview_max_fps"], 1)
        self.assertEqual(worker("keyframes").latest()[2], "gray")


class QImageRgbTests(unittest.TestCase):
    def test_rgb888_snapshot_makes_a_colour_qimage(self):
        try:
            from PyQt6 import QtGui
        except Exception:  # noqa: BLE001
            self.skipTest("PyQt6 not available")
        w, h = 5, 2                                                # 15 bytes/row -> stride 16
        stride = (w * 3 + 3) // 4 * 4
        row = bytes([255, 0, 0] * w) + b"\x00" * (stride - w * 3)
        img = QtGui.QImage(row * h, w, h, stride, QtGui.QImage.Format.Format_RGB888).copy()
        c = img.pixelColor(4, 1)
        self.assertEqual((c.red(), c.green(), c.blue()), (255, 0, 0))


@unittest.skipUnless(HAVE_AV and shutil.which("ffmpeg"), "PyAV or ffmpeg not available")
class RealStreamTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        clip = Path(cls.tmp.name) / "c.h264"
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=30",
                        "-t", "3", "-c:v", "libx264", "-g", "30", "-bf", "0", "-pix_fmt", "yuv420p", "-f", "h264",
                        str(clip)], check=True)
        import av as _av
        c = _av.open(str(clip))
        cls.units = [bytes(p) for p in c.demux(video=0) if p.size]
        c.close()

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_rgb_picture_shape_and_stride(self):
        import preview
        d = preview.H264StreamDecoder()
        pic = d.decode(self.units[0], True, 150)                   # width 150 -> 450 bytes/row, padded to 452
        w, h, stride, data = pic
        self.assertEqual((w, h), (150, 112))
        self.assertEqual(stride, 452)
        self.assertEqual(stride % 4, 0)
        self.assertEqual(len(data), stride * h)
        arr = numpy.frombuffer(data, numpy.uint8).reshape(h, stride)[:, :w * 3].reshape(h, w, 3)
        self.assertGreater(int(arr[..., 0].astype(int).std() + arr[..., 1].astype(int).std()), 5)
        self.assertGreater(int(abs(arr[..., 0].astype(int) - arr[..., 2].astype(int)).mean()), 3)   # colour, not grey
        self.assertIsNone(d.decode(self.units[1], False))          # decoded but not converted

    def test_resync_after_dropped_p_frame(self):
        import preview
        w = preview.PreviewWorker(FakeControl(), "sat_cam1", 1000.0, width=160, mode="smooth", queue_len=64)
        seen = []
        orig = preview.H264StreamDecoder.decode

        def spy(self, data, want, width=640):
            seen.append(pl.is_keyframe(data))
            return orig(self, data, want, width)
        preview.H264StreamDecoder.decode = spy
        self.addCleanup(setattr, preview.H264StreamDecoder, "decode", orig)
        th = threading.Thread(target=w._decode_loop, daemon=True)
        th.start()
        self.addCleanup(w.stop_flag.set)
        u = self.units
        for x in u[0:5]:                                           # IDR + 4 P
            w.on_image(12, x, 0.0)
        # drop u[5] by simulating overflow: the worker is told the chain is broken
        w._need_key = True
        for x in u[6:30]:                                          # P-frames: skipped
            w.on_image(12, x, 0.0)
        for x in u[30:36]:                                         # next IDR + P
            w.on_image(12, x, 0.0)
        end = time.monotonic() + 5
        while time.monotonic() < end and not w.q.empty():
            time.sleep(0.01)
        time.sleep(0.2)
        self.assertEqual(seen, [True] + [False] * 4 + [True] + [False] * 5)   # nothing between the gap and the IDR
        s = w.snapshot()
        self.assertEqual(s["picture"][:2], (160, 120))
        self.assertEqual(s["picture_format"], "rgb888")
        self.assertIsNone(w.error)


if __name__ == "__main__":
    unittest.main()
