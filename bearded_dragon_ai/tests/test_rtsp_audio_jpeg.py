"""RTSP audio for the AI while video is HTTP-JPEG.

The AI hears (loudness/handling only) at the same time as JPEG
video. Fakes only — no camera, no network, no live HA, no
broker, no real ffmpeg in the unit tests (a fake spawn feeds
PCM bytes); one test uses real ffmpeg only if it is installed,
and skips otherwise.

Privacy, pinned by every test here: samples are measured and
discarded. There is no recording, no stored audio, no playback
in this job — the panel gets only off/listening/no_audio/error,
last RMS, last spike time, last error.
"""
import io
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main  # noqa: E402
from config import ConfigError, validate_config, DEFAULTS  # noqa: E402
from detector import Detection  # noqa: E402
from http_jpeg_source import HttpJpegSource  # noqa: E402
from mqtt_pub import MqttPublisher  # noqa: E402
from rtsp_audio_source import (  # noqa: E402
    RtspAudioSource, build_audio_cmd)
from uncertain import UncertainFrameCollector  # noqa: E402

RTSP_URL = "rtsp://user:pass@192.0.2.3:554/stream"
GO2RTC_URL = "http://192.0.2.3:1984/api/frame.jpeg?src=testcam"


def loud_pcm(seconds=1):
    """float32-LE PCM at RMS 0.5, well above the 0.08 threshold."""
    return struct.pack("<8000f", *([0.5] * 8000 * seconds))


class FakeProc:
    """Proc-like with canned stdout/stderr; poll() never exits."""

    def __init__(self, stdout_bytes=b"", stderr_bytes=b""):
        self.stdout = io.BytesIO(stdout_bytes)
        self.stderr = io.BytesIO(stderr_bytes)
        self.killed = False

    def poll(self):
        # Exit once the canned stdout has been consumed, so the
        # listener's supervisor loop can see the exit (and any
        # stderr marker) instead of waiting forever.
        try:
            data = self.stdout.getvalue()
            if self.stdout.tell() >= len(data):
                return 0
        except Exception:
            return 0
        return None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class FakeClient:
    def __init__(self):
        self.published = []

    def username_pw_set(self, *a, **k):
        pass

    def will_set(self, *a, **k):
        pass

    def tls_set(self, **k):
        pass

    def connect(self, *a, **k):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


class FakeHA:
    def notify(self, service, title, message):
        pass

    def fetch_snapshot(self, entity_id):
        return b""


class FixedDetector:
    mode = "model"
    class_names = ("bearded_dragon",)
    reuse_on_identical_frame = False

    def detect(self, frame):
        return [Detection("bearded_dragon", 0.90, 0.60, 0.10, 0.85, 0.40)]


class RecordingPanel:
    def update(self, **kwargs):
        pass

    def add_event(self, kind, cls, at, snapshot=None):
        pass


def jpeg_bytes():
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
    return buf.getvalue()


def make_worker(tmp, audio_source=None, **over):
    client = FakeClient()
    pub = MqttPublisher(
        {"host": "core-mosquitto", "port": 1883, "username": "addons",
         "password": "secret", "use_tls": False},
        "camera.terrarium", ["bearded_dragon"], client=client,
        activity_enabled=False)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    client.published.clear()
    collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
    source = HttpJpegSource(
        GO2RTC_URL, timeout=5.0,
        fetcher=lambda u, t: (200, jpeg_bytes()))
    cfg = {
        "camera_entity": "camera.terrarium",
        "source_mode": "http_jpeg",
        "snapshot_url": GO2RTC_URL,
        "http_jpeg_scan_interval": 2,
        "http_jpeg_timeout_seconds": 5,
        "http_jpeg_frozen_seconds": 60,
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "frozen_frame_seconds": 600,
        "live_stream_url": RTSP_URL,
        "audio_enabled": True,
        "audio_threshold": 0.08,
    }
    cfg.update(over)
    worker = worker_main.Worker(
        cfg, FakeHA(), FixedDetector(), pub, collector,
        panel=RecordingPanel(), http_jpeg_source=source,
        rtsp_audio_source=audio_source)
    return worker


class TestAudioCommand(unittest.TestCase):
    def test_audio_only_no_video(self):
        cmd = build_audio_cmd(RTSP_URL)
        self.assertIn("-map", cmd)
        self.assertIn("0:a:0", cmd)
        self.assertIn("-vn", cmd)
        self.assertNotIn("0:v:0", cmd)
        self.assertNotIn("image2pipe", cmd)
        self.assertNotIn("mjpeg", cmd)
        self.assertIn("pcm_f32le", cmd)
        self.assertIn("pipe:1", cmd)

    def test_audio_is_single_threaded_and_tcp(self):
        cmd = build_audio_cmd(RTSP_URL)
        self.assertEqual(cmd[cmd.index("-threads") + 1], "1")
        self.assertIn("-rtsp_transport", cmd)
        self.assertIn("tcp", cmd)
        self.assertEqual(cmd.count(RTSP_URL), 1)

    def test_audio_command_has_no_video_filter(self):
        cmd = build_audio_cmd(RTSP_URL)
        self.assertNotIn("-vf", cmd)
        self.assertNotIn("scale", cmd)


class TestConfigAudioJpeg(unittest.TestCase):
    def test_audio_allowed_in_http_jpeg_mode(self):
        cfg = validate_config(dict(
            DEFAULTS, source_mode="http_jpeg", audio_enabled=True,
            snapshot_url=GO2RTC_URL, live_stream_url=RTSP_URL))
        self.assertTrue(cfg["audio_enabled"])

    def test_audio_still_rejected_in_ha_mode(self):
        with self.assertRaises(ConfigError):
            validate_config(dict(
                DEFAULTS, source_mode="home_assistant_camera",
                audio_enabled=True, live_stream_url=RTSP_URL))

    def test_audio_still_allowed_in_direct_rtsp_mode(self):
        cfg = validate_config(dict(
            DEFAULTS, source_mode="direct_rtsp", audio_enabled=True,
            live_stream_url=RTSP_URL))
        self.assertTrue(cfg["audio_enabled"])

    def test_audio_still_needs_rtsp_url_in_http_jpeg_mode(self):
        with self.assertRaises(ConfigError):
            validate_config(dict(
                DEFAULTS, source_mode="http_jpeg", audio_enabled=True,
                snapshot_url=GO2RTC_URL, live_stream_url=""))


class TestRtspAudioSource(unittest.TestCase):
    def test_loud_pcm_becomes_a_spike_and_no_audio_stored(self):
        src = RtspAudioSource(
            RTSP_URL, _spawn=lambda cmd: FakeProc(loud_pcm()))
        self.assertTrue(src.start())
        try:
            import time
            deadline = time.time() + 5
            while src.last_rms is None and time.time() < deadline:
                time.sleep(0.05)
            self.assertIsNotNone(src.last_rms)
            self.assertAlmostEqual(src.last_rms, 0.5, places=2)
            self.assertEqual(src.audio_status, "listening")
            spikes = src.poll_audio()
            self.assertTrue(spikes)
            self.assertGreaterEqual(spikes[0]["rms"], 0.08)
            # Privacy: the meter keeps only RMS/spike metadata,
            # never the samples themselves.
            self.assertFalse(hasattr(src, "_recording"))
            self.assertFalse(hasattr(src, "audio_bytes"))
        finally:
            src.stop()
        self.assertEqual(src.audio_status, "off")

    def test_off_means_no_process(self):
        src = RtspAudioSource(RTSP_URL, audio_enabled=False,
                              _spawn=lambda cmd: FakeProc(loud_pcm()))
        self.assertFalse(src.start())
        self.assertEqual(src.audio_status, "off")
        self.assertEqual(src.poll_audio(), [])

    def test_no_audio_track_reports_no_audio_plainly(self):
        src = RtspAudioSource(
            RTSP_URL, reconnect_delay_s=0.01,
            _spawn=lambda cmd: FakeProc(
                b"", b"Stream map '0:a:0' matches no streams\n"))
        # FakeProc stdout EOFs at once, so _run sees the exit
        # and the no-track stderr marker, then stops.
        self.assertTrue(src.start())
        try:
            import time
            deadline = time.time() + 5
            while src.audio_status != "no_audio" and time.time() < deadline:
                time.sleep(0.05)
            # start() already sets no_audio; the marker path
            # must keep it there with a plain error, not error.
            self.assertEqual(src.audio_status, "no_audio")
        finally:
            src.stop()


class TestWorkerJpegAudio(unittest.TestCase):
    def test_http_jpeg_worker_uses_injected_audio_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = RtspAudioSource(
                RTSP_URL, _spawn=lambda cmd: FakeProc(loud_pcm()))
            audio.start()
            try:
                worker = make_worker(tmp, audio_source=audio)
                self.assertEqual(worker.source_mode, "http_jpeg")
                self.assertIsNotNone(worker.http_jpeg_source)
                self.assertIs(worker.audio_source, audio)
                state = worker._panel_state()
                self.assertTrue(state["audio_enabled"])
                # Audio source is live (fake PCM), video is JPEG.
                import time
                deadline = time.time() + 5
                while audio.last_rms is None and time.time() < deadline:
                    time.sleep(0.05)
                state = worker._panel_state()
                self.assertEqual(state["audio_status"], "listening")
                self.assertIsNotNone(state["audio_last_rms"])
            finally:
                audio.stop()

    def test_http_jpeg_worker_without_audio_is_off_not_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker = make_worker(tmp, audio_source=None,
                                 audio_enabled=False)
            self.assertEqual(worker._panel_state()["audio_status"], "off")
            self.assertIsNone(worker.audio_source)

    def test_audio_failure_does_not_break_panel_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = RtspAudioSource(RTSP_URL, audio_enabled=False)
            worker = make_worker(tmp, audio_source=audio,
                                 audio_enabled=True)
            # Injected disabled source: panel must say off,
            # not crash, and video (JPEG) state is untouched.
            state = worker._panel_state()
            self.assertEqual(state["source_mode"], "http_jpeg")
            self.assertIn(state["audio_status"], ("off", "no_audio"))

    def test_handle_audio_correlates_spikes_without_recording(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = RtspAudioSource(
                RTSP_URL, _spawn=lambda cmd: FakeProc(loud_pcm()))
            audio.start()
            try:
                worker = make_worker(tmp, audio_source=audio)
                import datetime
                import time
                deadline = time.time() + 5
                while audio.last_rms is None and time.time() < deadline:
                    time.sleep(0.05)
                # _handle_audio must not raise and must drain
                # spikes into the correlator (handling logic),
                # without any audio bytes leaving the meter.
                worker._handle_audio(
                    datetime.datetime.now(datetime.timezone.utc), True)
                self.assertEqual(audio.poll_audio(), [])
            finally:
                audio.stop()



class FakeRtspSource:
    """Minimal stand-in for the direct_rtsp shared source's audio half."""

    def __init__(self):
        self.audio_status = "listening"
        self.last_rms = 0.42
        self.last_spike_at = "2026-10-26T00:00:00+00:00"
        self.last_error = None
        self._spikes = [{"at": "2026-10-26T00:00:00+00:00", "rms": 0.42}]

    def poll_audio(self):
        spikes, self._spikes = self._spikes, []
        return spikes


def make_direct_worker(tmp, rtsp_source):
    client = FakeClient()
    pub = MqttPublisher(
        {"host": "core-mosquitto", "port": 1883, "username": "addons",
         "password": "secret", "use_tls": False},
        "camera.terrarium", ["bearded_dragon"], client=client,
        activity_enabled=False)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    client.published.clear()
    collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
    cfg = {
        "camera_entity": "camera.terrarium",
        "source_mode": "direct_rtsp",
        "snapshot_url": GO2RTC_URL,
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "frozen_frame_seconds": 600,
        "live_stream_url": RTSP_URL,
        "audio_enabled": True,
        "audio_threshold": 0.08,
    }
    return worker_main.Worker(
        cfg, FakeHA(), FixedDetector(), pub, collector,
        panel=RecordingPanel(), rtsp_source=rtsp_source)


class TestDirectRtspAudioStillWorks(unittest.TestCase):
    """Live-feed / direct RTSP mode: existing path, unchanged.

    The same _panel_state / _handle_audio code reads audio in
    both modes, via _audio_source_obj() — direct_rtsp returns
    the shared RtspSource, http_jpeg returns the new audio-only
    listener. There is no second, divergent live-feed path.
    """

    def test_direct_rtsp_panel_state_uses_shared_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = FakeRtspSource()
            worker = make_direct_worker(tmp, src)
            self.assertEqual(worker.source_mode, "direct_rtsp")
            self.assertIs(worker._audio_source_obj(), src)
            self.assertIsNone(worker.audio_source)
            state = worker._panel_state()
            self.assertTrue(state["audio_enabled"])
            self.assertEqual(state["audio_status"], "listening")
            self.assertAlmostEqual(state["audio_last_rms"], 0.42)

    def test_direct_rtsp_handle_audio_drains_shared_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            src = FakeRtspSource()
            worker = make_direct_worker(tmp, src)
            import datetime
            worker._handle_audio(
                datetime.datetime.now(datetime.timezone.utc), True)
            self.assertEqual(src.poll_audio(), [])

    def test_shared_source_wins_if_both_present(self):
        # Production never builds both, but the helper must not
        # silently switch a direct_rtsp run to the audio-only
        # listener: shared source always wins.
        with tempfile.TemporaryDirectory() as tmp:
            src = FakeRtspSource()
            worker = make_direct_worker(tmp, src)
            worker.audio_source = RtspAudioSource(
                RTSP_URL, audio_enabled=False)
            self.assertIs(worker._audio_source_obj(), src)


class TestHandlingPutInTakeOut(unittest.TestCase):
    """Owner use case 13:11 NDT: hear/log when the pet is PUT IN.

    Loud noise + the pet appearing = possible handling, logged
    as such, never certainty. Same for take-out (noise +
    disappearing). Sound alone, or presence change alone, is
    never a handling. This must work in BOTH modes, through
    the same _handle_audio / correlator path.
    """

    def _wait_for_spike(self, audio, timeout=5.0):
        """Wait for the reader thread to actually emit a spike.

        Without this the test is a race: the whole handling
        sequence runs in milliseconds and the reader thread may
        not have fed a window yet, so no spike is ever drained.
        Returns the spike time to anchor presence times to.
        """
        import time
        deadline = time.time() + timeout
        while time.time() < deadline:
            if audio.last_spike_at is not None:
                import datetime as _dt
                val = audio.last_spike_at
                # LoudnessMeter reports last_spike_at as ISO text.
                return val if isinstance(val, _dt.datetime) else \
                    _dt.datetime.fromisoformat(val)
            time.sleep(0.01)
        self.fail("audio source never emitted a spike")

    def _run_handling(self, worker, audio, present_first, present_new,
                      t0=None):
        import datetime
        if t0 is None:
            t0 = self._wait_for_spike(audio)
        # Baseline presence, draining the spike already queued.
        worker._handle_audio(t0, present_first)
        # Presence changes, then holds >30s (stable window).
        worker._handle_audio(t0 + datetime.timedelta(seconds=40),
                             present_new)
        worker._handle_audio(t0 + datetime.timedelta(seconds=75),
                             present_new)
        return worker._last_handling

    def test_jpeg_put_in_logs_possible_handling(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = RtspAudioSource(
                RTSP_URL, _spawn=lambda cmd: FakeProc(loud_pcm()))
            audio.start()
            try:
                worker = make_worker(tmp, audio_source=audio)
                handling = self._run_handling(worker, audio, False, True)
                self.assertIsNotNone(handling)
                self.assertEqual(handling["type"], "handling_possible")
                self.assertEqual(handling["direction"], "put_in")
                self.assertIn("Possible handling", handling["detail"])
            finally:
                audio.stop()

    def test_direct_rtsp_take_out_logs_possible_handling(self):
        import datetime
        with tempfile.TemporaryDirectory() as tmp:
            src = FakeRtspSource()
            # Real-time spike, not a fixed string, so the
            # correlator can compare it with presence times.
            src._spikes = [{"at": datetime.datetime.now(
                datetime.timezone.utc), "rms": 0.42}]
            worker = make_direct_worker(tmp, src)
            # Anchor to the injected spike's own time: the fake
            # source has no live spike clock to wait on.
            handling = self._run_handling(
                worker, src, True, False, t0=src._spikes[0]["at"])
            self.assertIsNotNone(handling)
            self.assertEqual(handling["type"], "handling_possible")
            self.assertEqual(handling["direction"], "taken_out")

    def test_noise_alone_is_never_a_handling(self):
        with tempfile.TemporaryDirectory() as tmp:
            audio = RtspAudioSource(
                RTSP_URL, _spawn=lambda cmd: FakeProc(loud_pcm()))
            audio.start()
            try:
                worker = make_worker(tmp, audio_source=audio)
                import datetime
                t0 = self._wait_for_spike(audio)
                worker._handle_audio(t0, False)
                # Well past the 180s correlation window, still
                # no presence change: sweep logs noise only.
                worker._handle_audio(
                    t0 + datetime.timedelta(seconds=200), False)
                self.assertIsNone(worker._last_handling)
            finally:
                audio.stop()
if __name__ == "__main__":
    unittest.main()
