"""Live failure 2026-10-26 20:47 NDT (v1.12.47): check-now showed a
generic 'failed — try again' with the pet visible in a dark IR night
frame, audio said 'Listening' with RMS 0.00 and a flat bar while
the owner was at the cage, and diagnostics said classes
unavailable + a v3 file 'does NOT match pinned download'.

Fixes pinned here, both builds:
- Panel check-now shows the reason (never message alone), and
  scan_failed carries the exception type name only (full detail
  stays server-side in the log, never a URL in the panel).
- Worker check-now returns no_fresh_frame BEFORE the dragon
  branch, so a frozen/no-fresh cycle cannot report a stale
  dragon from _last_inference as a fresh find.
- Audio: 60 silent 0.5 s windows (30 s) of zero RMS while
  chunks keep arriving -> status 'silent', with a plain panel
  message that distinguishes silent samples from no track
  (no_audio) and from ffmpeg error (error). It never claims
  the mic is muted — code cannot tell why a track is silent.
  A non-silent window brings 'silent' back to 'listening';
  silent chunks never do.
- Labelmap: the download-written bearded_dragon.txt beside
  the model is tried when labelmap_path is empty, in the
  panel and (in code) the detector, so a v3 file no longer
  reports 'classes unavailable' when the map is on disk.
- Pinned SHA: a file matching the v3 pin counts as matching
  the pinned download (v1 pin alone always failed a correct
  v3 file). A genuinely unknown SHA still reports 'no'.
"""
import hashlib
import io
import os
import struct
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from audio_listener import LoudnessMeter  # noqa: E402
from rtsp_audio_source import RtspAudioSource  # noqa: E402
from webui import PanelState, _PAGE_HTML, _model_class_names  # noqa: E402


def _silent_bytes(n_windows):
    # One 0.5 s window at 16 kHz float32 = 8000 samples.
    return b"\x00" * (8000 * 4 * n_windows)


class SilentMeterCase(unittest.TestCase):
    def test_sixty_silent_windows_counted_and_nonzero_resets(self):
        meter = LoudnessMeter(0.08)
        meter._feed_bytes(_silent_bytes(60))
        self.assertEqual(meter.silent_windows, 60)
        self.assertEqual(meter.last_rms, 0.0)
        meter._feed_bytes(struct.pack("<8000f", *([0.5] * 8000)))
        self.assertEqual(meter.silent_windows, 0)
        self.assertGreater(meter.last_rms, 0.0)


class _SwitchableSilentProc:
    """Never-ending PCM stdout; mode flips silence <-> loud."""

    def __init__(self):
        self.mode = "silent"
        self.stderr = io.BytesIO(b"")
        self.killed = False

    def read(self, n):
        time.sleep(0.001)
        if self.mode == "loud":
            return struct.pack("<%df" % (n // 4), *([0.5] * (n // 4)))
        return b"\x00" * n

    @property
    def stdout(self):
        return self

    def poll(self):
        return None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0

    def readline(self):
        time.sleep(0.05)
        return b""


class SilentStatusCase(unittest.TestCase):
    def _wait(self, src, want, timeout=20.0):
        end = time.time() + timeout
        while time.time() < end:
            if src.audio_status == want:
                return True
            time.sleep(0.2)
        return False

    def test_silent_track_goes_silent_then_loud_returns_listening(self):
        proc = _SwitchableSilentProc()
        src = RtspAudioSource("rtsp://192.0.2.3:554/stream",
                              _spawn=lambda cmd: proc)
        try:
            self.assertTrue(src.start())
            # First chunk proves a track exists: listening, even
            # though every sample is silence — this is the exact
            # 20:47 panel state (Listening, RMS 0.00, flat bar).
            self.assertTrue(self._wait(src, "listening"))
            deadline = time.monotonic() + 2
            while src.last_rms is None and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual(src.last_rms, 0.0)
            # 30 s of silence while chunks keep arriving.
            self.assertTrue(self._wait(src, "silent", timeout=20.0),
                            "silent track never left 'listening'")
            # Sound arrives: back to listening, never stuck silent.
            proc.mode = "loud"
            self.assertTrue(self._wait(src, "listening", timeout=10.0))
            self.assertGreater(src.last_rms, 0.0)
        finally:
            src.stop()


class CheckNowReasonCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        snaps = os.path.join(self._tmp.name, "snapshots")
        uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(snaps)
        os.makedirs(uncertain)
        self.state = PanelState("camera.terrarium", "model", snaps, uncertain)

    def test_panel_scan_failed_carries_exception_type_not_url(self):
        def boom():
            raise RuntimeError("rtsp://user:pass@192.0.2.3/secret boom")
        self.state.attach_check_now_runner(boom)
        r = self.state.check_now()
        self.assertEqual(r["reason"], "scan_failed")
        self.assertIn("RuntimeError", r["message"])
        self.assertNotIn("192.0.2.3", r["message"])
        self.assertNotIn("secret", r["message"])

    def test_shipped_js_shows_reason_beside_message(self):
        self.assertIn("out.reason", _PAGE_HTML)
        self.assertIn("(reason: ", _PAGE_HTML)

    def test_shipped_page_has_silent_audio_message(self):
        self.assertIn('st === "silent"', _PAGE_HTML)
        self.assertIn("Audio is silent", _PAGE_HTML)
        self.assertNotIn("mic is muted", _PAGE_HTML)


class LabelmapFallbackCase(unittest.TestCase):
    def test_bearded_dragon_txt_used_when_labelmap_path_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = os.path.join(tmp, "bearded_dragon_v3.onnx")
            open(model, "wb").write(b"fake")
            with open(os.path.join(tmp, "bearded_dragon.txt"), "w") as fh:
                fh.write("# version: 1\n0 bearded_dragon\n1 heating_lamp\n")
            names = _model_class_names(model, "")
            # Panel shows only the tracked class (lamp filtered).
            self.assertEqual(names, ["bearded_dragon"])

    def test_no_labelmap_file_still_unavailable(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = os.path.join(tmp, "bearded_dragon_v3.onnx")
            open(model, "wb").write(b"fake")
            self.assertIsNone(_model_class_names(model, ""))


class PinnedShaV3Case(unittest.TestCase):
    def test_v3_pin_accepted_unknown_still_no(self):
        import model_download
        with tempfile.TemporaryDirectory() as tmp:
            snaps = os.path.join(tmp, "snapshots")
            uncertain = os.path.join(tmp, "uncertain")
            os.makedirs(snaps)
            os.makedirs(uncertain)
            model = os.path.join(tmp, "model.onnx")
            data = b"fake-model-bytes-for-v3-pin-test"
            open(model, "wb").write(data)
            digest = hashlib.sha256(data).hexdigest()
            state = PanelState("camera.terrarium", "model", snaps, uncertain,
                               settings={"model_path": model})
            # Unknown SHA -> no (existing behaviour, kept).
            report = state.full_report()
            self.assertIn("Model matches the pinned download: no", report)
            # Same file, but now its SHA is the v3 pin -> yes.
            old = model_download.EXPECTED_V3_SHA256
            model_download.EXPECTED_V3_SHA256 = digest
            try:
                report = state.full_report()
            finally:
                model_download.EXPECTED_V3_SHA256 = old
            self.assertIn("Model matches the pinned download: yes", report)
            self.assertIn(digest, report)


if __name__ == "__main__":
    unittest.main()
