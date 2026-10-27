"""Review's missing-tests list (v1.12.0, second half of the review).

The full review named tests that did not exist yet; this file
adds the ones that apply to this build. Everything runs on
fakes — no network, no real camera, no live Home Assistant,
no real GPU provider in this environment (so the probe-
succeeds case is NOT faked: only the fail/fallback path is
tested).

- direct RTSP frame reaches inference / one reader shared by
  panel and detector / direct failure = unavailable / direct
  never falls back to an arbitrary HA camera: already covered
  in tests/test_source_mode.py (TestRtspModeNoFallback);
- invalid/missing direct URL rejected before startup: invalid
  (non-RTSP) is rejected at config load; a blank URL is NOT
  a startup rejection — the add-on must still start so the
  panel works and the owner can paste the URL, so it waits
  (covered in test_source_mode.py);
- direct URL never in logs / diagnostics / reports / UI:
  covered here (TestUrlNeverLeaks);
- HA auto-detect removal: covered in test_source_mode.py
  (TestNoAutoDetect + TestStaleAutoWaits);
- explicit HA entity removal after startup: covered in
  test_source_mode.py (TestUpgradeMigration);
- snapshot age retention: covered in test_source_mode.py
  (TestSnapshotAgeRetention);
- model hash mismatch: covered in test_source_mode.py
  (TestModelProvenance);
- label-map / model-class mismatch: covered here;
- no-AVX CPU startup and inference: covered here (the
  Dockerfile's legacy-CPU rule + the cpuinfo probe);
- GPU provider probe fails and falls back accurately: covered
  here (probe failure -> motion fallback, never a GPU claim).
"""
import io
import json
import logging
import os
import sys
import tempfile
import types
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main  # noqa: E402
from camera_resolve import AUTO_REMOVED_MESSAGE  # noqa: E402
from config import DEFAULTS  # noqa: E402
from detector import (  # noqa: E402
    DetectorUnavailable,
    OnnxDetector,
    cpu_features,
    load_labelmap,
    load_labelmap_versioned,
    make_detector,
    model_provenance,
)
from diagnostics import run_checks  # noqa: E402
from main import panel_settings  # noqa: E402
from mqtt_pub import MqttPublisher  # noqa: E402
from rtsp_source import RtspSource  # noqa: E402
from selfconfig import settings_fields  # noqa: E402
from uncertain import UncertainFrameCollector  # noqa: E402
from webui import PanelState  # noqa: E402

RTSP_URL = "rtsp://spikecam:secretpass@192.168.1.42:554/stream2"
RTSP_HOST = "192.168.1.42"
ROOT = os.path.join(os.path.dirname(__file__), "..")


# -- fake onnxruntime -------------------------------------------------

class _FakeMeta:
    def __init__(self, names=None):
        self.custom_metadata_map = (
            {"names": names} if names is not None else {})


class _FakeInput:
    name = "input"
    shape = [1, 3, 640, 640]


class _FakeOutput:
    def __init__(self, n_classes=2):
        # YOLOv8 output: (1, 4 + nc, N)
        self.shape = [1, 4 + n_classes, 8400]


class _FakeSession:
    """An onnxruntime session stand-in: 2 classes, CPU only."""

    def __init__(self, path, providers=None, fail_run=False,
                 meta_names=None, n_classes=2):
        self.path = path
        self.providers = list(
            providers or ["CPUExecutionProvider"])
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


def _block_ort():
    """Simulate onnxruntime being absent; returns a remover.

    A ``None`` entry in sys.modules makes ``import onnxruntime``
    raise ImportError, whatever the ambient environment has
    installed — the absence is simulated, never assumed.
    """
    previous = sys.modules.get("onnxruntime")
    sys.modules["onnxruntime"] = None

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


# -- label map: version + class-count mismatch ------------------------

class TestLabelmapVersionAndMismatch(unittest.TestCase):
    def test_version_header_parsed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_labelmap(
                tmp, "# version: 1\n0 bearded_dragon\n1 heating_lamp\n")
            names, version = load_labelmap_versioned(path)
            self.assertEqual(names, ("bearded_dragon", "heating_lamp"))
            self.assertEqual(version, 1)

    def test_no_version_header_is_not_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_labelmap(tmp, "0 bearded_dragon\n1 heating_lamp\n")
            _names, version = load_labelmap_versioned(path)
            self.assertIsNone(version)

    def test_shipped_labelmap_is_version_1(self):
        # The label map the downloader writes (model_download.py)
        # is versioned — the provenance can name its version.
        sys.path.insert(0, os.path.join(ROOT, "app"))
        from model_download import LABELMAP_CONTENT
        with tempfile.TemporaryDirectory() as tmp:
            path = _write_labelmap(tmp, LABELMAP_CONTENT)
            names, version = load_labelmap_versioned(path)
            self.assertEqual(version, 1)
            self.assertEqual(names, ("bearded_dragon", "heating_lamp"))

    def test_labelmap_count_mismatch_fails_at_load(self):
        # 3 names for a 2-class model: class names would be
        # shifted, so the load fails visibly instead of
        # silently running with wrong names.
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            remove = _install_fake_ort()
            try:
                with self.assertRaises(DetectorUnavailable) as ctx:
                    OnnxDetector(
                        model, class_names=("a", "b", "c"))
                self.assertIn("label map has 3 classes", str(ctx.exception))
                self.assertIn("model has 2", str(ctx.exception))
            finally:
                remove()

    def test_labelmap_count_match_loads(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            remove = _install_fake_ort()
            try:
                det = OnnxDetector(
                    model, class_names=("bearded_dragon", "heating_lamp"))
                self.assertEqual(
                    det.class_names,
                    ("bearded_dragon", "heating_lamp"))
                self.assertTrue(det.provider_probed)
            finally:
                remove()

    def test_metadata_names_mismatch_fails_at_load(self):
        # Names embedded in the ONNX metadata are checked the
        # same way: 3 metadata names for a 2-class model.
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            remove = _install_fake_ort(
                meta_names="{0: 'a', 1: 'b', 2: 'c'}")
            try:
                with self.assertRaises(DetectorUnavailable) as ctx:
                    OnnxDetector(model)
                self.assertIn("label map has 3 classes", str(ctx.exception))
            finally:
                remove()

    def test_mismatch_falls_back_to_motion_and_records_it(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            labelmap = _write_labelmap(
                tmp, "0 a\n1 b\n2 c\n")
            remove = _install_fake_ort()
            try:
                det, mode = make_detector({
                    **DEFAULTS,
                    "model_path": model,
                    "labelmap_path": labelmap,
                })
                self.assertTrue(mode.startswith("motion"))
                self.assertIn("label map has 3 classes",
                              det.provenance["model_error"])
                self.assertEqual(det.provenance["engine"], "motion")
            finally:
                remove()


# -- provider probe ---------------------------------------------------

class TestProviderProbe(unittest.TestCase):
    def test_probe_runs_a_real_inference_at_load(self):
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            remove = _install_fake_ort()
            try:
                det = OnnxDetector(model)
                # The probe is a real session.run call, not just
                # session creation.
                self.assertEqual(det.provider_probed, True)
                self.assertEqual(
                    det.inference_provider, ["CPUExecutionProvider"])
            finally:
                remove()

    def test_probe_failure_falls_back_and_records_it(self):
        # The provider exists but cannot execute: the load
        # fails, the detector falls back to motion, and the
        # reason is recorded — never a silent downgrade and
        # never a GPU claim.
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            remove = _install_fake_ort(fail_run=True)
            try:
                det, mode = make_detector({
                    **DEFAULTS, "model_path": model})
                self.assertTrue(mode.startswith("motion"))
                self.assertIn("probe failed",
                              det.provenance["model_error"])
                self.assertIsNone(det.provenance["provider"])
                self.assertEqual(det.provenance["engine"], "motion")
            finally:
                remove()

    def test_no_onnxruntime_is_motion_never_gpu(self):
        # onnxruntime absent: the model cannot load, detection
        # is motion, and nothing anywhere claims a GPU provider.
        # The absence is simulated with a sys.modules block —
        # the ambient environment may well have onnxruntime
        # installed, and the guarantee must hold either way.
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            remove = _block_ort()
            try:
                det, mode = make_detector({
                    **DEFAULTS, "model_path": model})
            finally:
                remove()
            self.assertTrue(mode.startswith("motion"))
            self.assertIsNone(det.provenance["provider"])
            checks = run_checks({
                "model_loaded": False,
                "model_provenance": det.provenance,
            })
            by_id = {c["id"]: c for c in checks}
            self.assertEqual(by_id["model"]["status"], "fail")
            self.assertIn("motion only", by_id["model"]["detail"])
            self.assertNotIn("GPU", by_id["model"]["detail"])

    def test_corrupt_model_file_falls_back_to_motion(self):
        # Regression (v1.12.54): a model file that exists but is
        # garbage bytes, with the REAL runtime in play (no fake,
        # no block). Session creation used to raise the runtime's
        # raw InvalidProtobuf straight out of make_detector; it
        # must degrade to the motion fallback with the reason
        # recorded, exactly like a missing model. (In an
        # environment with no onnxruntime at all, the same
        # assertions hold via the import-failure path.)
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            det, mode = make_detector({
                **DEFAULTS, "model_path": model})
            self.assertTrue(mode.startswith("motion"))
            self.assertEqual(det.provenance["engine"], "motion")
            self.assertIsNone(det.provenance["provider"])
            self.assertTrue(det.provenance["model_error"])

    def test_provenance_records_what_is_not_recorded(self):
        # Dataset revision and validation metrics do not exist
        # in this codebase — the provenance says so (None)
        # instead of inventing them.
        with tempfile.TemporaryDirectory() as tmp:
            model = _write_model(tmp)
            remove = _install_fake_ort()
            try:
                det = OnnxDetector(model)
                prov = model_provenance(det, {
                    **DEFAULTS, "model_path": model})
                self.assertIsNone(prov["dataset_revision"])
                self.assertIsNone(prov["validation_metrics"])
                self.assertIsNone(prov["model_version"])
            finally:
                remove()


# -- no-AVX CPU -------------------------------------------------------

class TestNoAvxCpu(unittest.TestCase):
    def test_cpu_features_reads_flags(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".txt", delete=False) as fh:
            fh.write("processor\t: 0\n"
                     "flags\t\t: fpu vme sse sse2 ssse3 sse4_1\n")
            path = fh.name
        try:
            feats = cpu_features(path)
            self.assertFalse(feats["avx"])
            self.assertFalse(feats["avx2"])
        finally:
            os.unlink(path)

    def test_cpu_features_sees_avx2(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".txt", delete=False) as fh:
            fh.write("flags\t\t: fpu avx avx2 sse4_1\n")
            path = fh.name
        try:
            feats = cpu_features(path)
            self.assertTrue(feats["avx"])
            self.assertTrue(feats["avx2"])
        finally:
            os.unlink(path)

    def test_cpu_features_missing_file_is_not_guessed(self):
        feats = cpu_features("/nonexistent/cpuinfo")
        self.assertFalse(feats["avx"])
        self.assertFalse(feats["avx2"])

    def test_dockerfile_picks_legacy_runtime_without_avx2(self):
        # Felisha's E7500 has no AVX2: the image is built on
        # the host itself, so the Dockerfile checks the build
        # host's cpuinfo and installs the legacy pins
        # (onnxruntime 1.17.3 + numpy 1.26.4, QEMU-verified
        # down to the SSE3 baseline) instead of the AVX2
        # pins. This is the mechanism that makes no-AVX
        # startup work — tested here as a file rule, because
        # this VM cannot run a no-AVX CPU.
        with open(os.path.join(ROOT, "Dockerfile"),
                  encoding="utf-8") as fh:
            dockerfile = fh.read()
        self.assertIn("avx2", dockerfile)
        self.assertIn("requirements-legacy-cpu.txt", dockerfile)
        with open(os.path.join(ROOT, "requirements-legacy-cpu.txt"),
                  encoding="utf-8") as fh:
            legacy = fh.read()
        self.assertIn("onnxruntime==1.17.3", legacy)
        self.assertIn("numpy==1.26.4", legacy)

    def test_no_avx_host_is_reported_in_diagnostics(self):
        checks = run_checks({
            "model_loaded": True,
            "model_sha_matches": True,
            "cpu_avx2": False,
            "model_provenance": {
                "engine": "onnx",
                "provider": "CPUExecutionProvider",
                "provider_probed": True,
                "sha_verified": True,
            },
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["model"]["status"], "ok")
        self.assertIn("Legacy-CPU runtime", by_id["model"]["detail"])
        self.assertIn("CPU (ONNX Runtime)", by_id["model"]["detail"])


# -- RTSP reconnects --------------------------------------------------

class TestReconnectCounter(unittest.TestCase):
    def test_reconnect_counted_and_frame_arrives(self):
        import io
        import time

        jpeg = b"\xff\xd8fake-frame\xff\xd9"
        spawns = []

        class FakeProc:
            def __init__(self, video=b"", alive=False):
                self.stdout = io.BytesIO(video)
                self.stderr = io.BytesIO(b"")
                self._video = video
                self._alive = alive

            def poll(self):
                if self._alive:
                    return None
                return (None if self.stdout.tell() < len(self._video)
                        else 0)

            def kill(self):
                self._alive = False

            def wait(self, timeout=None):
                return 0

        def spawn(cmd, audio_w):
            spawns.append(1)
            if len(spawns) == 1:
                # First ffmpeg dies at once, no frame.
                return FakeProc()
            return FakeProc(video=jpeg, alive=True)

        src = RtspSource(RTSP_URL, audio_enabled=False,
                         reconnect_delay_s=0.05, _spawn=spawn)
        self.assertTrue(src.start())
        self.addCleanup(src.stop)
        deadline = time.time() + 8.0
        while not src.ok() and time.time() < deadline:
            time.sleep(0.1)
        self.assertTrue(src.ok(), "no frame after the reconnect")
        self.assertGreaterEqual(len(spawns), 2)
        self.assertEqual(src.reconnects, len(spawns) - 1)
        self.assertGreaterEqual(src.reconnects, 1)
        frame, _seq = src.latest()
        self.assertEqual(frame, jpeg)


# -- the RTSP URL never leaks -----------------------------------------

class _FakeRtspSource:
    source_kind = "rtsp"

    def __init__(self, frame=None):
        self.frame = frame
        self.status = "listening"
        self.audio_status = "off"
        self.last_rms = None
        self.last_spike_at = None
        self.last_error = None
        self._seq = 0

    def latest(self):
        if self.frame is None:
            return None, self._seq
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return self.frame is not None

    def failed(self):
        return False


class _FakeDetector:
    mode = "model"
    class_names = ("bearded_dragon",)
    reuse_on_identical_frame = False

    def detect(self, frame):
        return []


class _FakeClient:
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


class _RecordingPanel:
    def __init__(self):
        self.updates = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        pass


def _jpeg_of(rgb):
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (64, 48), rgb).save(buf, format="JPEG")
    return buf.getvalue()


def _make_worker(tmp, **cfg_over):
    client = _FakeClient()
    pub = MqttPublisher(
        {"host": "core-mosquitto", "port": 1883, "username": "addons",
         "password": "secret", "use_tls": False},
        "camera.terrarium", ["bearded_dragon"],
        client=client, activity_enabled=False)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    collector = UncertainFrameCollector(os.path.join(tmp, "unc"), 10)

    class _FakeHA:
        def list_camera_entities(self):
            return []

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
        cfg, _FakeHA(), _FakeDetector(), pub, collector,
        rtsp_source=_FakeRtspSource(frame=_jpeg_of((90, 90, 90))))
    client.published.clear()
    return worker, client


class TestUrlNeverLeaks(unittest.TestCase):
    def test_panel_settings_masks_the_url(self):
        shown = panel_settings({"live_stream_url": RTSP_URL,
                                "mqtt_password": "hunter2",
                                "source_mode": "direct_rtsp"})
        self.assertEqual(shown["live_stream_url"], "set")
        self.assertEqual(shown["mqtt_password"], "set")
        self.assertNotIn("secretpass", str(shown))
        self.assertNotIn(RTSP_URL, str(shown))

    def test_status_diagnostics_and_report_carry_host_not_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client = _make_worker(tmp)
            state = worker.diagnostics_state()
            self.assertNotIn("live_stream_url", state)
            self.assertNotIn("secretpass", str(state))
            self.assertEqual(state["source_label"],
                             f"RTSP stream (host {RTSP_HOST})")
            panel = PanelState(
                "camera.terrarium", "model", tmp,
                settings=panel_settings({
                    "source_mode": "direct_rtsp",
                    "camera_entity": "camera.terrarium",
                    "live_stream_url": RTSP_URL}),
                settings_fields=settings_fields())
            panel.update(**worker._panel_state())
            status = panel.status()
            self.assertNotIn("secretpass", str(status))
            self.assertNotIn(RTSP_URL, str(status))
            self.assertIn(RTSP_HOST, status["source_label"])
            report = panel.full_report()
            self.assertNotIn("secretpass", report)
            self.assertNotIn(RTSP_URL, report)

    def test_logs_never_carry_the_url(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, _client = _make_worker(tmp)
            with self.assertLogs(level="INFO") as captured:
                worker.run_once()
            blob = "\n".join(captured.output)
            self.assertNotIn("secretpass", blob)
            self.assertNotIn(RTSP_URL, blob)
            self.assertNotIn("192.168.1.42:554", blob)


# -- the owner types the camera; no choice flow any more -----------

class TestTypedEntitySaves(unittest.TestCase):
    """v1.12.3: there is no camera pick / choice flow — the
    owner types the entity id in Settings (Camera &
    scanning) and the plain settings save persists it,
    mode and all."""

    def test_typed_entity_and_mode_persist(self):
        saved = {}

        def on_save(submitted):
            saved.update(submitted)
            return True, "Saved."

        panel = PanelState(
            "", "model", tempfile.mkdtemp(),
            settings={"source_mode": "home_assistant_camera",
                      "camera_entity": ""},
            settings_fields=settings_fields(), on_save=on_save)
        ok, _msg = panel.save_settings({
            "camera_entity": "camera.barn",
            "source_mode": "home_assistant_camera"})
        self.assertTrue(ok)
        self.assertEqual(saved["camera_entity"], "camera.barn")
        self.assertEqual(saved["source_mode"], "home_assistant_camera")

    def test_panel_shows_the_typed_entity_after_save(self):
        # The panel's own settings refresh at once (so the
        # next tick shows the typed entity, not the old one
        # until the restart). The id itself is validated by
        # config.validate_config on the writer side, not here.
        saved = {}

        def on_save(submitted):
            saved.update(submitted)
            return True, "Saved."

        panel = PanelState(
            "", "model", tempfile.mkdtemp(),
            settings={"source_mode": "home_assistant_camera",
                      "camera_entity": ""},
            settings_fields=settings_fields(), on_save=on_save)
        ok, _msg = panel.save_settings({
            "camera_entity": "camera.barn",
            "source_mode": "home_assistant_camera"})
        self.assertTrue(ok)
        self.assertEqual(panel.status()["settings"]["camera_entity"],
                         "camera.barn")


# -- no auto mode in the panel ----------------------------------------

class TestNoAutoModePanel(unittest.TestCase):
    def _panel(self, mode, entity=""):
        return PanelState(
            entity, "model", tempfile.mkdtemp(),
            settings={"source_mode": mode, "camera_entity": entity},
            settings_fields=settings_fields())

    def test_stale_auto_status_says_plainly(self):
        panel = self._panel("home_assistant_auto")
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

    def test_source_mode_dropdown_names_three_modes(self):
        panel = self._panel("direct_rtsp")
        status = panel.status()
        fields = {f["key"]: f for f in status["settings_form"]["fields"]}
        self.assertEqual(fields["source_mode"]["choices"],
                         ["direct_rtsp", "home_assistant_camera", "http_jpeg"])


if __name__ == "__main__":
    unittest.main()
