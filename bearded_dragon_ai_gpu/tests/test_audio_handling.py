"""Noise / handling detection (v1.11.0) — tests written first.

The feature: the Tapo C200's built-in microphone is heard
through the camera's RTSP stream. One shared ffmpeg session
(app/rtsp_source.py) delivers detection frames, the panel live
view, AND the audio — the audio rides the same RTSP stream as
the picture, so the camera pays exactly one of its two stream
slots. The add-on measures loudness (RMS) per short window and
discards the samples — no audio is ever recorded or stored.

A loudness spike PLUS a pet presence change around the same
time is a *possible* handling event ("put in" / "taken out");
a spike with no presence change is logged as "heard a noise",
never as a handling. Sound alone cannot prove a handling
happened — any loud room noise trips a bare loudness threshold
— so the label is always "possible", never a certainty.

Audio path (verified by research, 2026-10-25):
- Home Assistant's camera_proxy / camera_proxy_stream are MJPEG
  video only — there is no HA API that hands an add-on audio
  samples, and the Tapo integration exposes no audio-sample API.
- RTSP-only: the owner pastes the camera's RTSP URL into
  live_stream_url (password field, never logged or shown). The
  URL carries the Tapo camera-account login (a separate
  credential created in the Tapo app, Advanced Settings >
  Camera Account — NOT the TP-Link login). The add-on holds no
  camera credentials of its own.
- ffmpeg is in the Docker image (apt). OpenCV is gone: ffmpeg
  decodes the frames now, so armv7 gets a live view too.
- Honest caveat: a real handling has not been heard by this
  code yet, and whether the C200 counts one RTSP session as
  one stream slot is the design's assumption — the live test
  still to do.
"""
import io
import json
import math
import os
import struct
import sys
import tempfile
import time as real_time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from activity import ActivityTracker  # noqa: E402
from audio_listener import (  # noqa: E402
    SAMPLE_RATE,
    LoudnessMeter,
    rms_level,
    valid_rtsp_url,
)
from config import (  # noqa: E402
    DEFAULTS,
    KNOWN_NOTIFY_EVENTS,
    ConfigError,
    load_config,
    validate_config,
)
from diagnostics import run_checks  # noqa: E402
from handling import HandlingCorrelator  # noqa: E402
from rtsp_source import build_rtsp_cmd  # noqa: E402
from selfconfig import OPTION_KINDS, PASSWORD_KEYS, settings_fields  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

ADDON = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
TZ = timezone(timedelta(hours=-3))
T0 = datetime(2026, 10, 25, 12, 0, 0, tzinfo=TZ)
RTSP_URL = "rtsp://testcam:secretpass@192.0.2.42:554/stream2"


def pcm_bytes(level: float, seconds: float = 0.5) -> bytes:
    """float32-LE PCM at `level` amplitude (constant tone-ish)."""
    n = int(SAMPLE_RATE * seconds)
    return struct.pack(f"<{n}f", *([level] * n))


def sine_pcm(rms: float, seconds: float = 0.5) -> bytes:
    """Sine PCM with the given RMS (amplitude = rms * sqrt(2))."""
    n = int(SAMPLE_RATE * seconds)
    amp = rms * math.sqrt(2.0)
    vals = [amp * math.sin(2.0 * math.pi * 440.0 * i / SAMPLE_RATE)
            for i in range(n)]
    return struct.pack(f"<{n}f", *vals)


class TestRmsLevel(unittest.TestCase):
    def test_silence_is_zero(self):
        self.assertEqual(rms_level([0.0] * 1000), 0.0)
        self.assertEqual(rms_level(pcm_bytes(0.0)), 0.0)

    def test_constant_level(self):
        self.assertAlmostEqual(rms_level([0.5] * 1000), 0.5, places=6)
        self.assertAlmostEqual(rms_level(pcm_bytes(0.25)), 0.25, places=5)

    def test_sine_rms(self):
        self.assertAlmostEqual(rms_level(sine_pcm(0.2)), 0.2, places=3)

    def test_empty_is_zero(self):
        self.assertEqual(rms_level([]), 0.0)
        self.assertEqual(rms_level(b""), 0.0)


class TestRtspCommand(unittest.TestCase):
    def test_dual_output_video_plus_audio(self):
        cmd = build_rtsp_cmd(RTSP_URL, audio_fd=3)
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("-rtsp_transport", cmd)
        self.assertIn("tcp", cmd)
        self.assertIn(RTSP_URL, cmd)
        # Video: MJPEG frames on stdout.
        self.assertIn("image2pipe", cmd)
        self.assertIn("mjpeg", cmd)
        self.assertIn("pipe:1", cmd)
        # Audio: PCM on the second pipe, video discarded there.
        self.assertIn("pipe:3", cmd)
        self.assertIn("pcm_f32le", cmd)
        self.assertIn(str(SAMPLE_RATE), cmd)

    def test_video_only_when_no_audio_fd(self):
        cmd = build_rtsp_cmd(RTSP_URL, audio_fd=None)
        self.assertIn("pipe:1", cmd)
        self.assertNotIn("pcm_f32le", cmd)

    def test_file_input_takes_no_rtsp_transport(self):
        cmd = build_rtsp_cmd("/tmp/test.mp4", audio_fd=3)
        self.assertNotIn("-rtsp_transport", cmd)
        self.assertIn("/tmp/test.mp4", cmd)


class TestValidRtspUrl(unittest.TestCase):
    def test_empty_is_ok_unset(self):
        self.assertTrue(valid_rtsp_url(""))
        self.assertTrue(valid_rtsp_url(None))

    def test_rtsp_urls_ok(self):
        self.assertTrue(valid_rtsp_url(RTSP_URL))
        self.assertTrue(valid_rtsp_url("rtsp://192.0.2.42/stream1"))

    def test_other_schemes_rejected(self):
        self.assertFalse(valid_rtsp_url("http://192.0.2.42/stream"))
        self.assertFalse(valid_rtsp_url("https://example.com/audio"))
        self.assertFalse(valid_rtsp_url("/tmp/test.mp4"))
        self.assertFalse(valid_rtsp_url("rtsp://"))
        self.assertFalse(
            valid_rtsp_url("rtsp://user:pass@host with space/stream"))


class TestLoudnessMeter(unittest.TestCase):
    """Window/RMS/spike logic with fake audio — no ffmpeg needed."""

    def test_quiet_window_is_not_a_spike(self):
        meter = LoudnessMeter(threshold=0.08)
        spikes = meter._feed_bytes(pcm_bytes(0.01, seconds=1.0))
        self.assertEqual(spikes, [])
        self.assertAlmostEqual(meter.last_rms, 0.01, places=5)

    def test_loud_window_is_a_spike(self):
        meter = LoudnessMeter(threshold=0.08)
        spikes = meter._feed_bytes(pcm_bytes(0.30, seconds=1.0))
        self.assertEqual(len(spikes), 2)  # two 0.5s windows
        for spike in spikes:
            self.assertAlmostEqual(spike["rms"], 0.30, places=5)
        self.assertAlmostEqual(meter.last_rms, 0.30, places=5)
        self.assertIsNotNone(meter.last_spike_at)

    def test_threshold_boundary(self):
        meter = LoudnessMeter(threshold=0.08)
        self.assertEqual(meter._feed_bytes(pcm_bytes(0.07)), [])
        self.assertEqual(len(meter._feed_bytes(pcm_bytes(0.09))), 1)

    def test_partial_window_held_not_lost(self):
        meter = LoudnessMeter(threshold=0.08)
        self.assertEqual(meter._feed_bytes(pcm_bytes(0.30, seconds=0.25)), [])
        spikes = meter._feed_bytes(pcm_bytes(0.30, seconds=0.25))
        self.assertEqual(len(spikes), 1)  # completes the 0.5s window

    def test_samples_are_discarded(self):
        """After a window is measured, no audio bytes are retained."""
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.30, seconds=1.0))
        self.assertEqual(len(meter._pending_audio), 0)
        self.assertFalse(hasattr(meter, "_recorded"))
        self.assertFalse(hasattr(meter, "_samples"))

    def test_poll_drains(self):
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.30, seconds=1.0))
        self.assertEqual(len(meter.poll()), 2)
        self.assertEqual(meter.poll(), [])


class TestHandlingCorrelator(unittest.TestCase):
    def make(self, **kw):
        params = {"correlation_seconds": 180, "stable_seconds": 30,
                  "late_spike_seconds": 60, "cooldown_seconds": 600}
        params.update(kw)
        return HandlingCorrelator(**params)

    def test_spike_alone_becomes_noise_not_handling(self):
        corr = self.make()
        corr.note_presence(T0, True)
        self.assertEqual(corr.note_spike(T0, 0.25), [])
        events = corr.sweep(T0 + timedelta(seconds=200))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "noise_heard")
        self.assertIsNone(events[0]["direction"])
        self.assertIn("no presence change", events[0]["detail"])

    def test_spike_then_taken_out_is_possible_handling(self):
        corr = self.make()
        corr.note_presence(T0, True)
        corr.note_spike(T0 + timedelta(seconds=10), 0.30)
        # Presence flips, then holds: confirmed after stable_seconds.
        self.assertEqual(
            corr.note_presence(T0 + timedelta(seconds=12), False), [])
        events = corr.note_presence(T0 + timedelta(seconds=45), False)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "handling_possible")
        self.assertEqual(events[0]["direction"], "taken_out")
        self.assertAlmostEqual(events[0]["rms"], 0.30, places=5)
        self.assertIn("possible", events[0]["detail"].lower())
        self.assertIn("cannot prove", events[0]["detail"].lower())

    def test_spike_then_put_back_in_is_possible_handling(self):
        corr = self.make()
        corr.note_presence(T0, False)
        corr.note_spike(T0 + timedelta(seconds=5), 0.22)
        corr.note_presence(T0 + timedelta(seconds=7), True)
        events = corr.note_presence(T0 + timedelta(seconds=40), True)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["direction"], "put_in")

    def test_presence_change_alone_is_not_handling(self):
        corr = self.make()
        corr.note_presence(T0, True)
        corr.note_presence(T0 + timedelta(seconds=5), False)
        events = corr.note_presence(T0 + timedelta(seconds=40), False)
        self.assertEqual(events, [])
        self.assertEqual(corr.sweep(T0 + timedelta(seconds=400)), [])

    def test_flicker_back_inside_grace_is_not_a_change(self):
        corr = self.make()
        corr.note_presence(T0, True)
        corr.note_spike(T0 + timedelta(seconds=5), 0.30)
        corr.note_presence(T0 + timedelta(seconds=6), False)
        # Back to seen before the 30s stable window: no change,
        # so no handling — but the noise was still heard.
        self.assertEqual(
            corr.note_presence(T0 + timedelta(seconds=10), True), [])
        events = corr.sweep(T0 + timedelta(seconds=300))
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["type"], "noise_heard")

    def test_spike_after_change_still_counts_late(self):
        corr = self.make()
        corr.note_presence(T0, True)
        corr.note_presence(T0 + timedelta(seconds=5), False)
        corr.note_presence(T0 + timedelta(seconds=40), False)
        # the pet 20s after the confirmed change: still the same handling.
        events = corr.note_spike(T0 + timedelta(seconds=60), 0.28)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["direction"], "taken_out")

    def test_spike_too_old_for_change_is_noise(self):
        corr = self.make()
        corr.note_presence(T0, True)
        corr.note_spike(T0, 0.30)
        # Change 10 minutes later: outside the 180s window.
        corr.note_presence(T0 + timedelta(seconds=605), False)
        events = corr.note_presence(T0 + timedelta(seconds=640), False)
        self.assertEqual(events, [])

    def test_cooldown_suppresses_second_handling(self):
        corr = self.make(cooldown_seconds=600)
        corr.note_presence(T0, True)
        corr.note_spike(T0 + timedelta(seconds=5), 0.30)
        corr.note_presence(T0 + timedelta(seconds=7), False)
        first = corr.note_presence(T0 + timedelta(seconds=40), False)
        self.assertEqual(len(first), 1)
        # Put back in + another spike 2 minutes later: still cooling down.
        corr.note_spike(T0 + timedelta(seconds=120), 0.30)
        corr.note_presence(T0 + timedelta(seconds=122), True)
        second = corr.note_presence(T0 + timedelta(seconds=155), True)
        self.assertEqual(second, [])

    def test_first_presence_sets_baseline_no_event(self):
        corr = self.make()
        self.assertEqual(corr.note_presence(T0, True), [])
        self.assertEqual(corr.note_presence(T0, False), [])


class TestAudioConfig(unittest.TestCase):
    def test_defaults(self):
        cfg = load_config("/nonexistent/options.json")
        self.assertFalse(cfg["audio_enabled"])
        self.assertAlmostEqual(cfg["audio_threshold"], 0.08)
        self.assertNotIn("audio_rtsp_url", cfg)
        self.assertIn("handling_possible", cfg["notify_events"])
        self.assertIn("handling_possible", KNOWN_NOTIFY_EVENTS)

    def test_audio_enabled_needs_live_stream_url(self):
        cfg = dict(DEFAULTS, audio_enabled=True, live_stream_url="")
        with self.assertRaises(ConfigError):
            validate_config(cfg)
        cfg = dict(DEFAULTS, audio_enabled=True,
                   live_stream_url=RTSP_URL)
        self.assertTrue(validate_config(cfg)["audio_enabled"])

    def test_live_stream_url_must_be_rtsp(self):
        for bad in ("http://192.0.2.42/stream",
                    "https://example.com/x",
                    "rtsp://",
                    "rtsp://user:pass@host with space/stream"):
            cfg = dict(DEFAULTS, live_stream_url=bad)
            with self.assertRaises(ConfigError, msg=bad):
                validate_config(cfg)
        cfg = dict(DEFAULTS, live_stream_url=RTSP_URL)
        self.assertEqual(validate_config(cfg)["live_stream_url"], RTSP_URL)
        cfg = dict(DEFAULTS, live_stream_url="")
        self.assertEqual(validate_config(cfg)["live_stream_url"], "")

    def test_threshold_range(self):
        for bad in (0, 0.001, 0.95, 1.5, "loud", None):
            cfg = dict(DEFAULTS, audio_threshold=bad)
            with self.assertRaises(ConfigError, msg=str(bad)):
                validate_config(cfg)
        for good in (0.01, 0.08, 0.5, 0.9):
            cfg = dict(DEFAULTS, audio_threshold=good)
            self.assertAlmostEqual(
                validate_config(cfg)["audio_threshold"], good)

    def test_config_yaml_matches_defaults_and_schema(self):
        import yaml
        with open(os.path.join(ADDON, "config.yaml"),
                  encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        self.assertEqual(data["version"], "1.12.52")
        self.assertEqual(data["name"], "Bearded Dragon Detector (GPU)")
        self.assertEqual(data["panel_title"], "Bearded Dragon Detector (GPU)")
        options = data["options"]
        schema = data["schema"]
        self.assertEqual(set(options), set(schema))
        self.assertEqual(len(options), 66)
        for key in options:
            self.assertIn(key, DEFAULTS, f"{key} missing from DEFAULTS")
        self.assertEqual(options["audio_enabled"], False)
        self.assertEqual(options["audio_threshold"], 0.08)
        self.assertNotIn("audio_rtsp_url", options)
        self.assertIn("handling_possible", options["notify_events"])
        self.assertEqual(schema["audio_enabled"], "bool")
        self.assertEqual(schema["audio_threshold"], "float(0.01,0.9)")
        self.assertEqual(schema["live_stream_url"], "password")

    def test_option_kinds_match_schema(self):
        text = open(os.path.join(ADDON, "config.yaml"),
                    encoding="utf-8").read()
        import re
        schema = text.split("schema:", 1)[1]
        keys = re.findall(r"(?m)^  ([a-z_0-9]+):", schema)
        self.assertEqual(set(keys), set(OPTION_KINDS))
        self.assertEqual(len(OPTION_KINDS), 66)
        fields = {f["key"]: f for f in settings_fields()}
        self.assertEqual(fields["audio_enabled"]["kind"], "bool")
        self.assertEqual(fields["audio_threshold"]["kind"], "float")
        self.assertEqual(fields["live_stream_url"]["kind"], "password")
        self.assertNotIn("audio_rtsp_url", OPTION_KINDS)
        self.assertNotIn("audio_rtsp_url", PASSWORD_KEYS)

    def test_dockerfile_installs_ffmpeg_and_no_opencv(self):
        text = open(os.path.join(ADDON, "Dockerfile"),
                    encoding="utf-8").read()
        self.assertIn("ffmpeg", text)
        self.assertFalse(
            os.path.exists(os.path.join(ADDON, "requirements-live.txt")),
            "OpenCV live-view requirements are gone (ffmpeg does it)")


class TestAudioDiagnostics(unittest.TestCase):
    def test_audio_off_is_info_not_failure(self):
        checks = run_checks({"audio_enabled": False})
        audio = [c for c in checks if c["id"] == "audio"]
        self.assertEqual(len(audio), 1)
        self.assertEqual(audio[0]["status"], "ok")
        self.assertIn("off", audio[0]["detail"])

    def test_audio_listening_is_ok(self):
        checks = run_checks({"audio_enabled": True,
                             "audio_status": "listening"})
        audio = [c for c in checks if c["id"] == "audio"]
        self.assertEqual(audio[0]["status"], "ok")

    def test_audio_error_is_a_failure(self):
        checks = run_checks({"audio_enabled": True,
                             "audio_status": "error",
                             "audio_error": "ffmpeg is not installed"})
        audio = [c for c in checks if c["id"] == "audio"]
        self.assertEqual(audio[0]["status"], "fail")
        self.assertIn("ffmpeg", audio[0]["detail"])


# -- Worker integration: spike + presence change -> handling event ----

import io as _io  # noqa: E402

import main as worker_main  # noqa: E402
from detector import Detection  # noqa: E402
from mqtt_pub import MqttPublisher  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402

SETTINGS = {"host": "core-mosquitto", "port": 1883,
            "username": "addons", "password": "secret", "use_tls": False}

_JPEG = None


def synthetic_jpeg() -> bytes:
    global _JPEG
    if _JPEG is None:
        from PIL import Image
        buf = _io.BytesIO()
        Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
        _JPEG = buf.getvalue()
    return _JPEG


class FakeHA:
    def __init__(self):
        self.notified = []

    def notify(self, service, title, message):
        self.notified.append((service, title, message))


class FakeClient:
    def __init__(self):
        self.published = []

    def username_pw_set(self, username, password):
        pass

    def will_set(self, topic, payload=None, qos=0, retain=False):
        pass

    def tls_set(self, **kwargs):
        pass

    def connect(self, host, port, keepalive=60):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


class MutableDetector:
    mode = "model"
    class_names = ("bearded_dragon", "heating_lamp")

    def __init__(self):
        self.detections = [Detection("bearded_dragon", 0.90,
                                     0.6, 0.3, 0.85, 0.6)]

    def detect(self, frame):
        return list(self.detections)


class FakeRtspSource:
    """RtspSource stand-in: frames on demand, preset audio spikes."""

    source_kind = "rtsp"

    def __init__(self, spikes=()):
        self._spikes = list(spikes)
        self.status = "listening"
        self.audio_status = "listening"
        self.last_rms = 0.25 if spikes else None
        self.last_spike_at = (spikes[0]["at"].isoformat()
                              if spikes else None)
        self.last_error = None
        self._seq = 0

    def latest(self):
        self._seq += 1
        return synthetic_jpeg(), self._seq

    def ok(self):
        return True

    def failed(self):
        return False

    def acquire(self):
        return True

    def release(self):
        pass

    def poll_audio(self):
        spikes, self._spikes = self._spikes, []
        return spikes

    def start(self):
        return True

    def stop(self):
        pass


class FakePanel:
    def __init__(self):
        self.events = []
        self.updates = []

    def add_event(self, kind, cls, at, snapshot=None):
        self.events.append({"kind": kind, "class": cls, "at": at})

    def update(self, **kw):
        self.updates.append(kw)


class FakeTimeModule:
    """Drop-in for the `time` module with a controllable monotonic()."""

    def __init__(self):
        self.mono = 1_000.0

    def monotonic(self):
        return self.mono

    def __getattr__(self, name):
        return getattr(real_time, name)


class WorkerHandlingCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def make_worker(self, audio_spikes=(), notify_events=None):
        client = FakeClient()
        pub = MqttPublisher(SETTINGS, "camera.terrarium",
                            ["bearded_dragon", "heating_lamp"],
                            client=client)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        collector = UncertainFrameCollector(
            os.path.join(self._tmp.name, "uncertain"), 10)
        det = MutableDetector()
        cfg = {
            "camera_entity": "camera.terrarium",
            "confidence_threshold": 0.45,
            "uncertainty_low": 0.20,
            "analysis_width": 640,
            "scan_interval": 3,
            "heartbeat_interval": 60,
            "snapshot_dir": os.path.join(self._tmp.name, "snapshots"),
            "live_stream_url": RTSP_URL,
            "audio_enabled": True,
            "audio_threshold": 0.08,
            "notify_service": "notify.mobile_app_test",
            "notify_events": (notify_events if notify_events is not None
                             else ["camera_offline", "camera_recovered",
                                   "crash", "handling_possible"]),
            "activity_db_path": os.path.join(self._tmp.name, "act.db"),
        }
        self.ha = FakeHA()
        self.tracker = ActivityTracker(cfg)
        self.panel = FakePanel()
        self.det = det
        worker = worker_main.Worker(
            cfg, self.ha, det, pub, collector,
            tracker=self.tracker, panel=self.panel,
            rtsp_source=FakeRtspSource(audio_spikes),
            correlator=HandlingCorrelator(
                correlation_seconds=180, stable_seconds=0,
                late_spike_seconds=60, cooldown_seconds=0))
        return worker

    def test_spike_plus_taken_out_notifies_and_logs(self):
        worker = self.make_worker()
        fake_time = FakeTimeModule()
        with mock.patch.object(worker_main, "time", fake_time):
            worker.run_once()  # the pet seen: baseline presence.
            self.assertEqual(worker.run_once()["present"]["bearded_dragon"],
                             True)
            # Loud noise now (spike queued on the fake source).
            worker.rtsp_source = FakeRtspSource([{
                "at": datetime.now(timezone.utc), "rms": 0.30}])
            worker.run_once()
            # the pet is taken out of the cage. The absence
            # registers once it outlasts the presence hold
            # (15 s) — still well inside the correlator's
            # minutes-scale window around the spike.
            self.det.detections = []
            fake_time.mono += 16
            worker.run_once()
            self.assertEqual(worker.run_once()["present"]["bearded_dragon"],
                             False)
        # Timeline: a possible-handling event for the pet.
        timeline = self.tracker.timeline("bearded_dragon", limit=20)
        handling = [e for e in timeline
                    if e["type"] == "handling_possible"]
        self.assertEqual(len(handling), 1)
        self.assertIn("taken out", handling[0]["detail"])
        self.assertIn("possible", handling[0]["detail"].lower())
        # Panel: the event is there even without the tracker.
        kinds = [e["kind"] for e in self.panel.events]
        self.assertIn("handling_possible", kinds)
        # Notify: one handling notification, new product name.
        self.assertEqual(len(self.ha.notified), 1)
        service, title, message = self.ha.notified[0]
        self.assertEqual(service, "notify.mobile_app_test")
        self.assertIn("Bearded Dragon Detector", title)
        self.assertIn("possible handling", title.lower())
        self.assertIn("taken out", message.lower())
        self.assertIn("not proof", message.lower())
        # Panel state carries the last handling + last noise level.
        last_update = self.panel.updates[-1]
        self.assertEqual(last_update["audio_status"], "listening")
        self.assertIsNotNone(last_update["audio_last_handling"])
        self.assertEqual(
            last_update["audio_last_handling"]["direction"], "taken_out")

    def test_spike_with_no_presence_change_is_noise_only(self):
        old_spike = datetime.now(timezone.utc) - timedelta(seconds=200)
        worker = self.make_worker(audio_spikes=[
            {"at": old_spike, "rms": 0.30}])
        worker.run_once()  # the pet seen; old spike sweeps to noise.
        timeline = self.tracker.timeline("bearded_dragon", limit=20)
        noise = [e for e in timeline if e["type"] == "noise_heard"]
        self.assertEqual(len(noise), 1)
        self.assertEqual(
            [e for e in timeline if e["type"] == "handling_possible"], [])
        self.assertEqual(self.ha.notified, [])
        kinds = [e["kind"] for e in self.panel.events]
        self.assertIn("noise_heard", kinds)
        self.assertNotIn("handling_possible", kinds)

    def test_handling_notify_off_means_log_only(self):
        worker = self.make_worker(notify_events=["camera_offline"])
        fake_time = FakeTimeModule()
        with mock.patch.object(worker_main, "time", fake_time):
            worker.run_once()
            worker.rtsp_source = FakeRtspSource([{
                "at": datetime.now(timezone.utc), "rms": 0.30}])
            worker.run_once()
            self.det.detections = []
            # Absence registers once it outlasts the presence hold.
            fake_time.mono += 16
            worker.run_once()
        timeline = self.tracker.timeline("bearded_dragon", limit=20)
        self.assertEqual(
            len([e for e in timeline
                 if e["type"] == "handling_possible"]), 1)
        self.assertEqual(self.ha.notified, [])

    def test_blank_url_is_no_source_detection_waits(self):
        worker = self.make_worker()
        worker.rtsp_source = None
        summary = worker.run_once()
        self.assertFalse(summary["camera_ok"])
        self.assertEqual(worker.camera_status(),
                         "RTSP stream unavailable — retrying")


class TestPanelAudio(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain)

    def test_status_carries_audio_state(self):
        self.state.update(
            audio_enabled=True, audio_status="listening",
            audio_last_rms=0.12,
            audio_last_spike_at="2026-10-25T12:00:00-03:00",
            audio_last_handling={
                "type": "handling_possible", "direction": "put_in",
                "at": "2026-10-25T12:00:30-03:00", "rms": 0.3,
                "detail": "Possible handling: the pet put back in."})
        audio = self.state.status()["audio"]
        self.assertTrue(audio["enabled"])
        self.assertEqual(audio["status"], "listening")
        self.assertAlmostEqual(audio["last_rms"], 0.12)
        self.assertEqual(audio["last_handling"]["direction"], "put_in")

    def test_page_shows_audio_section_and_privacy_line(self):
        server = PanelServer(self.state, 0)
        server.start()
        self.addCleanup(server.stop)
        import urllib.request
        with urllib.request.urlopen(
                f"http://127.0.0.1:{server.port}/", timeout=5) as resp:
            body = resp.read().decode("utf-8")
        self.assertIn("Bearded Dragon Detector", body)
        self.assertIn("Audio & handling", body)
        self.assertIn("no audio is recorded or stored", body)
        self.assertNotIn("<title>Animal Detector</title>", body)

    def test_full_report_has_audio_section(self):
        self.state.update(
            audio_enabled=True, audio_status="listening",
            audio_last_rms=0.12,
            audio_last_handling={
                "type": "handling_possible", "direction": "taken_out",
                "at": "2026-10-25T12:00:30-03:00", "rms": 0.3,
                "detail": "Possible handling: the pet taken out."})
        report = self.state.full_report()
        self.assertIn("Bearded Dragon Detector — full report", report)
        self.assertIn("Audio & handling", report)
        self.assertIn("no audio is recorded or stored", report)
        self.assertIn("taken out", report)
        self.assertNotIn(RTSP_URL, report)


class TestRename(unittest.TestCase):
    def test_repository_name(self):
        import yaml
        with open(os.path.join(REPO, "repository.yaml"),
                  encoding="utf-8") as fh:
            repo_yaml = yaml.safe_load(fh)
        self.assertEqual(repo_yaml["name"], "Bearded Dragon Detector")
        with open(os.path.join(REPO, "repository.json"),
                  encoding="utf-8") as fh:
            repo_json = json.load(fh)
        self.assertEqual(repo_json["name"], "Bearded Dragon Detector")

    def test_slug_and_identifiers_unchanged(self):
        import yaml
        with open(os.path.join(ADDON, "config.yaml"),
                  encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        self.assertEqual(data["slug"], "bearded_dragon_ai_gpu")
        # Code identifiers, logger name, data paths stay as they were.
        import main as worker_main
        self.assertEqual(worker_main.log.name, "animal_detector")

    def test_mqtt_device_name(self):
        from mqtt_pub import MqttPublisher
        pub = MqttPublisher(SETTINGS, "camera.terrarium",
                            ["bearded_dragon"], client=FakeClient())
        device = pub._device_block()
        self.assertEqual(device["name"],
                         "Bearded Dragon Detector camera.terrarium")
        self.assertEqual(device["manufacturer"], "Bearded Dragon Detector")

    def test_no_animal_detector_display_name_left(self):
        # Production code only (app/ + config.yaml): the test
        # files themselves assert the OLD name is gone, and
        # CHANGELOG history is untouched by design.
        for root, _dirs, files in os.walk(os.path.join(ADDON, "app")):
            if "__pycache__" in root:
                continue
            for name in files:
                path = os.path.join(root, name)
                with open(path, encoding="utf-8",
                          errors="ignore") as fh:
                    text = fh.read()
                self.assertNotIn(
                    "Animal Detector", text,
                    f"{path} still shows the old display name")
        with open(os.path.join(ADDON, "config.yaml"),
                  encoding="utf-8") as fh:
            self.assertNotIn("Animal Detector", fh.read())
        for path in (os.path.join(REPO, "repository.yaml"),
                     os.path.join(REPO, "repository.json"),
                     os.path.join(REPO, "README.md")):
            with open(path, encoding="utf-8") as fh:
                self.assertNotIn("Animal Detector", fh.read(), path)


class TestSettingsToTop(unittest.TestCase):
    """v1.11.0 (owner's call): Settings sits at the top of the
    panel — after the header + jump row, before the live-view
    hero — so he does not scroll to find it. Presentation
    only: the 5 menus and everything below keep their order."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)

    def page(self) -> str:
        import urllib.request
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.server.port}/",
                timeout=5) as resp:
            return resp.read().decode("utf-8")

    def test_settings_not_on_front_page(self):
        # v1.12.2 (owner's correction: "I don't want it to be
        # on front page"): the served front page has NO settings
        # section at all — no settings pane, heading, form host
        # or save message in the HTML. Settings lives only
        # behind its button in the top bar; the view is built
        # when the tab is tapped. The bar itself is still there,
        # and the live view is still the first thing on it.
        text = self.page()
        for marker in ('id="tab-settings"', 'id="sec-settings"',
                       'id="settings"', 'id="savemsg"'):
            self.assertNotIn(marker, text)
        self.assertIn('data-tab="settings"', text)
        self.assertIn('id="tabbtn-settings"', text)
        self.assertLess(text.index("</nav>"),
                        text.index('id="hero"'))

    def test_audio_section_present(self):
        text = self.page()
        self.assertIn("Audio & handling", text)
        self.assertIn("no audio is recorded or stored", text)
        # Audio section sits with the presence/events area,
        # before Snapshots.
        self.assertLess(text.index("Audio & handling"),
                        text.index("<h2>Snapshots</h2>"))


if __name__ == "__main__":
    unittest.main()
