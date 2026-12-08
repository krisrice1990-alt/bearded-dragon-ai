"""Inference-source choice (v1.12.0): direct RTSP or Home Assistant camera.

The owner picks ONE source in Settings (Camera & scanning)
``source_mode`` — "direct_rtsp" (default: the healthy go2rtc
RTSP feed) or "home_assistant_camera" (the v1.10.4 HA chain:
one held-open MJPEG stream, then camera_proxy snapshots,
with the v1.10.3 Tapo rules). There is no silent auto-pick
between sources and no silent fallback either way:

- RTSP mode: the shared RtspSource is the only frame source
  (exactly as in v1.11.0); a blank URL means no source and
  detection waits; the HA chain never runs.
- HA mode: frames come from the HA chain only; a 404 on the
  configured entity is reported plainly as "camera not found
  in Home Assistant"; a 5xx tries only the configured entity;
  a stale-but-held stream takes NO snapshot.
- No auto-detect anywhere (v1.12.3): the owner finds the
  camera themselves — the RTSP URL for Direct RTSP, the
  exact entity id for Home Assistant camera. Nothing is
  looked up, no candidate list is built, no other camera
  is ever tried. A config still set to the removed
  home_assistant_auto mode waits with a plain message —
  it is never silently resolved or switched.

GPU inference is NOT built (see the GPU research report:
no workable path on the R7 240) — CPU inference stays the
engine and VA-API decode stays as it is.

Everything runs on fakes — no network, no real camera, no
live Home Assistant. The go2rtc feed being healthy and the
HA 404 are the reviewer's live observations, not this
suite's.
"""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main  # noqa: E402
from camera_resolve import (  # noqa: E402
    AUTO_REMOVED_MESSAGE,
    NO_CAMERA_MESSAGE,
    CameraResolveError,
    resolve_camera_entity,
)
from config import ConfigError, DEFAULTS, load_config, validate_config  # noqa: E402
from diagnostics import run_checks  # noqa: E402
from ha_api import (  # noqa: E402
    CameraError,
    CameraUnavailable,
    HomeAssistantAPI,
)
from hastream import HaCameraStream  # noqa: E402
from mqtt_pub import MqttPublisher  # noqa: E402
from detector import Detection  # noqa: E402
from selfconfig import OPTION_KINDS, settings_fields  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402
from webui import PanelState  # noqa: E402

RTSP_URL = "rtsp://testcam:secretpass@192.0.2.42:554/stream2"
RTSP_HOST = "192.0.2.42"
BASK_DETECTION = Detection("bearded_dragon", 0.90, 0.60, 0.10, 0.85, 0.40)


def jpeg_of(rgb) -> bytes:
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), rgb).save(buf, format="JPEG")
    return buf.getvalue()


JPEG_A = jpeg_of((90, 90, 90))
JPEG_B = jpeg_of((10, 20, 30))


def load_with(options):
    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False
    ) as fh:
        json.dump(options, fh)
        path = fh.name
    try:
        return load_config(path)
    finally:
        os.unlink(path)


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


SETTINGS = {
    "host": "core-mosquitto",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}


class FakeHA:
    """Home Assistant stand-in for HA mode: scripted snapshots."""

    def __init__(self, cameras=None, snapshots=None, stream=None):
        self.cameras = list(cameras or [])
        # snapshots: entity -> ("jpeg", bytes) | ("404", None)
        #   | ("500", None) | ("error", CameraError)
        self.snapshots = dict(snapshots or {})
        self.snapshot_calls: list[str] = []
        self.stream = stream
        self.notifications = []

    def notify(self, service, title, message):
        self.notifications.append((service, title, message))

    def list_camera_entities(self):
        return list(self.cameras)

    def fetch_snapshot(self, entity_id):
        self.snapshot_calls.append(entity_id)
        kind, payload = self.snapshots.get(
            entity_id, ("jpeg", JPEG_A))
        if kind == "jpeg":
            return payload
        if kind == "404":
            raise CameraUnavailable(
                f"camera {entity_id} not found in Home Assistant "
                "(HTTP 404). Check camera_entity in the add-on "
                "configuration.")
        if kind == "500":
            raise CameraError(
                f"camera_proxy for {entity_id} returned HTTP 500")
        raise payload

    def open_camera_stream(self, entity_id):
        if self.stream is not None:
            return self.stream
        raise CameraError("no stream configured in this fake")


class FakeRtspSource:
    source_kind = "rtsp"

    def __init__(self, frame=None):
        self.frame = frame
        self.status = "listening"
        self.audio_status = "off"
        self.last_rms = None
        self.last_spike_at = None
        self.last_error = None
        self._seq = 0
        self._failed = False
        self.started = False

    def latest(self):
        if self.frame is None:
            return None, self._seq
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return self.frame is not None and not self._failed

    def failed(self):
        return self._failed

    def acquire(self):
        return True

    def release(self):
        pass

    def poll_audio(self):
        return []

    def start(self):
        self.started = True
        return True

    def stop(self):
        pass


class FakeHaStream:
    """HaCameraStream stand-in: controllable frame + freshness."""

    source_kind = "ha"

    def __init__(self, frame=None, fresh=True, failed=False):
        self.frame = frame
        self._fresh = fresh
        self._failed = failed
        self._seq = 0
        self.acquired = 0
        self.released = 0

    def latest(self):
        if self.frame is None:
            return None, self._seq
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return self.frame is not None and self._fresh and not self._failed

    def failed(self):
        return self._failed

    def acquire(self):
        self.acquired += 1
        return True

    def release(self):
        self.released += 1


class FixedDetector:
    mode = "model"
    class_names = ("bearded_dragon",)

    def detect(self, frame):
        return [BASK_DETECTION]


class RecordingPanel:
    def __init__(self):
        self.updates = []
        self.events = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        self.events.append((kind, cls, at, snapshot))


def make_worker(tmp, ha=None, rtsp_source=None, ha_stream=None,
                **cfg_over):
    client = FakeClient()
    pub = MqttPublisher(
        SETTINGS, "camera.terrarium", ["bearded_dragon"],
        client=client, activity_enabled=False)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)
    if ha is None:
        ha = FakeHA()
    cfg = {
        "camera_entity": "camera.terrarium",
        "source_mode": "direct_rtsp",
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "frozen_frame_seconds": 600,
        "live_stream_url": RTSP_URL,
        "audio_enabled": False,
        "audio_threshold": 0.08,
    }
    cfg.update(cfg_over)
    worker = worker_main.Worker(
        cfg, ha, FixedDetector(), pub, collector,
        rtsp_source=rtsp_source, ha_stream=ha_stream)
    client.published.clear()
    return worker, client, ha


# -- config: source_mode --------------------------------------------

class TestSourceModeConfig(unittest.TestCase):
    def test_default_is_direct_rtsp(self):
        cfg = load_with({})
        self.assertEqual(cfg["source_mode"], "direct_rtsp")
        self.assertEqual(DEFAULTS["source_mode"], "direct_rtsp")

    def test_ha_mode_accepted(self):
        cfg = load_with({"source_mode": "home_assistant_camera"})
        self.assertEqual(cfg["source_mode"], "home_assistant_camera")

    def test_unknown_mode_rejected(self):
        for bad in ("auto", "frigate", "both", "", "RTSP"):
            with self.assertRaises(ConfigError, msg=bad):
                load_with({"source_mode": bad})

    def test_audio_needs_rtsp_mode(self):
        # HA camera_proxy is video only — there is no audio
        # to hear in HA mode, so enabling it there is a clean
        # rejection, never silent not-listening.
        with self.assertRaises(ConfigError):
            load_with({"source_mode": "home_assistant_camera",
                       "audio_enabled": True,
                       "live_stream_url": RTSP_URL})

    def test_audio_ok_in_rtsp_mode(self):
        cfg = load_with({"source_mode": "direct_rtsp",
                         "audio_enabled": True,
                         "live_stream_url": RTSP_URL})
        self.assertTrue(cfg["audio_enabled"])

    def test_blank_url_ok_in_rtsp_mode(self):
        # Blank URL = no source, detection waits (validated
        # at runtime, not a config error).
        cfg = load_with({"source_mode": "direct_rtsp",
                         "live_stream_url": ""})
        self.assertEqual(cfg["live_stream_url"], "")

    def test_non_rtsp_url_rejected(self):
        with self.assertRaises(ConfigError):
            load_with({"live_stream_url": "http://example.com/x.mjpg"})

    def test_source_mode_in_defaults_and_options(self):
        self.assertIn("source_mode", DEFAULTS)
        self.assertIn("source_mode", OPTION_KINDS)
        self.assertEqual(len(OPTION_KINDS), 68)
        fields = settings_fields()
        self.assertEqual(len(fields), 68)
        by_key = {f["key"]: f for f in fields}
        self.assertEqual(by_key["source_mode"]["kind"], "source_mode")
        self.assertEqual(by_key["source_mode"]["choices"],
                         ["direct_rtsp", "home_assistant_camera", "http_jpeg"])


# -- resolver: no auto-detect, stale auto waits ---------------------

class TestStaleAutoWaits(unittest.TestCase):
    def test_auto_mode_raises_the_plain_message(self):
        # A config still set to the removed auto mode is
        # never silently resolved or switched — the resolver
        # raises the plain removal message. ha is None: any
        # lookup would crash, so passing proves none happens.
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"source_mode": "home_assistant_auto",
                                 "camera_entity": ""}, None)
        self.assertEqual(str(ctx.exception), AUTO_REMOVED_MESSAGE)

    def test_auto_word_raises_the_plain_message(self):
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity(
                {"source_mode": "home_assistant_camera",
                 "camera_entity": "auto"}, None)
        self.assertEqual(str(ctx.exception), AUTO_REMOVED_MESSAGE)

    def test_explicit_entity_wins_without_lookup(self):
        result = resolve_camera_entity(
            {"camera_entity": "camera.barn"}, None)
        self.assertEqual(result, "camera.barn")

    def test_blank_refuses_without_lookup(self):
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"camera_entity": ""}, None)
        self.assertIn("no camera", str(ctx.exception).lower())


# -- Worker: RTSP mode unchanged, no HA fallback --------------------

class TestRtspModeNoFallback(unittest.TestCase):
    def test_rtsp_frame_used_and_ha_never_touched(self):
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(cameras=["camera.attic", "camera.barn"],
                        snapshots={"camera.terrarium": ("500", None)})
            source = FakeRtspSource(frame=JPEG_A)
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(worker.rtsp_source, source)
            self.assertIsNone(worker.ha_stream)
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(
                panel.updates[-1]["frame_source"], "rtsp")

    def test_blank_url_in_rtsp_mode_waits_no_ha_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(cameras=["camera.terrarium"],
                        snapshots={"camera.terrarium": ("jpeg", JPEG_A)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, live_stream_url="")
            self.assertIsNone(worker.rtsp_source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertIn("no live stream URL",
                          panel.updates[-1]["camera_error"])

    def test_rtsp_mode_never_builds_ha_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=FakeRtspSource(frame=JPEG_A))
            self.assertIsNone(worker.ha_stream)
            self.assertEqual(worker.source_mode, "direct_rtsp")


# -- Worker: HA mode -------------------------------------------------

class TestHaMode(unittest.TestCase):
    def test_stream_frame_used(self):
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeHaStream(frame=JPEG_A)
            ha = FakeHA(cameras=["camera.terrarium"])
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=stream,
                source_mode="home_assistant_camera",
                live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertIsNone(worker.rtsp_source)
            self.assertEqual(
                panel.updates[-1]["frame_source"], "stream")
            self.assertEqual(ha.snapshot_calls, [])

    def test_snapshot_when_no_stream(self):
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(cameras=["camera.terrarium"],
                        snapshots={"camera.terrarium": ("jpeg", JPEG_B)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frame_source"], "snapshot")
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])

    def test_stale_held_stream_takes_no_snapshot(self):
        # v1.10.3 Tapo rule: a stale-but-held stream keeps its
        # hold and NO snapshot is taken while the session is
        # held — snapshotting would open a second session on
        # the camera's 2-stream limit.
        with tempfile.TemporaryDirectory() as tmp:
            stream = FakeHaStream(frame=JPEG_A, fresh=False,
                                  failed=False)
            ha = FakeHA(cameras=["camera.terrarium"],
                        snapshots={"camera.terrarium": ("jpeg", JPEG_B)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=stream,
                source_mode="home_assistant_camera",
                live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertIn("stale",
                          panel.updates[-1]["camera_error"])

    def test_5xx_tries_only_the_configured_entity(self):
        # v1.10.3: a 5xx means the camera is saturated — the
        # other cameras would hit the same full camera.
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(
                cameras=["camera.terrarium", "camera.barn"],
                snapshots={"camera.terrarium": ("500", None),
                           "camera.barn": ("jpeg", JPEG_A)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])

    def test_404_reported_plainly_as_camera_not_found(self):
        # The reviewer's live case: the HA entities are gone
        # (Tapo integration removed) and inference gets 404.
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(
                cameras=["camera.terrarium"],
                snapshots={"camera.terrarium": ("404", None)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertIn("camera not found in Home Assistant",
                          panel.updates[-1]["camera_error"])
            # And no RTSP source was built as a fallback.
            self.assertIsNone(worker.rtsp_source)

    def test_404_tries_only_the_configured_entity(self):
        # v1.12.3: no auto-detect, no trying other cameras —
        # the owner typed this one. Even though Home
        # Assistant knows a second camera that could serve a
        # frame, it is never tried.
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(
                cameras=["camera.terrarium", "camera.barn"],
                snapshots={"camera.terrarium": ("404", None),
                           "camera.barn": ("jpeg", JPEG_A)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, ["camera.terrarium"])
            self.assertIn("camera not found in Home Assistant",
                          panel.updates[-1]["camera_error"])
            self.assertIn("camera.terrarium",
                          panel.updates[-1]["camera_error"])
            self.assertNotIn("camera.barn",
                             panel.updates[-1]["camera_error"])

    def test_no_camera_chosen_waits(self):
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(cameras=[])
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                camera_entity="", live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertIn("camera",
                          panel.updates[-1]["camera_error"].lower())

    def test_test_connection_404_is_plain(self):
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(
                cameras=["camera.terrarium"],
                snapshots={"camera.terrarium": ("404", None)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                live_stream_url="")
            result = worker.test_camera_connection()
            self.assertFalse(result["ok"])
            self.assertIn("camera not found in Home Assistant",
                          result["detail"])

    def test_test_connection_snapshot_ok(self):
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(
                cameras=["camera.terrarium"],
                snapshots={"camera.terrarium": ("jpeg", JPEG_A)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                live_stream_url="")
            result = worker.test_camera_connection()
            self.assertTrue(result["ok"])
            self.assertIn("camera.terrarium", result["detail"])


# -- ha_api: snapshot + stream restored ------------------------------

class TestHaApiRestored(unittest.TestCase):
    def make_api(self, status, body):
        api = HomeAssistantAPI(token="t")
        api._request = lambda method, path, payload=None: (status, body)
        return api

    def test_fetch_snapshot_returns_jpeg(self):
        api = self.make_api(200, JPEG_A)
        self.assertEqual(
            api.fetch_snapshot("camera.terrarium"), JPEG_A)

    def test_fetch_snapshot_404_is_camera_not_found(self):
        api = self.make_api(404, b"not found")
        with self.assertRaises(CameraUnavailable) as ctx:
            api.fetch_snapshot("camera.terrarium")
        self.assertIn("camera not found in Home Assistant",
                      str(ctx.exception))

    def test_fetch_snapshot_5xx_raises_without_retry(self):
        api = self.make_api(500, b"error")
        with self.assertRaises(CameraError):
            api.fetch_snapshot("camera.terrarium")

    def test_open_camera_stream_rejects_bad_entity(self):
        api = HomeAssistantAPI(token="t")
        with self.assertRaises(CameraError):
            api.open_camera_stream("camera.a/b")
        with self.assertRaises(CameraError):
            api.open_camera_stream("light.kitchen")


class TestHaCameraStream(unittest.TestCase):
    def test_extracts_jpeg_and_reports_ok(self):
        import threading

        frame = JPEG_A
        delivered = [b"--frame\r\nContent-Type: image/jpeg\r\n\r\n"
                     + frame + b"\r\n"]

        class Resp:
            def __init__(self):
                self.closed = threading.Event()

            def read(self, n):
                if delivered:
                    return delivered.pop(0)
                self.closed.wait(5)
                return b""

            def close(self):
                self.closed.set()

        stream = HaCameraStream("camera.terrarium", lambda e: Resp())
        self.assertTrue(stream.acquire())
        deadline = 0
        while stream.latest()[0] is None and deadline < 50:
            import time
            time.sleep(0.05)
            deadline += 1
        self.assertEqual(stream.latest()[0], frame)
        self.assertTrue(stream.ok())
        stream.stop()


# -- panel: source shown, choice persisted ---------------------------

class TestPanelSourceDisplay(unittest.TestCase):
    def _panel(self, source_mode, entity="camera.terrarium",
               settings_extra=None):
        settings = {
            "source_mode": source_mode,
            "camera_entity": entity,
            "live_stream_url": "set",
        }
        if settings_extra:
            settings.update(settings_extra)
        return PanelState(
            entity, "model",
            tempfile.mkdtemp(), settings=settings,
            settings_fields=settings_fields())

    def test_rtsp_status_shows_host_only_never_url(self):
        panel = self._panel("direct_rtsp")
        panel.update(
            frame=JPEG_A, frame_at="2026-10-24T21:30:00+00:00",
            present={"bearded_dragon": False},
            confidence={"bearded_dragon": None},
            last_seen={}, camera_ok=True,
            frame_source="rtsp", frame_entity="camera.terrarium",
            source_mode="direct_rtsp",
            source_label=f"RTSP stream (host {RTSP_HOST})")
        status = panel.status()
        self.assertEqual(status["source_mode"], "direct_rtsp")
        self.assertIn(RTSP_HOST, status["detection_source"])
        self.assertNotIn("secretpass", status["detection_source"])
        self.assertNotIn(RTSP_URL, panel.full_report())
        self.assertIn(RTSP_HOST, panel.full_report())

    def test_ha_status_shows_entity(self):
        panel = self._panel("home_assistant_camera")
        panel.update(
            frame=JPEG_A, frame_at="2026-10-24T21:30:00+00:00",
            present={"bearded_dragon": False},
            confidence={"bearded_dragon": None},
            last_seen={}, camera_ok=True,
            frame_source="snapshot", frame_entity="camera.terrarium",
            source_mode="home_assistant_camera",
            source_label="Home Assistant camera camera.terrarium")
        status = panel.status()
        self.assertEqual(status["source_mode"],
                         "home_assistant_camera")
        self.assertIn("camera.terrarium",
                      status["detection_source"])
        self.assertIn(
            "Detection source: Home Assistant camera "
            "camera.terrarium", panel.full_report())

    def test_typed_entity_persists_via_settings_save(self):
        # v1.12.3: there is no camera choice flow any more —
        # the owner types the entity id in Settings (Camera &
        # scanning) and the plain settings save persists it.
        saved = {}

        def on_save(submitted):
            saved.update(submitted)
            return True, "Settings saved."

        panel = self._panel("home_assistant_camera", entity="")
        panel._on_save = on_save
        ok, _msg = panel.save_settings({
            "camera_entity": "camera.barn",
            "source_mode": "home_assistant_camera"})
        self.assertTrue(ok)
        self.assertEqual(saved.get("camera_entity"), "camera.barn")
        self.assertEqual(saved.get("source_mode"),
                         "home_assistant_camera")

    def test_stale_auto_status_says_plainly(self):
        # A stale auto config reaches the panel as plain
        # words: the label names the removal and the status
        # carries the same message (update() must NOT
        # translate it back to "Connecting...").
        panel = self._panel("home_assistant_auto", entity="")
        panel.update(
            camera_status=AUTO_REMOVED_MESSAGE,
            source_mode="home_assistant_auto",
            source_label=("Auto-detect was removed — pick the "
                          "camera yourself"))
        status = panel.status()
        self.assertEqual(status["source_mode"], "home_assistant_auto")
        self.assertEqual(status["camera_status"], AUTO_REMOVED_MESSAGE)
        self.assertIn("Auto-detect was removed",
                      status["source_label"])
        self.assertIn("Auto-detect was removed", panel.full_report())
        self.assertNotIn("camera_choice_required", status)
        self.assertNotIn("camera_candidates", status)


# -- diagnostics: source named ---------------------------------------

class TestDiagnosticsSource(unittest.TestCase):
    def test_rtsp_source_named(self):
        checks = run_checks({
            "frame_source": "rtsp",
            "frame_at": "2026-10-24T21:30:00+00:00",
            "camera_ok": True,
            "source_mode": "direct_rtsp",
            "source_label": f"RTSP stream (host {RTSP_HOST})",
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["source"]["status"], "ok")
        self.assertIn(RTSP_HOST, by_id["source"]["detail"])
        self.assertNotIn("secretpass", by_id["source"]["detail"])

    def test_ha_no_camera_chosen_warns(self):
        checks = run_checks({
            "frame_source": None,
            "camera_ok": None,
            "source_mode": "home_assistant_camera",
            "source_label": "Home Assistant camera "
                            "(no camera chosen yet)",
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["source"]["status"], "warn")
        self.assertIn("no camera chosen", by_id["source"]["detail"])
        self.assertIn("type the camera entity id",
                      by_id["source"]["detail"])

    def test_stale_auto_warns_with_the_plain_message(self):
        checks = run_checks({
            "frame_source": None,
            "camera_ok": None,
            "source_mode": "home_assistant_auto",
            "source_label": ("Auto-detect was removed — pick the "
                             "camera yourself"),
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["source"]["status"], "warn")
        self.assertIn("Auto-detect was removed",
                      by_id["source"]["detail"])


# -- packaging: version + options == schema --------------------------

class TestPackaging1120(unittest.TestCase):
    def test_config_yaml_version_and_source_mode(self):
        import yaml

        addon = os.path.abspath(
            os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(addon, "config.yaml"),
                  encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
        self.assertEqual(str(cfg["version"]), "1.12.79")
        self.assertEqual(set(cfg["options"]), set(cfg["schema"]))
        self.assertEqual(len(cfg["options"]), 68)
        self.assertIn("source_mode", cfg["options"])
        self.assertEqual(cfg["options"]["source_mode"], "direct_rtsp")
        self.assertIn("direct_rtsp", str(cfg["schema"]["source_mode"]))
        self.assertIn("home_assistant_camera",
                      str(cfg["schema"]["source_mode"]))
        self.assertNotIn("home_assistant_auto",
                         str(cfg["schema"]["source_mode"]))

    def test_yaml_schema_lists_match_code_choices(self):
        # REGRESSION (v1.12.1): the shipped 1.12.0 config.yaml
        # listed only two source modes while the code and the
        # panel offered three — the Supervisor enforces the
        # YAML schema on save, so picking auto in the panel
        # passed the panel's own check and then got rejected
        # by the Supervisor. The suite was green because every
        # check used SOURCE_MODES and none read the YAML list.
        # This test pins it: every list(...) schema entry in
        # config.yaml must equal the code's choices exactly.
        import yaml

        from config import SOURCE_MODES
        from selfconfig import FIELD_CHOICES

        addon = os.path.abspath(
            os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(addon, "config.yaml"),
                  encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
        schema = cfg["schema"]
        for key, spec in schema.items():
            spec = str(spec)
            if not spec.startswith("list(") or not spec.endswith(")"):
                continue
            listed = spec[len("list("):-1].split("|")
            kind = OPTION_KINDS[key]
            self.assertIn(kind, FIELD_CHOICES, key)
            self.assertEqual(listed, list(FIELD_CHOICES[kind]), key)
        # And the headline case, directly against SOURCE_MODES:
        self.assertEqual(
            str(schema["source_mode"]),
            "list(" + "|".join(SOURCE_MODES) + ")")

    def test_every_option_in_defaults(self):
        import yaml

        addon = os.path.abspath(
            os.path.join(os.path.dirname(__file__), ".."))
        with open(os.path.join(addon, "config.yaml"),
                  encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
        for key in cfg["options"]:
            self.assertIn(key, DEFAULTS, key)
        for key in cfg["schema"]:
            self.assertIn(key, DEFAULTS, key)

    def test_validate_config_rejects_bad_source_mode(self):
        cfg = dict(DEFAULTS)
        cfg["source_mode"] = "both"
        with self.assertRaises(ConfigError):
            validate_config(cfg)


if __name__ == "__main__":
    unittest.main()


# -- extra review findings (full review, 2026-10-25) -------------------

class TestNoAutoDetect(unittest.TestCase):
    """No auto-detect anywhere (v1.12.3). Blank means "no
    camera configured" — detection waits and the panel says
    so; the word "auto" and the auto mode are both rejected
    for NEW configs, while a STORED auto config loads and
    waits with the plain message (load_config grandfathers
    it — the add-on must stay up so the panel can say so)."""

    def test_blank_means_no_camera(self):
        cfg = load_with({})
        self.assertEqual(cfg["camera_entity"], "")
        self.assertNotIn("camera_auto", cfg)
        cfg = load_with({"camera_entity": ""})
        self.assertEqual(cfg["camera_entity"], "")

    def test_auto_mode_rejected_for_new_configs(self):
        # validate_config (the save path) refuses auto with
        # the plain removal message. (load_with would NOT
        # raise for a STORED auto config — load_config
        # grandfathers it; see test_stale_auto_config_... .)
        with self.assertRaises(ConfigError) as ctx:
            validate_config(dict(DEFAULTS,
                                 source_mode="home_assistant_auto"))
        self.assertEqual(str(ctx.exception), AUTO_REMOVED_MESSAGE)

    def test_stale_auto_config_loads_and_waits(self):
        # load_config grandfathers a STORED auto config: it
        # loads (no ConfigError), keeps the mode so the
        # worker/panel can name it, and clears the entity.
        cfg = load_with({"source_mode": "home_assistant_auto"})
        self.assertEqual(cfg["source_mode"], "home_assistant_auto")
        self.assertEqual(cfg["camera_entity"], "")
        cfg = load_with({"source_mode": "home_assistant_auto",
                         "camera_entity": "camera.terrarium"})
        self.assertEqual(cfg["source_mode"], "home_assistant_auto")
        self.assertEqual(cfg["camera_entity"], "")

    def test_stale_auto_worker_waits_with_the_plain_message(self):
        # The grandfathered config reaches a Worker that
        # builds NO source and raises the plain message on
        # every fetch — never silently a camera or a switch.
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(cameras=["camera.terrarium"],
                        snapshots={"camera.terrarium": ("jpeg", JPEG_A)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_auto",
                camera_entity="", live_stream_url="")
            self.assertIsNone(worker.rtsp_source)
            self.assertIsNone(worker.ha_stream)
            self.assertEqual(worker.source_label(),
                             "Auto-detect was removed — pick the "
                             "camera yourself")
            self.assertEqual(worker.camera_status(),
                             AUTO_REMOVED_MESSAGE)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertEqual(panel.updates[-1]["camera_error"],
                             AUTO_REMOVED_MESSAGE)

    def test_auto_word_rejected_in_every_mode(self):
        # The word "auto" as the entity is rejected by
        # validate_config in every mode (load_config clears
        # a STORED one, so this goes through validate_config
        # directly, not load_with).
        for mode in ("direct_rtsp", "home_assistant_camera"):
            with self.assertRaises(ConfigError, msg=mode) as ctx:
                validate_config(dict(DEFAULTS, source_mode=mode,
                                     camera_entity="auto"))
            self.assertEqual(str(ctx.exception), AUTO_REMOVED_MESSAGE)
        # ...and a stored "auto" entity is cleared at load.
        cfg = load_with({"source_mode": "direct_rtsp",
                         "camera_entity": "auto"})
        self.assertEqual(cfg["camera_entity"], "")

    def test_blank_resolve_refuses_without_lookup(self):
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"camera_entity": ""}, None)
        self.assertIn("no camera", str(ctx.exception).lower())

    def test_non_camera_entity_rejected(self):
        with self.assertRaises(ConfigError):
            validate_config(dict(DEFAULTS,
                                 camera_entity="light.kitchen"))


class TestSnapshotAgeRetention(unittest.TestCase):
    """retention_days_snapshots was displayed but never
    enforced (pruning was count-only). Snapshots older
    than the retention window are deleted at save time,
    in addition to the count cap — with boundary tests."""

    def _seed(self, tmp, days_old):
        import time as _time

        path = os.path.join(tmp, f"old_{days_old}.jpg")
        with open(path, "wb") as fh:
            fh.write(JPEG_A)
        os.utime(path, (_time.time() - days_old * 86400,
                        _time.time() - days_old * 86400))
        return path

    def test_old_snapshots_pruned_by_age(self):
        import time as _time

        with tempfile.TemporaryDirectory() as tmp:
            snaps = os.path.join(tmp, "snapshots")
            os.makedirs(snaps)
            old = self._seed(snaps, 8)
            recent = self._seed(snaps, 1)
            worker, _c, _h = make_worker(
                tmp, rtsp_source=FakeRtspSource(frame=JPEG_A),
                retention_days_snapshots=7)
            saved = worker._save_snapshot(JPEG_A, ["bearded_dragon"])
            self.assertIsNotNone(saved)
            self.assertFalse(os.path.exists(old))
            self.assertTrue(os.path.exists(recent))

    def test_retention_boundary(self):
        import time as _time

        with tempfile.TemporaryDirectory() as tmp:
            snaps = os.path.join(tmp, "snapshots")
            os.makedirs(snaps)
            now = _time.time()
            just_over = os.path.join(snaps, "just_over.jpg")
            just_under = os.path.join(snaps, "just_under.jpg")
            for path in (just_over, just_under):
                with open(path, "wb") as fh:
                    fh.write(JPEG_A)
            os.utime(just_over, (now - 7 * 86400 - 60,
                                 now - 7 * 86400 - 60))
            os.utime(just_under, (now - 7 * 86400 + 3600,
                                  now - 7 * 86400 + 3600))
            worker, _c, _h = make_worker(
                tmp, rtsp_source=FakeRtspSource(frame=JPEG_A),
                retention_days_snapshots=7)
            worker._save_snapshot(JPEG_A, ["bearded_dragon"])
            self.assertFalse(os.path.exists(just_over))
            self.assertTrue(os.path.exists(just_under))


class TestModelProvenance(unittest.TestCase):
    """Model provenance: what model, which SHA, verified or
    not, which label map, which classes, which inference
    provider — recorded at load and shown in diagnostics,
    never guessed. GPU is never claimed: the provider is
    the one actually in use (CPUExecutionProvider on this
    box; go2rtc using the GPU for decode is not inference)."""

    def test_motion_provenance_is_honest(self):
        from detector import make_detector, model_provenance

        det, mode = make_detector({})
        prov = model_provenance(det, {})
        self.assertEqual(prov["engine"], "motion")
        self.assertIsNone(prov["provider"])
        self.assertFalse(prov["sha_verified"])
        # Motion has no model classes — the provenance says
        # so honestly ("motion"), it never invents class names.
        self.assertEqual(
            prov["classes"],
            list(getattr(det, "class_names", [])) or ["motion"])

    def test_sha_mismatch_falls_back_and_is_recorded(self):
        import hashlib

        from detector import make_detector, model_provenance

        with tempfile.NamedTemporaryFile(
                "wb", suffix=".onnx", delete=False) as fh:
            fh.write(b"not a real model")
            path = fh.name
        try:
            det, mode = make_detector({
                "model_path": path,
                "model_sha256": "0" * 64,
                "motion_threshold": 25,
                "min_blob_area": 120,
            })
            self.assertEqual(mode, "motion (model unavailable)")
            prov = model_provenance(det, {"model_path": path})
            self.assertEqual(prov["engine"], "motion")
            self.assertIn("SHA-256 mismatch", prov["model_error"])
            self.assertFalse(prov["sha_verified"])
        finally:
            os.unlink(path)

    def test_provenance_from_detector_attributes(self):
        from detector import model_provenance

        class FakeDet:
            mode = "model"
            class_names = ("bearded_dragon", "heating_lamp")
            inference_provider = ["CPUExecutionProvider"]
            model_sha256 = "abc123"
            sha_verified = True
            labelmap_path = "/share/x/labels.txt"
            labelmap_sha256 = "def456"
            class_names_source = "labelmap"

        prov = model_provenance(
            FakeDet(),
            {"model_path": "/share/x/model.onnx",
             "model_sha256": "abc123",
             "labelmap_path": "/share/x/labels.txt"})
        self.assertEqual(prov["provider"], "CPUExecutionProvider")
        self.assertTrue(prov["sha_verified"])
        self.assertEqual(prov["labelmap_sha256"], "def456")
        self.assertEqual(prov["class_names_source"], "labelmap")
        self.assertEqual(prov["classes"],
                         ["bearded_dragon", "heating_lamp"])

    def test_diagnostics_names_provider_and_sha_state(self):
        checks = run_checks({
            "frame_source": "rtsp",
            "frame_at": "2026-10-24T21:30:00+00:00",
            "camera_ok": True,
            "model_loaded": True,
            "model_sha_matches": True,
            "model_provenance": {
                "engine": "onnx",
                "provider": "CPUExecutionProvider",
                "sha_verified": True,
                "classes": ["bearded_dragon"],
                "class_names_source": "labelmap",
            },
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["model"]["status"], "ok")
        # The provider is reported in plain words — the raw
        # provider id is never shown to the owner.
        self.assertIn("CPU (ONNX Runtime)", by_id["model"]["detail"])
        self.assertNotIn("CPUExecutionProvider",
                         by_id["model"]["detail"])
        self.assertNotIn("GPU", by_id["model"]["detail"])
        self.assertIn("SHA verified", by_id["model"]["detail"])
        self.assertNotIn("GPU", by_id["model"]["detail"])

    def test_diagnostics_flags_unverified_sha(self):
        checks = run_checks({
            "frame_source": "rtsp",
            "frame_at": "2026-10-24T21:30:00+00:00",
            "camera_ok": True,
            "model_loaded": True,
            "model_sha_matches": None,
            "model_provenance": {
                "engine": "onnx",
                "provider": "CPUExecutionProvider",
                "sha_verified": False,
                "classes": ["bearded_dragon"],
                "class_names_source": "onnx-metadata",
            },
        })
        by_id = {c["id"]: c for c in checks}
        self.assertIn("not verified", by_id["model"]["detail"])


class TestRtspRequirements(unittest.TestCase):
    """Direct-RTSP requirements from the review: one bounded
    reader, newest JPEG only, shared by inference + panel,
    freshness/reconnect/last-frame tracked, no session per
    scan, no URL in logs or errors, unavailable on stale,
    never synthesize a negative."""

    def test_error_never_contains_url_or_password(self):
        import time as _time

        from rtsp_source import RtspSource

        def bad_spawn(cmd, audio_fd):
            raise RuntimeError(
                f"could not open {RTSP_URL} (bad password)")

        src = RtspSource(RTSP_URL, audio_enabled=False,
                         _spawn=bad_spawn, vaapi=False)
        self.assertTrue(src.start())
        deadline = _time.time() + 5
        while src.last_error is None and _time.time() < deadline:
            _time.sleep(0.05)
        src.stop()
        self.assertIsNotNone(src.last_error)
        self.assertNotIn("secretpass", src.last_error)
        self.assertNotIn(RTSP_URL, src.last_error)
        self.assertNotIn("192.0.2.42", src.last_error)

    def test_worker_and_panel_share_one_rtsp_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=JPEG_A)
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=source)
            self.assertIs(worker.rtsp_source, source)
            # The worker never builds a second source: the
            # injected object is the one it reads from.
            self.assertEqual(worker._fetch_frame()[1], "rtsp")

    def test_no_frame_means_no_detection_no_negative(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = FakeRtspSource(frame=None)
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=source)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(summary["present"], {})
            # Nothing published from a missing frame.
            self.assertEqual(_client.published, [])

    def test_rtsp_host_helper_never_leaks_credentials(self):
        from rtsp_source import rtsp_host

        self.assertEqual(rtsp_host(RTSP_URL), RTSP_HOST)
        self.assertEqual(rtsp_host(""), "")
        self.assertNotIn("secretpass", rtsp_host(RTSP_URL))


# -- upgrade migration (second review, 2026-10-25) -------------------

class TestUpgradeMigration(unittest.TestCase):
    """Upgrade coverage: a config from an older version must
    migrate explicitly — never silently switch modes, never
    silently degrade a valid model to motion, never require
    hardware the host does not have.

    - v1.11.0 (RTSP-only) config: live_stream_url set, no
      source_mode -> direct_rtsp, works exactly as before.
    - v1.10.4 (HA camera) config: camera_entity set, no
      source_mode -> direct_rtsp (the explicit default), NOT
      a silent switch to HA inference. Detection waits with
      a clear message when no RTSP URL is set, and the panel
      shows the active mode so the owner can switch to HA
      mode in Settings if that is what they want.
    - Missing model hash: the model still runs, unverified,
      with its hash adopted and reported — no silent motion.
    - Mismatched model hash: motion fallback, recorded.
    - Removed HA entity: plain "camera not found" + waits.
    - /dev/dri: no device mapping in the manifest — the
      default deployment is CPU-safe.
    """

    def test_rtsp_only_config_migrates_unchanged(self):
        cfg = load_with({"live_stream_url": RTSP_URL})
        self.assertEqual(cfg["source_mode"], "direct_rtsp")
        self.assertEqual(cfg["live_stream_url"], RTSP_URL)
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _ha = make_worker(
                tmp, rtsp_source=FakeRtspSource(frame=JPEG_A),
                source_mode=cfg["source_mode"],
                live_stream_url=cfg["live_stream_url"])
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertEqual(
                panel.updates[-1]["frame_source"], "rtsp")

    def test_ha_camera_config_migrates_to_explicit_default(self):
        # A v1.10.4 config: camera_entity set, no source_mode,
        # no RTSP URL. v1.12.0 loads it as direct_rtsp — the
        # mode is the documented default, shown in the panel,
        # and HA inference does NOT silently start: no HA
        # snapshot, no HA stream, detection waits and says why.
        cfg = load_with({"camera_entity": "camera.terrarium"})
        self.assertEqual(cfg["source_mode"], "direct_rtsp")
        self.assertEqual(cfg["camera_entity"], "camera.terrarium")
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(
                cameras=["camera.terrarium"],
                snapshots={"camera.terrarium": ("404", None)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None,
                source_mode=cfg["source_mode"],
                camera_entity=cfg["camera_entity"],
                live_stream_url="")
            self.assertIsNone(worker.rtsp_source)
            self.assertIsNone(worker.ha_stream)
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertEqual(ha.snapshot_calls, [])
            self.assertIn("no live stream URL",
                          panel.updates[-1]["camera_error"])
            self.assertEqual(
                panel.updates[-1]["source_mode"], "direct_rtsp")

    def test_missing_model_hash_runs_unverified_not_motion(self):
        import hashlib

        from detector import _verify_model_sha256, model_provenance

        with tempfile.NamedTemporaryFile(
                "wb", suffix=".onnx", delete=False) as fh:
            fh.write(b"fake model bytes")
            path = fh.name
        try:
            digest = hashlib.sha256(b"fake model bytes").hexdigest()
            # No recorded SHA is not a failure: the check
            # passes and the model may load.
            _verify_model_sha256(path, "")
            _verify_model_sha256(path, None)

            class FakeDet:
                mode = "model"
                class_names = ("bearded_dragon",)
                inference_provider = ["CPUExecutionProvider"]
                model_sha256 = digest
                sha_verified = False
                class_names_source = "labelmap"

            prov = model_provenance(
                FakeDet(), {"model_path": path})
            self.assertFalse(prov["sha_verified"])
            self.assertTrue(prov["sha_adopted"])
            self.assertEqual(prov["model_sha256"], digest)
            self.assertEqual(prov["engine"], "onnx")
            # And the diagnostics say so plainly — adopted,
            # not silently degraded.
            checks = run_checks({
                "model_loaded": True,
                "model_provenance": prov,
            })
            by_id = {c["id"]: c for c in checks}
            self.assertEqual(by_id["model"]["status"], "warn")
            self.assertIn("adopted", by_id["model"]["detail"])
        finally:
            os.unlink(path)

    def test_mismatched_model_hash_recorded_in_provenance(self):
        from detector import make_detector

        with tempfile.NamedTemporaryFile(
                "wb", suffix=".onnx", delete=False) as fh:
            fh.write(b"not a real model")
            path = fh.name
        try:
            det, mode = make_detector({
                "model_path": path,
                "model_sha256": "0" * 64,
                "motion_threshold": 25,
                "min_blob_area": 120,
            })
            self.assertEqual(mode, "motion (model unavailable)")
            # Recorded on the detector's own provenance, not
            # just in a log line.
            self.assertIn("SHA-256 mismatch",
                          det.provenance["model_error"])
            self.assertFalse(det.provenance["sha_verified"])
            self.assertFalse(det.provenance["sha_adopted"])
        finally:
            os.unlink(path)

    def test_removed_ha_entity_reports_plainly_and_waits(self):
        # The entity was configured, then removed from Home
        # Assistant (the reviewer's live case): snapshots 404
        # and the entity list no longer has it — plain message,
        # detection waits, no RTSP fallback built.
        with tempfile.TemporaryDirectory() as tmp:
            ha = FakeHA(
                cameras=[],
                snapshots={"camera.terrarium": ("404", None)})
            worker, _client, _ha = make_worker(
                tmp, ha=ha, rtsp_source=None, ha_stream=None,
                source_mode="home_assistant_camera",
                live_stream_url="")
            panel = RecordingPanel()
            worker.panel = panel
            summary = worker.run_once()
            self.assertFalse(summary["camera_ok"])
            self.assertIsNone(worker.rtsp_source)
            self.assertIn("camera not found in Home Assistant",
                          panel.updates[-1]["camera_error"])

    def test_config_yaml_has_no_device_mapping(self):
        import yaml

        with open(os.path.join(os.path.dirname(__file__),
                               "..", "config.yaml"),
                  encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        # v1.12.0 (second review): no /dev/dri in the generic
        # manifest — a mandatory device mapping breaks
        # CPU-only hosts and defeats the CPU fallback. VA-API
        # is an explicit option for a compatible host.
        self.assertNotIn("devices", data)


# -- ha_api: list_camera_entities (the client method stays;
# nothing in the app calls it any more — no discovery)
# ---------------------------------------------------------------

class TestListCameraEntities(unittest.TestCase):
    def make_api(self, status, response_payload):
        api = HomeAssistantAPI(token="<redacted>")
        seen = {}

        def fake_request(method, path, payload=None):
            seen["method"] = method
            seen["path"] = path
            if isinstance(response_payload, bytes):
                body = response_payload
            elif response_payload is not None:
                body = json.dumps(response_payload).encode("utf-8")
            else:
                body = b""
            return status, body

        api._request = fake_request
        return api, seen

    def test_filters_sorts_and_dedupes(self):
        states = [
            {"entity_id": "camera.barn"},
            {"entity_id": "sensor.temperature"},
            {"entity_id": "camera.attic"},
            {"entity_id": "camera.barn"},
            {"entity_id": "light.kitchen"},
            {"state": "on"},
            "not-a-dict",
        ]
        api, seen = self.make_api(200, states)
        self.assertEqual(
            api.list_camera_entities(), ["camera.attic", "camera.barn"])
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["path"], "/core/api/states")

    def test_http_error_raises(self):
        api, _seen = self.make_api(500, None)
        with self.assertRaises(CameraError):
            api.list_camera_entities()

    def test_non_list_payload_raises(self):
        api, _seen = self.make_api(200, {"unexpected": True})
        with self.assertRaises(CameraError):
            api.list_camera_entities()

    def test_detector_mqtt_inventory_returns_ids_only_in_our_namespaces(self):
        api, seen = self.make_api(200, [
            {"entity_id": "binary_sensor.animal_detector_camera_old_bearded_dragon_present"},
            {"entity_id": "binary_sensor.bearded_dragon_detector_direct_rtsp_bearded_dragon_present"},
            {"entity_id": "sensor.bearded_dragon_detector_direct_rtsp_last_seen"},
            {"entity_id": "binary_sensor.someone_elses_sensor_present"},
            {"entity_id": "binary_sensor.animal_detector_camera_old_bearded_dragon_present"},
        ])
        self.assertEqual(api.list_detector_mqtt_entities(), [
            "binary_sensor.animal_detector_camera_old_bearded_dragon_present",
            "binary_sensor.bearded_dragon_detector_direct_rtsp_bearded_dragon_present",
        ])
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["path"], "/core/api/states")


class TestHaChainRestored(unittest.TestCase):
    """fetch_snapshot + open_camera_stream are BACK (v1.12.0).

    They were removed in v1.11.0 (RTSP-only) and restored for
    Home Assistant camera mode only: the methods exist on the
    client, but the Worker calls them only when source_mode
    is home_assistant_camera — never in RTSP mode, and never
    as a fallback between sources.
    """

    def test_fetch_snapshot_method_exists(self):
        self.assertTrue(hasattr(HomeAssistantAPI, "fetch_snapshot"))

    def test_open_camera_stream_method_exists(self):
        self.assertTrue(hasattr(HomeAssistantAPI, "open_camera_stream"))
