"""Motion toggle (v1.12.58): the Settings switch for the motion
fallback detector.

The switch (option ``motion_enabled``, default on) governs ONLY
the MotionDetector fallback — the backup detector that runs when
the AI model can't load. It never gates the AI's own picture
checks, and it does not touch the activity tracker's active/rest
split (that split is centre arithmetic on AI detection boxes,
not pixel motion).

Off + no runnable model = a new honest state, "unavailable":
make_detector returns the UnavailableDetector, and the Worker's
run_once gate on that mode mirrors the camera-failure path —
publish NOTHING (never a fake absence), tracker time counts as
unknown, panel shows the unavailable mode with no detections.

Everything runs on fakes — no network, no real camera, no live
Home Assistant. The fake onnxruntime stack mirrors
tests/test_review_coverage.py.
"""
import io
import json
import os
import sys
import tempfile
import types
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main  # noqa: E402
import webui  # noqa: E402
from activity import ActivityTracker  # noqa: E402
from config import DEFAULTS, load_config  # noqa: E402
from detector import (  # noqa: E402
    MotionDetector,
    UnavailableDetector,
    make_detector,
    model_provenance,
)
from mqtt_pub import MqttPublisher  # noqa: E402
from selfconfig import OPTION_KINDS, settings_fields  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402
from webui import PanelState  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")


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


# -- fake onnxruntime (mirrors test_review_coverage.py) ----------

class _FakeMeta:
    def __init__(self, names=None):
        self.custom_metadata_map = (
            {"names": names} if names is not None else {})


class _FakeInput:
    name = "input"
    shape = [1, 3, 640, 640]


class _FakeOutput:
    def __init__(self, n_classes=2):
        self.shape = [1, 4 + n_classes, 8400]


class _FakeSession:
    """An onnxruntime session stand-in: 2 classes, CPU only."""

    def __init__(self, path, providers=None, fail_run=False,
                 meta_names=None, n_classes=2):
        self.path = path
        self.providers = list(providers or ["CPUExecutionProvider"])
        self._fail_run = fail_run
        self._meta_names = meta_names
        self._n_classes = n_classes
        self.runs = 0

    def get_providers(self):
        return list(self.providers)

    def get_inputs(self):
        return [_FakeInput()]

    def get_outputs(self):
        return [_FakeOutput(self._n_classes)]

    def get_modelmeta(self):
        return _FakeMeta(self._meta_names)

    def run(self, outputs, feeds):
        self.runs += 1
        if self._fail_run:
            raise RuntimeError("simulated provider failure")
        return [np.zeros((1, 4 + self._n_classes, 8400),
                         dtype=np.float32)]


def _install_fake_ort(**session_kwargs):
    """Install a fake onnxruntime module; returns a remover."""
    module = types.ModuleType("onnxruntime")

    def _factory(path, providers=None):
        return _FakeSession(path, providers=providers,
                            **session_kwargs)

    module.InferenceSession = _factory
    previous = sys.modules.get("onnxruntime")
    sys.modules["onnxruntime"] = module

    def remove():
        if previous is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = previous

    return remove


def _write_model(tmp):
    path = os.path.join(tmp, "model.onnx")
    with open(path, "wb") as fh:
        fh.write(b"fake-onnx-bytes")
    return path


def _write_labelmap(tmp, content):
    path = os.path.join(tmp, "labels.txt")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(content)
    return path


# -- config wiring -------------------------------------------------

class TestMotionToggleConfig(unittest.TestCase):
    def test_shipped_default_is_on(self):
        import yaml
        with open(os.path.join(ROOT, "config.yaml"),
                  encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        self.assertIs(doc["options"]["motion_enabled"], True)
        self.assertEqual(doc["schema"]["motion_enabled"], "bool")

    def test_option_wiring(self):
        self.assertIs(DEFAULTS["motion_enabled"], True)
        self.assertEqual(OPTION_KINDS["motion_enabled"], "bool")
        fields = {f["key"]: f["kind"] for f in settings_fields()}
        self.assertEqual(fields["motion_enabled"], "bool")

    def test_load_config_defaults_on(self):
        self.assertIs(load_with({})["motion_enabled"], True)

    def test_load_config_explicit_off_and_on(self):
        self.assertIs(
            load_with({"motion_enabled": False})["motion_enabled"],
            False)
        self.assertIs(
            load_with({"motion_enabled": True})["motion_enabled"],
            True)


# -- make_detector ---------------------------------------------------

class TestMakeDetectorMotionToggle(unittest.TestCase):
    def test_absent_key_keeps_motion_fallback(self):
        det, mode = make_detector({})
        self.assertEqual(mode, "motion")
        self.assertIsInstance(det, MotionDetector)

    def test_on_missing_model_falls_back_to_motion(self):
        det, mode = make_detector({
            "motion_enabled": True,
            "model_path": "/nonexistent/model.onnx"})
        self.assertEqual(mode, "motion (model unavailable)")
        self.assertIsInstance(det, MotionDetector)

    def test_off_no_model_is_unavailable(self):
        det, mode = make_detector({"motion_enabled": False})
        self.assertEqual(mode, "unavailable")
        self.assertIsInstance(det, UnavailableDetector)
        self.assertNotIsInstance(det, MotionDetector)
        self.assertEqual(det.mode, "unavailable")
        self.assertTrue(det.model_error.endswith("— motion is off"))
        self.assertEqual(det.detect(None), [])

    def test_off_missing_model_keeps_the_real_reason(self):
        det, mode = make_detector({
            "motion_enabled": False,
            "model_path": "/nonexistent/model.onnx"})
        self.assertEqual(mode, "unavailable")
        self.assertIn("model file not found", det.model_error)
        self.assertIn("— motion is off", det.model_error)

    def test_off_corrupt_model_is_unavailable(self):
        # Real runtime, garbage bytes: the load fails with
        # DetectorUnavailable inside make_detector, and with
        # motion off that becomes the unavailable state — never
        # motion, never a raw exception escaping.
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            det, mode = make_detector({
                "motion_enabled": False, "model_path": model})
            self.assertEqual(mode, "unavailable")
            self.assertIn("— motion is off", det.model_error)

    def test_off_provenance_is_not_mislabelled_motion(self):
        det, _mode = make_detector({"motion_enabled": False})
        prov = model_provenance(det, {"motion_enabled": False})
        self.assertEqual(prov["engine"], "unavailable")
        self.assertNotEqual(prov["classes"], ["motion"])
        self.assertIn("— motion is off", prov["model_error"])
        self.assertEqual(det.provenance["engine"], "unavailable")

    def test_off_carries_labelmap_class_names(self):
        with tempfile.TemporaryDirectory() as tmp:
            labelmap = _write_labelmap(
                tmp, "0 bearded_dragon\n1 heating_lamp\n")
            det, mode = make_detector({
                "motion_enabled": False,
                "labelmap_path": labelmap})
            self.assertEqual(mode, "unavailable")
            self.assertEqual(
                det.class_names, ("bearded_dragon", "heating_lamp"))

    def test_off_with_working_model_still_runs_the_model(self):
        # The switch governs the fallback only: with a loadable
        # model, off changes nothing — the model runs.
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            labelmap = _write_labelmap(
                tmp, "0 bearded_dragon\n1 heating_lamp\n")
            remove = _install_fake_ort()
            try:
                det, mode = make_detector({
                    "motion_enabled": False,
                    "model_path": model,
                    "labelmap_path": labelmap})
            finally:
                remove()
            self.assertEqual(mode, "model")
            self.assertEqual(det.mode, "model")


# -- Worker gate (mirrors tests/test_check_now.py harness) ----------

SETTINGS = {"host": "core-mosquitto", "port": 1883,
            "username": "addons", "password": "secret",
            "use_tls": False}
CFG = {"camera_entity": "camera.terrarium",
       "confidence_threshold": 0.45, "uncertainty_low": 0.20,
       "analysis_width": 640, "scan_interval": 3,
       "heartbeat_interval": 60}


def _jpeg():
    buf = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeHA:
    def notify(self, service, title, message):
        pass


class FakeRtspSource:
    source_kind = "rtsp"

    def __init__(self, frame="ok"):
        self.frame = _jpeg() if frame == "ok" else None
        self._seq = 0

    def latest(self):
        if self.frame is None:
            return None, self._seq
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return self.frame is not None

    def failed(self):
        return self.frame is None

    def acquire(self):
        return True

    def release(self):
        pass

    def poll_audio(self):
        return []

    def start(self):
        return True

    def stop(self):
        pass


class FakeClient:
    def __init__(self):
        self.published = []

    def username_pw_set(self, *a, **k):
        pass

    def will_set(self, *a, **k):
        pass

    def tls_set(self, *a, **k):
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


class MotionStub:
    mode = "motion"
    class_names = ()

    def detect(self, frame):
        return []


def _worker(tmp, det, classes, tracker=None):
    client = FakeClient()
    pub = MqttPublisher(SETTINGS, "camera.terrarium", classes,
                        client=client)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    collector = UncertainFrameCollector(
        os.path.join(tmp, "uncertain"), 10)
    cfg = dict(CFG, snapshot_dir=os.path.join(tmp, "snapshots"),
               live_stream_url="rtsp://x:secretpass@192.0.2.42:554/s",
               audio_enabled=False, audio_threshold=0.08)
    worker = worker_main.Worker(cfg, FakeHA(), det, pub, collector,
                                tracker=tracker,
                                rtsp_source=FakeRtspSource())
    client.published.clear()
    return worker, client, pub


class TestWorkerUnavailableGate(unittest.TestCase):
    def test_unavailable_publishes_nothing(self):
        # The core guarantee: detector unavailable (motion off,
        # no model) must never become a published absence. The
        # camera fetched a frame fine — only detection is down.
        with tempfile.TemporaryDirectory() as tmp:
            det, mode = make_detector({"motion_enabled": False})
            self.assertEqual(mode, "unavailable")
            worker, client, pub = _worker(tmp, det, ["class_0"])
            summary = worker.run_once()
            self.assertTrue(summary["camera_ok"])
            self.assertIs(summary["detector_ok"], False)
            self.assertEqual(summary["present"], {})
            state_topics = {pub.state_topic(c)
                            for c in ("class_0", "bearded_dragon",
                                      "motion")}
            published_topics = {t for t, _p, _r in client.published}
            self.assertEqual(published_topics & state_topics, set())

    def test_motion_fallback_does_publish(self):
        # Control: the same harness with the motion fallback DOES
        # publish (an OFF for "motion"), so the silence above is
        # the gate's doing, not a broken harness.
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, pub = _worker(
                tmp, MotionStub(), ["motion"])
            summary = worker.run_once()
            self.assertNotIn("detector_ok", summary)
            state_topics = {t for t, _p, _r in client.published
                            if t == pub.state_topic("motion")}
            self.assertTrue(state_topics)

    def test_unavailable_tracker_time_is_unknown(self):
        with tempfile.TemporaryDirectory() as tmp:
            det, _mode = make_detector({"motion_enabled": False})
            tracker = ActivityTracker(
                dict(CFG), db_path=os.path.join(tmp, "activity.db"))
            self.addCleanup(tracker.close)
            worker, _client, _pub = _worker(
                tmp, det, ["class_0"], tracker=tracker)
            worker.run_once()
            worker.run_once()
            cls = worker.classes[0]
            snap = tracker.today_snapshot(cls)
            self.assertEqual(snap["current_zone"], "unknown")
            self.assertIsNone(snap["first_seen"])
            self.assertEqual(snap["basking_minutes"], 0.0)

    def test_check_now_unavailable_wording(self):
        with tempfile.TemporaryDirectory() as tmp:
            det, _mode = make_detector({"motion_enabled": False})
            worker, _client, _pub = _worker(tmp, det, ["class_0"])
            r = worker.check_now()
            self.assertFalse(r["ok"])
            self.assertEqual(r["reason"], "model_not_loaded")
            self.assertIn("motion is off", r["message"])
            self.assertNotIn("motion-only", r["message"])

    def test_check_now_motion_wording_unchanged(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client, _pub = _worker(
                tmp, MotionStub(), ["motion"])
            r = worker.check_now()
            self.assertEqual(r["reason"], "model_not_loaded")
            self.assertIn("motion-only mode", r["message"])


# -- Settings form ---------------------------------------------------

class TestSettingsFormMotionToggle(unittest.TestCase):
    def _state(self, tmp, mode="motion", settings=None):
        snaps = os.path.join(tmp, "snapshots")
        uncertain = os.path.join(tmp, "uncertain")
        os.makedirs(snaps)
        os.makedirs(uncertain)
        return PanelState("camera.terrarium", mode, snaps, uncertain,
                          settings=settings or {},
                          settings_fields=settings_fields())

    def test_checkbox_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._state(tmp)
            submitted, error = state.parse_settings_form(
                {"motion_enabled": "true"}, only={"motion_enabled"})
            self.assertIsNone(error)
            self.assertIs(submitted["motion_enabled"], True)
            # An unchecked checkbox submits nothing — and for a
            # RENDERED bool field that must parse as False.
            submitted, error = state.parse_settings_form(
                {}, only={"motion_enabled"})
            self.assertIsNone(error)
            self.assertIs(submitted["motion_enabled"], False)

    def test_page_has_motion_group_label_and_hint(self):
        page = webui._PAGE_HTML
        self.assertIn('"Motion", keys: ["motion_enabled"]', page)
        self.assertIn('"Motion detection"', page)
        self.assertIn("The backup detector that runs when", page)
        self.assertIn("instead of falling back to motion", page)

    def test_status_exposes_switch_and_third_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._state(
                tmp, mode="unavailable",
                settings={"motion_enabled": False})
            ai = state.status()["ai_status"]
            self.assertEqual(ai["mode"], "unavailable")
            self.assertIs(ai["ai_on"], False)
            self.assertIs(ai["motion_enabled"], False)


if __name__ == "__main__":
    unittest.main()
