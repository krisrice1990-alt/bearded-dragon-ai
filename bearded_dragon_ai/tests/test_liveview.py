"""Live view (app/liveview.py): view-only RTSP frame grabber.

Everything runs on fakes — no OpenCV, no camera, no network. The
pins: latest-frame-only bookkeeping with a growing sequence,
reconnect-with-backoff recovery, a missing decoder (ImportError)
disabling the feature quietly instead of crashing the app, and the
stream URL (a credential) never reaching the log.
"""
import logging
import os
import sys
import time
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import liveview  # noqa: E402
from liveview import LiveView  # noqa: E402

SECRET_URL = "rtsp://user:secretpass@192.0.2.10:554/stream1"


def fake_encoder(frame):
    return b"JPEG" + str(frame).encode("ascii")


class FakeCapture:
    """cv2.VideoCapture stand-in: yields its frames, then EOF."""

    def __init__(self, frames):
        self._frames = list(frames)
        self.released = False

    def read(self):
        if self._frames:
            return True, self._frames.pop(0)
        return False, None

    def release(self):
        self.released = True


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class TestLiveView(unittest.TestCase):
    def make_live(self, factory, **kw):
        kw.setdefault("encoder", fake_encoder)
        kw.setdefault("backoff_steps", (0.05, 0.1))
        live = LiveView(SECRET_URL, capture_factory=factory, **kw)
        self.addCleanup(live.stop)
        return live

    def test_latest_returns_encoded_frames_seq_increments(self):
        counter = {"n": 0}

        def factory(url):
            counter["n"] += 1
            return FakeCapture([counter["n"]])

        live = self.make_live(factory)
        live.start()
        self.assertTrue(
            wait_for(lambda: live.latest()[1] >= 3),
            "grabber never produced three frames")
        data, seq = live.latest()
        # latest() returns a consistent (bytes, seq) pair: frame n
        # was encoded as the seq-n frame.
        self.assertEqual(data, b"JPEG" + str(seq).encode("ascii"))
        self.assertTrue(live.ok())

    def test_start_stop_lifecycle(self):
        live = self.make_live(lambda url: FakeCapture([1]))
        live.start()
        live.start()  # second start is a no-op, not an error
        self.assertTrue(wait_for(lambda: live.latest()[1] >= 1))
        thread = live._thread
        self.assertIsNotNone(thread)
        live.stop()
        self.assertIsNone(live._thread)
        self.assertFalse(thread.is_alive())
        live.stop()  # stop is idempotent

    def test_factory_failures_recover(self):
        attempts = {"n": 0}

        def factory(url):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise RuntimeError("stream not up yet")
            return FakeCapture([7])

        live = self.make_live(factory)
        live.start()
        self.assertTrue(
            wait_for(lambda: live.latest()[0] == b"JPEG7"),
            "grabber did not recover after factory failures")
        self.assertTrue(live.ok())

    def test_read_failures_reconnect(self):
        captures = []

        def factory(url):
            cap = FakeCapture([len(captures) + 1])
            captures.append(cap)
            return cap

        live = self.make_live(factory)
        live.start()
        # Each capture yields exactly one frame then EOFs, so the
        # sequence only grows if the grabber releases and reopens.
        self.assertTrue(wait_for(lambda: live.latest()[1] >= 3))
        self.assertTrue(all(c.released for c in captures[:-1]))

    def test_import_error_disables_live_quietly(self):
        def factory(url):
            raise ImportError("No module named 'cv2'")

        live = self.make_live(factory)
        live.start()  # must not raise
        self.assertTrue(
            wait_for(lambda: not live._thread.is_alive()),
            "grabber thread should exit when the decoder is missing")
        self.assertEqual(live.latest(), (None, 0))
        self.assertFalse(live.ok())
        live.stop()  # still safe

    def test_ok_goes_stale_without_frames(self):
        old_fresh = liveview._FRESH_SECONDS
        liveview._FRESH_SECONDS = 0.25
        self.addCleanup(setattr, liveview, "_FRESH_SECONDS", old_fresh)
        calls = {"n": 0}

        def factory(url):
            calls["n"] += 1
            return FakeCapture([1] if calls["n"] == 1 else [])

        live = self.make_live(factory)
        live.start()
        self.assertTrue(wait_for(lambda: live.ok()))
        # No further frames arrive: freshness lapses.
        self.assertTrue(wait_for(lambda: not live.ok()))

    def test_url_never_logged(self):
        def factory(url):
            raise RuntimeError("cannot connect")

        live = self.make_live(factory)
        with self.assertLogs("animal_detector.liveview", level="DEBUG") as cm:
            live.start()
            time.sleep(0.3)
            live.stop()
        joined = "\n".join(cm.output)
        self.assertNotIn("secretpass", joined)
        self.assertNotIn(SECRET_URL, joined)
        self.assertIn("live view", joined)

    def test_stop_without_start(self):
        live = LiveView(SECRET_URL, capture_factory=lambda url: FakeCapture([]),
                        encoder=fake_encoder)
        live.stop()  # no thread: a safe no-op
        self.assertEqual(live.latest(), (None, 0))
        self.assertFalse(live.ok())


if __name__ == "__main__":
    unittest.main()
