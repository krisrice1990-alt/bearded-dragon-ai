"""Dual-model support (v1.12.76): HOME + INTERNET slots.

The home model (the owner's Teach/Learn model) keeps every
behaviour it has today. A second, internet-trained,
dragon-only model can run on the SAME still right after it:
sequential, never overlapping. A solid find from EITHER
model counts as detected (union); zone/activity attribution
prefers the home model's box; per-model checks ride the
panel status so the Live overlay draws both boxes with
their sources. The switches gate inference only.

Runtime tests reuse the Worker harness style of
test_camera_health.py (stubbed sources/detectors, real
MqttPublisher on a fake client, recording panel/tracker).
"""
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import main as worker_main  # noqa: E402
import config as app_config  # noqa: E402
import selfconfig  # noqa: E402
from detector import (  # noqa: E402
    Detection, internet_model_installed, make_internet_detector)
from mqtt_pub import MqttPublisher  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402
from webui import PanelState, _PAGE_HTML  # noqa: E402

SETTINGS = {
    "host": "core-mosquitto", "port": 1883, "username": "addons",
    "password": "secret", "use_tls": False,
}

APP_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "app"))
VARIANT_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), ".."))


def jpeg_of(rgb) -> bytes:
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (64, 48), rgb).save(buf, format="JPEG")
    return buf.getvalue()


JPEG_A = jpeg_of((90, 90, 90))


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


class FakeHA:
    def get_state(self, entity_id):
        return {"state": "31.5", "attributes": {}}

    def notify(self, service, title, message):
        pass


class FakeRtspSource:
    source_kind = "rtsp"

    def __init__(self, frame=None):
        self.frame = frame if frame is not None else JPEG_A
        self.status = "listening"
        self.audio_status = "off"
        self.last_rms = None
        self.last_spike_at = None
        self.last_error = None
        self._seq = 0

    def latest(self):
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return self.frame is not None

    def failed(self):
        return False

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


class ScriptedDetector:
    """A detector returning preset finds; records the order
    it was called in and a fingerprint of the exact frame
    array it was handed (same-still proof)."""

    def __init__(self, name, dets, order, mode="model"):
        self.name = name
        self.mode = mode
        self.class_names = ("bearded_dragon",)
        self._dets = dets
        self._order = order
        self.frames = []

    def detect(self, frame):
        self._order.append(self.name)
        self.frames.append(
            hashlib.sha256(frame.tobytes()).hexdigest())
        return list(self._dets)


class RecordingPanel:
    def __init__(self):
        self.updates = []
        self.events = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        self.events.append((kind, cls, at, snapshot))


class RecordingTracker:
    def __init__(self):
        self.centers = []

    def observe(self, when, cls, center, camera_ok=True,
                confidence=None):
        self.centers.append((cls, center))
        return []

    def close(self):
        pass

    def __getattr__(self, name):
        # Any other tracker surface the cycle touches
        # (activity publishing and friends) is inert here;
        # only observe() is under test.
        return lambda *a, **k: {}


def worker_config(tmp, **overrides):
    cfg = {
        "camera_entity": "camera.terrarium",
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 64,
        "scan_interval": 10,
        "heartbeat_interval": 60,
        "snapshot_dir": os.path.join(tmp, "snapshots"),
        "export_dir": os.path.join(tmp, "exports"),
        "backup_dir": os.path.join(tmp, "backups"),
        "basking_zone": [0.55, 0.05, 0.95, 0.45],
        "hide_zone": [0.02, 0.55, 0.3, 0.95],
        "basking_settle_seconds": 0,
        "hide_timeout_minutes": 30,
        "moving_motion_threshold": 0.02,
        "activity_gap_seconds": 300,
        "frozen_frame_seconds": 600,
        "live_stream_url":
            "rtsp://testcam:secretpass@192.0.2.42:554/stream2",
        "audio_enabled": False,
        "audio_threshold": 0.08,
    }
    cfg.update(overrides)
    return cfg


HOME_DET = Detection("bearded_dragon", 0.80, 0.10, 0.10, 0.30, 0.30)
NET_DET = Detection("bearded_dragon", 0.95, 0.60, 0.55, 0.80, 0.85)


class DualWorkerCase(unittest.TestCase):
    def make_worker(self, tmp, home_dets, net_dets=None, order=None,
                    home_mode="model", tracker=None, **cfg_over):
        client = FakeClient()
        pub = MqttPublisher(
            SETTINGS, "camera.terrarium", ["bearded_dragon"],
            client=client, activity_enabled=False)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        collector = UncertainFrameCollector(
            os.path.join(tmp, "unc"), 10)
        order = order if order is not None else []
        home = ScriptedDetector("home", home_dets, order, mode=home_mode)
        internet = None
        if net_dets is not None:
            internet = ScriptedDetector("internet", net_dets, order)
        cfg = worker_config(tmp, **cfg_over)
        worker = worker_main.Worker(
            cfg, FakeHA(), home, pub, collector,
            tracker=tracker, panel=RecordingPanel(),
            rtsp_source=FakeRtspSource(),
            internet_detector=internet)
        client.published.clear()
        return worker, client, home, internet

    def last_checks(self, worker):
        for upd in reversed(worker.panel.updates):
            if upd.get("model_checks"):
                return upd["model_checks"]
        return None


class TestDualRuntime(DualWorkerCase):
    def test_same_still_and_home_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            order = []
            worker, client, home, net = self.make_worker(
                tmp, [HOME_DET], [NET_DET], order=order)
            worker.run_once()
            self.assertEqual(order, ["home", "internet"])
            self.assertEqual(len(home.frames), 1)
            self.assertEqual(home.frames, net.frames,
                             "both models must see the identical frame")

    def test_union_internet_only_find_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, home, net = self.make_worker(tmp, [], [NET_DET])
            summary = worker.run_once()
            self.assertTrue(summary["present"]["bearded_dragon"])
            checks = self.last_checks(worker)
            self.assertEqual(checks["home"]["state"], "none")
            self.assertEqual(checks["internet"]["state"], "found")
            self.assertEqual(checks["internet"]["box"],
                             [0.60, 0.55, 0.80, 0.85])
            self.assertIsNotNone(checks["internet"]["ms"])
            det_lists = [u.get("detections") for u in worker.panel.updates
                         if u.get("detections")]
            self.assertTrue(det_lists and
                            det_lists[-1][0]["box"] ==
                            [0.60, 0.55, 0.80, 0.85])

    def test_home_preferred_for_zone_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            tracker = RecordingTracker()
            worker, client, home, net = self.make_worker(
                tmp, [HOME_DET], [NET_DET], tracker=tracker)
            worker.run_once()
            centres = [c for cls, c in tracker.centers
                       if cls == "bearded_dragon" and c is not None]
            self.assertTrue(centres)
            self.assertEqual(centres[-1], HOME_DET.center)

    def test_internet_fallback_attribution(self):
        with tempfile.TemporaryDirectory() as tmp:
            tracker = RecordingTracker()
            worker, client, home, net = self.make_worker(
                tmp, [], [NET_DET], tracker=tracker)
            worker.run_once()
            centres = [c for cls, c in tracker.centers
                       if cls == "bearded_dragon" and c is not None]
            self.assertTrue(centres)
            self.assertEqual(centres[-1], NET_DET.center)

    def test_internet_off_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, home, net = self.make_worker(
                tmp, [HOME_DET], None, use_internet_model=False)
            worker.run_once()
            checks = self.last_checks(worker)
            self.assertFalse(checks["internet"]["active"])
            self.assertEqual(checks["internet"]["state"], "off")
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, home, net = self.make_worker(
                tmp, [HOME_DET], None, use_internet_model=True)
            worker.run_once()
            checks = self.last_checks(worker)
            self.assertEqual(checks["internet"]["state"], "unavailable")

    def test_both_off_publishes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, home, net = self.make_worker(
                tmp, [], None, home_mode="unavailable",
                use_home_model=False, use_internet_model=False,
                motion_enabled=False)
            summary = worker.run_once()
            self.assertFalse(summary["detector_ok"])
            self.assertEqual(worker._published, {},
                             "no presence may be published with no model")

    def test_unavailable_home_with_internet_still_detects(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, home, net = self.make_worker(
                tmp, [], [NET_DET], home_mode="unavailable",
                use_home_model=False, use_internet_model=True,
                motion_enabled=False)
            summary = worker.run_once()
            self.assertTrue(summary["present"]["bearded_dragon"])
            checks = self.last_checks(worker)
            self.assertEqual(checks["home"]["state"], "off")
            self.assertEqual(checks["internet"]["state"], "found")

    def test_model_check_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client, home, net = self.make_worker(tmp, [], [NET_DET])
            low_det = Detection("bearded_dragon", 0.30, 0.1, 0.1, 0.2, 0.2)
            e = worker._model_check(
                [low_det], active=True, enabled=True, ms=12.5,
                reused=False)
            self.assertEqual(e["state"], "maybe")
            self.assertEqual(e["ms"], 12.5)
            e = worker._model_check(
                [], active=True, enabled=True, ms=3.0, reused=False)
            self.assertEqual(e["state"], "none")
            e = worker._model_check(
                [], active=False, enabled=True, ms=None, reused=False)
            self.assertEqual(e["state"], "unavailable")
            e = worker._model_check(
                [], active=False, enabled=False, ms=None, reused=False)
            self.assertEqual(e["state"], "off")


class TestInternetSlot(unittest.TestCase):
    def test_installed_flag(self):
        self.assertFalse(internet_model_installed({}))
        self.assertFalse(internet_model_installed(
            {"internet_model_path": "/nonexistent/x.onnx"}))
        model = os.path.join(APP_DIR, "yolox_nano.onnx")
        self.assertTrue(internet_model_installed(
            {"internet_model_path": model}))

    def test_make_detector_empty_and_missing(self):
        det, err = make_internet_detector({})
        self.assertIsNone(det)
        self.assertIsNone(err)
        det, err = make_internet_detector(
            {"internet_model_path": "/nonexistent/x.onnx"})
        self.assertIsNone(det)
        self.assertIn("not installed", err)

    def test_wrong_sha_is_refused(self):
        # The SHA gate runs before any inference library is
        # touched, so this half needs no onnxruntime.
        model = os.path.join(APP_DIR, "yolox_nano.onnx")
        if not os.path.isfile(model):
            self.skipTest("bundled fixture model absent")
        det, err = make_internet_detector({
            "internet_model_path": model,
            "internet_model_sha256": "0" * 64})
        self.assertIsNone(det)
        self.assertTrue(err, "a wrong SHA must refuse the model")

    def test_correct_sha_loads(self):
        model = os.path.join(APP_DIR, "yolox_nano.onnx")
        if not os.path.isfile(model):
            self.skipTest("bundled fixture model absent")
        try:
            import onnxruntime  # noqa: F401
        except ImportError:
            self.skipTest("onnxruntime absent in this environment")
        with open(model, "rb") as fh:
            sha = hashlib.sha256(fh.read()).hexdigest()
        det, err = make_internet_detector({
            "internet_model_path": model,
            "internet_model_sha256": sha,
            "uncertainty_low": 0.20, "confidence_threshold": 0.45})
        self.assertIsNone(err)
        self.assertIsNotNone(det)


class TestDualPlumbing(unittest.TestCase):
    def test_defaults_and_kinds(self):
        self.assertIs(app_config.DEFAULTS["use_home_model"], True)
        self.assertIs(app_config.DEFAULTS["use_internet_model"], False)
        self.assertEqual(app_config.DEFAULTS["internet_model_path"], "")
        self.assertEqual(selfconfig.OPTION_KINDS["use_home_model"], "bool")
        self.assertEqual(
            selfconfig.OPTION_KINDS["use_internet_model"], "bool")
        self.assertEqual(
            selfconfig.OPTION_KINDS["internet_model_path"], "str")

    def test_config_yaml(self):
        import yaml
        with open(os.path.join(VARIANT_DIR, "config.yaml"),
                  encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        self.assertIs(doc["options"]["use_home_model"], True)
        self.assertIs(doc["options"]["use_internet_model"], False)
        self.assertEqual(doc["schema"]["use_internet_model"], "bool")
        self.assertEqual(doc["schema"]["internet_model_path"], "str")

    def test_panel_status_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = os.path.join(tmp, "net.onnx")
            with open(model, "wb") as fh:
                fh.write(b"fake")
            state = PanelState(
                "camera.terrarium", "model",
                os.path.join(tmp, "snaps"), os.path.join(tmp, "unc"),
                settings={"internet_model_path": model})
            self.assertTrue(state.status()["internet_model_installed"])
            checks = {"home": {"state": "found"},
                      "internet": {"state": "none"}}
            state.update(model_checks=checks)
            self.assertEqual(state.status()["model_checks"], checks)
            state2 = PanelState(
                "camera.terrarium", "model",
                os.path.join(tmp, "snaps"), os.path.join(tmp, "unc"),
                settings={})
            self.assertFalse(state2.status()["internet_model_installed"])

    def test_page_labels_hints_and_group(self):
        # The compatibility controls still exist in the source, but normal
        # Settings shows one active-model summary instead of presenting two
        # model switches as competing choices.
        self.assertIn("Use my photos model", _PAGE_HTML)
        self.assertIn("Use internet photos model", _PAGE_HTML)
        self.assertIn("Not installed yet", _PAGE_HTML)
        group = [ln for ln in _PAGE_HTML.splitlines()
                 if '"AI model"' in ln and "keys" in ln]
        self.assertTrue(group and "keys: []" in group[0])
        self.assertIn("modelSettingsSummaryHtml", _PAGE_HTML)


# ---------------------------------------------------------------------------
# Panel JS: per-model overlay + no-model banner
# ---------------------------------------------------------------------------

def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
const start = script.indexOf("function detName");
const end = script.indexOf("// Hero chips", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let registry = {};
function makeEl(id) {
  const el = {id: id || "", className: "", style: {}, children: [],
    textContent: "", hidden: true, dataset: {}, clientWidth: 0,
    offsetWidth: 0, offsetLeft: 0,
    appendChild: function(c) { this.children.push(c); },
    querySelectorAll: function() { return []; }};
  Object.defineProperty(el, "innerHTML", {
    get: function() { return ""; },
    set: function(v) { if (v === "") this.children = []; }});
  return el;
}
registry["herooverlay"] = makeEl("herooverlay");
registry["herocaption"] = makeEl("herocaption");
registry["hero"] = makeEl("hero");
registry["nomodel"] = makeEl("nomodel");
global.$ = (id) => registry[id] || null;
global.document = {createElement: (tag) => makeEl(tag)};
global.esc = (s) => String(s);
eval(code);
function kids() {
  return $("herooverlay").children.map(c => ({
    cls: c.className,
    label: c.children.length ? c.children[0].textContent : ""}));
}
const FOUND_A = {active: true, enabled: true, state: "found",
  box: [0.1, 0.1, 0.3, 0.3], confidence: 0.9, label: "bearded_dragon"};
const FOUND_B = {active: true, enabled: true, state: "found",
  box: [0.6, 0.55, 0.8, 0.85], confidence: 0.8, label: "bearded_dragon"};
let out = {};
if (scenario === "dual") {
  renderHeroDetections({live: false, detections: [],
    frame_at: "F", detection_frame_at: "F", cage_objects: [],
    model_checks: {home: FOUND_A, internet: FOUND_B},
    settings: {pet_name: "Biscuit"}});
  out = {kids: kids()};
} else if (scenario === "dual-maybe") {
  const maybe = Object.assign({}, FOUND_A, {state: "maybe",
    confidence: 0.3});
  renderHeroDetections({live: false, detections: [],
    frame_at: "F", detection_frame_at: "F", cage_objects: [],
    model_checks: {home: maybe, internet: null},
    settings: {pet_name: "Biscuit"}});
  out = {kids: kids()};
} else if (scenario === "fallback") {
  renderHeroDetections({live: false,
    detections: [{label: "bearded_dragon", confidence: 0.9,
      box: [0.2, 0.2, 0.5, 0.6]}],
    frame_at: "F", detection_frame_at: "F", cage_objects: [],
    settings: {pet_name: "Biscuit"}});
  out = {kids: kids()};
} else if (scenario === "frame-mismatch") {
  renderHeroDetections({live: false, detections: [],
    frame_at: "NEWER", detection_frame_at: "F", cage_objects: [],
    model_checks: {home: FOUND_A, internet: FOUND_B},
    settings: {}});
  out = {kids: kids()};
} else if (scenario === "gate-off") {
  renderHeroDetections({live: false, detections: [],
    frame_at: "F", detection_frame_at: "F", cage_objects: [],
    model_checks: {home: FOUND_A, internet: FOUND_B},
    settings: {show_live_overlays: false}});
  out = {kids: kids()};
} else if (scenario === "banner") {
  renderNoModel({model_checks: {
      home: {active: false}, internet: {active: false}},
    ai_status: {mode: "motion", ai_on: false}});
  const shownWhenOff = !$("nomodel").hidden &&
    $("nomodel").textContent.indexOf("No AI model is watching") >= 0;
  renderNoModel({model_checks: {
      home: {active: false}, internet: {active: true}},
    ai_status: {mode: "motion", ai_on: false}});
  out = {shownWhenOff: shownWhenOff,
    hiddenWhenNetOn: $("nomodel").hidden};
} else { throw new Error("unknown scenario " + scenario); }
console.log(JSON.stringify(out));
"""


def _run(scenario):
    with tempfile.TemporaryDirectory() as td:
        script_path = os.path.join(td, "panel.js")
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(_script())
        driver_path = os.path.join(td, "driver.js")
        with open(driver_path, "w", encoding="utf-8") as fh:
            fh.write(_DRIVER)
        out = subprocess.run(
            ["node", driver_path, script_path, scenario],
            capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "EXTRACT-FAIL" not in out.stdout
    return json.loads(out.stdout.strip().splitlines()[-1])


class TestDualOverlayJs(unittest.TestCase):
    def test_both_boxes_drawn_with_sources(self):
        r = _run("dual")
        self.assertEqual(len(r["kids"]), 2)
        self.assertEqual(r["kids"][0]["cls"], "detbox")
        self.assertEqual(r["kids"][0]["label"],
                         "Biscuit · my photos · 90%")
        self.assertEqual(r["kids"][1]["cls"], "netbox")
        self.assertEqual(r["kids"][1]["label"],
                         "Biscuit · internet · 80%")

    def test_maybe_box_dashed_with_source(self):
        r = _run("dual-maybe")
        self.assertEqual(len(r["kids"]), 1)
        self.assertEqual(r["kids"][0]["cls"], "detbox unsure")
        self.assertIn("my photos — maybe · 30%", r["kids"][0]["label"])

    def test_no_checks_falls_back_to_combined_painter(self):
        r = _run("fallback")
        self.assertEqual(len(r["kids"]), 1)
        self.assertEqual(r["kids"][0]["cls"], "detbox")

    def test_stills_frame_pairing_honesty(self):
        r = _run("frame-mismatch")
        self.assertEqual(r["kids"], [])

    def test_overlay_switch_gates_model_boxes(self):
        r = _run("gate-off")
        self.assertEqual(r["kids"], [])

    def test_no_model_banner(self):
        r = _run("banner")
        self.assertTrue(r["shownWhenOff"])
        self.assertTrue(r["hiddenWhenNetOn"])


if __name__ == "__main__":
    unittest.main()
