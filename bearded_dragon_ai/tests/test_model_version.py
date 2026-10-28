"""v1/v3 AI model menu (v1.12.3): the slim Settings switch.

v1 is the default AND the fallback. v3 is the Kaggle 640px
retrain, its own versioned release asset (never written over
v1.0.0), fingerprint-verified before it runs. A v3 that is
missing, mismatched, or on a 32-bit ARM box (no NCNN build)
falls back to v1 with the reason recorded — detection never
loses its model because v3 could not run.
"""

import hashlib
import json
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import numpy as np  # noqa: E402

import model_download  # noqa: E402
from config import DEFAULTS, ConfigError, load_config, validate_config  # noqa: E402
from detector import (  # noqa: E402
    _default_labelmap_path,
    make_detector,
    model_provenance,
    resolve_model_selection,
    validate_model_candidate,
)
from model_download import ModelDownloader  # noqa: E402
from selfconfig import FIELD_CHOICES, OPTION_KINDS, settings_fields  # noqa: E402
from webui import PanelState  # noqa: E402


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

    def __init__(self, path, providers=None, **_kwargs):
        self.path = path
        self.providers = list(
            providers or ["CPUExecutionProvider"])

    def get_providers(self):
        return list(self.providers)

    def get_inputs(self):
        return [_FakeInput()]

    def get_outputs(self):
        return [_FakeOutput(2)]

    def get_modelmeta(self):
        return _FakeMeta()

    def run(self, outputs, feeds):
        return [np.zeros((1, 6, 8400), dtype=np.float32)]


def _install_fake_ort(**session_kwargs):
    module = types.ModuleType("onnxruntime")

    def _factory(path, providers=None):
        return _FakeSession(path, providers=providers, **session_kwargs)

    module.InferenceSession = _factory
    previous = sys.modules.get("onnxruntime")
    sys.modules["onnxruntime"] = module

    def remove():
        if previous is None:
            sys.modules.pop("onnxruntime", None)
        else:
            sys.modules["onnxruntime"] = previous

    return remove


def _write(path, body):
    with open(path, "wb") as fh:
        fh.write(body)
    return path


# -- the resolver -----------------------------------------------------

class TestResolveModelSelection(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.model_dir = self._tmp.name
        self.v1_body = b"fake-v1-model-bytes"
        self.v3_body = b"fake-v3-model-bytes"
        self.v1_sha = hashlib.sha256(self.v1_body).hexdigest()
        self.v3_sha = hashlib.sha256(self.v3_body).hexdigest()

    def _config(self, **overrides):
        cfg = {**DEFAULTS, "model_path": "", "model_version": "v1"}
        cfg.update(overrides)
        return cfg

    def test_v1_default_leaves_stored_path_untouched(self):
        cfg = self._config(model_path="/share/animal_detector/custom.onnx")
        self.assertEqual(
            resolve_model_selection(cfg, self.model_dir),
            "/share/animal_detector/custom.onnx")
        self.assertNotIn("_model_fallback_reason", cfg)
        self.assertEqual(cfg["model_version"], "v1")

    def test_v3_verified_file_is_selected_with_its_pin(self):
        _write(os.path.join(self.model_dir, "bearded_dragon_v3.onnx"),
               self.v3_body)
        cfg = self._config(model_version="v3")
        with mock.patch.object(
                model_download, "EXPECTED_V3_SHA256", self.v3_sha):
            self.assertEqual(
                resolve_model_selection(cfg, self.model_dir),
                os.path.join(self.model_dir, "bearded_dragon_v3.onnx"))
        self.assertEqual(cfg["model_sha256"], self.v3_sha)
        self.assertNotIn("_model_fallback_reason", cfg)

    def test_custom_model_is_never_replaced_by_v3_picker(self):
        cfg = self._config(
            model_version="v3",
            model_path="/share/animal_detector/custom.onnx")
        self.assertEqual(
            resolve_model_selection(cfg, self.model_dir),
            "/share/animal_detector/custom.onnx")
        self.assertNotIn("_model_fallback_reason", cfg)

    def test_custom_model_prefers_its_own_labelmap_sidecar(self):
        model = os.path.join(self.model_dir, "spike_local.onnx")
        own = os.path.splitext(model)[0] + ".txt"
        bundled = os.path.join(self.model_dir, "bearded_dragon.txt")
        _write(own, b"bearded_dragon\\n")
        _write(bundled, b"bearded_dragon\\nheating_lamp\\n")
        self.assertEqual(_default_labelmap_path(model), own)

    def test_unloadable_custom_candidate_is_reported_before_activation(self):
        cfg = self._config(
            model_path=os.path.join(self.model_dir, "missing.onnx"))
        reason = validate_model_candidate(cfg, self.model_dir)
        self.assertIn("model file not found", reason)

    def test_v3_missing_falls_back_to_standard_v1_file(self):
        _write(os.path.join(self.model_dir, "bearded_dragon.onnx"),
               self.v1_body)
        cfg = self._config(model_version="v3")
        with mock.patch.object(
                model_download, "EXPECTED_SHA256", self.v1_sha):
            self.assertEqual(
                resolve_model_selection(cfg, self.model_dir),
                os.path.join(self.model_dir, "bearded_dragon.onnx"))
        self.assertEqual(cfg["model_sha256"], self.v1_sha)
        self.assertIn("not downloaded yet",
                      cfg["_model_fallback_reason"])

    def test_v3_missing_and_no_v1_means_motion_with_reason(self):
        cfg = self._config(model_version="v3")
        self.assertEqual(resolve_model_selection(cfg, self.model_dir), "")
        self.assertIn("not downloaded yet",
                      cfg["_model_fallback_reason"])
        self.assertIn("motion only", cfg["_model_fallback_reason"])

    def test_v3_fingerprint_mismatch_falls_back(self):
        _write(os.path.join(self.model_dir, "bearded_dragon_v3.onnx"),
               b"not-spikes-v3")
        cfg = self._config(model_version="v3")
        self.assertEqual(resolve_model_selection(cfg, self.model_dir), "")
        self.assertIn("does not match its fingerprint",
                      cfg["_model_fallback_reason"])

    def test_v3_on_armv7_falls_back_no_ncnn_build(self):
        _write(os.path.join(self.model_dir, "bearded_dragon_v3.onnx"),
               self.v3_body)
        cfg = self._config(model_version="v3")
        with mock.patch("detector._machine_is_armv7",
                        return_value=True), mock.patch.object(
                model_download, "EXPECTED_V3_SHA256", self.v3_sha):
            self.assertEqual(
                resolve_model_selection(cfg, self.model_dir), "")
        self.assertIn("no 32-bit (NCNN) model",
                      cfg["_model_fallback_reason"])

    def test_unknown_version_is_v1(self):
        cfg = self._config(model_version="v9",
                           model_path="/share/animal_detector/x.onnx")
        self.assertEqual(
            resolve_model_selection(cfg, self.model_dir),
            "/share/animal_detector/x.onnx")
        self.assertEqual(cfg["model_version"], "v1")


# -- config + options --------------------------------------------------

class TestModelVersionConfig(unittest.TestCase):
    def test_model_version_in_defaults_and_options(self):
        self.assertEqual(DEFAULTS["model_version"], "v1")
        self.assertIn("model_version", OPTION_KINDS)
        self.assertEqual(OPTION_KINDS["model_version"], "model_version")
        self.assertEqual(FIELD_CHOICES["model_version"], ["v1", "v3"])
        fields = settings_fields()
        by_key = {f["key"]: f for f in fields}
        self.assertEqual(by_key["model_version"]["choices"], ["v1", "v3"])
        self.assertEqual(len(OPTION_KINDS), 64)

    def test_validate_rejects_other_versions(self):
        with self.assertRaises(ConfigError):
            validate_config({**DEFAULTS, "model_version": "v4"})
        with self.assertRaises(ConfigError):
            load_with({"model_version": "v4"})
        self.assertEqual(
            load_with({"model_version": "v3"})["model_version"], "v3")

    def test_schema_lists_both_versions(self):
        import yaml

        with open(os.path.join(
                os.path.dirname(__file__), "..", "config.yaml"),
                encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        self.assertEqual(
            doc["schema"]["model_version"], "list(v1|v3)")
        self.assertEqual(doc["options"]["model_version"], "v1")


# -- provenance recognises v3 -------------------------------------------

class TestProvenanceV3(unittest.TestCase):
    def test_v3_sha_reports_v3_version(self):
        body = b"fake-v3-model-bytes"
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(os.path.join(tmp, "bearded_dragon_v3.onnx"),
                          body)
            det = types.SimpleNamespace(
                mode="model", model_path=path, model_error=None,
                class_names=("bearded_dragon", "heating_lamp"),
                labelmap_version=1)
            with mock.patch.object(
                    model_download, "EXPECTED_V3_SHA256",
                    hashlib.sha256(body).hexdigest()):
                prov = model_provenance(det, {
                    **DEFAULTS, "model_path": path, "model_sha256": ""})
            self.assertEqual(prov["model_version"], "v3.0.0")
            self.assertTrue(prov["sha_verified"] is False)
            # The configured SHA is blank here, so verification
            # is not claimed — the version still comes from the
            # file's own fingerprint matching the v3 pin.

    def test_fallback_reason_travels_as_model_error(self):
        body = b"fake-v1-model-bytes"
        with tempfile.TemporaryDirectory() as tmp:
            path = _write(os.path.join(tmp, "bearded_dragon.onnx"),
                          body)
            reason = "v3 model is not downloaded yet — using v1 instead."
            det = types.SimpleNamespace(
                mode="model", model_path=path, model_error=reason,
                class_names=("bearded_dragon", "heating_lamp"),
                labelmap_version=1)
            prov = model_provenance(det, {
                **DEFAULTS, "model_path": path, "model_sha256": ""})
            self.assertEqual(prov["model_error"], reason)


# -- make_detector carries the reason -----------------------------------

class TestMakeDetectorFallbackReason(unittest.TestCase):
    def test_v3_missing_means_motion_with_the_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {**DEFAULTS, "model_version": "v3",
                   "model_path": ""}
            resolve_model_selection(cfg, tmp)
            det, mode = make_detector(cfg)
            self.assertTrue(mode.startswith("motion"))
            self.assertEqual(
                det.model_error, cfg["_model_fallback_reason"])
            self.assertIn("not downloaded yet", det.model_error)

    def test_v3_fallback_to_v1_file_loads_as_model_with_reason(self):
        body = b"fake-v1-model-bytes"
        with tempfile.TemporaryDirectory() as tmp:
            v1 = _write(os.path.join(tmp, "bearded_dragon.onnx"), body)
            labels = _write(
                os.path.join(tmp, "bearded_dragon.txt"),
                b"# version: 1\n0 bearded_dragon\n1 heating_lamp\n")
            cfg = {**DEFAULTS, "model_version": "v3",
                   "model_path": "", "labelmap_path": labels}
            with mock.patch.object(
                    model_download, "EXPECTED_SHA256",
                    hashlib.sha256(body).hexdigest()):
                resolve_model_selection(cfg, tmp)
                remove = _install_fake_ort()
                try:
                    det, mode = make_detector(cfg)
                finally:
                    remove()
            self.assertEqual(mode, "model")
            self.assertEqual(
                det.provenance["model_error"],
                cfg["_model_fallback_reason"])
            self.assertIn("not downloaded yet",
                          det.provenance["model_error"])


# -- downloader: v3 ------------------------------------------------------

class TestModelDownloaderV3(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.model_dir = self._tmp.name
        self.body = b"fake-v3-model-bytes"
        self.sha = hashlib.sha256(self.body).hexdigest()
        self.calls = []

        def fake_transport(url, timeout, max_bytes):
            self.calls.append(url)
            return self.body

        self.downloader = ModelDownloader(
            self.model_dir, transport=fake_transport)

    def test_download_v3_writes_its_own_file_and_labelmap(self):
        with mock.patch.object(
                model_download, "EXPECTED_V3_SHA256", self.sha):
            ok, _message = self.downloader.download("v3")
        self.assertTrue(ok)
        self.assertEqual(
            self.calls,
            [model_download.MODEL_V3_URL])
        path = os.path.join(self.model_dir, "bearded_dragon_v3.onnx")
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), self.body)
        # v1 is untouched by a v3 download.
        self.assertFalse(os.path.exists(os.path.join(
            self.model_dir, "bearded_dragon.onnx")))
        with open(os.path.join(
                self.model_dir, "bearded_dragon.txt"),
                encoding="utf-8") as fh:
            self.assertIn("0 bearded_dragon", fh.read())

    def test_download_unknown_version_is_an_honest_no(self):
        ok, message = self.downloader.download("v9")
        self.assertFalse(ok)
        self.assertIn("Unknown AI model version", message)
        self.assertEqual(os.listdir(self.model_dir), [])
        self.assertEqual(self.calls, [])

    def test_download_v3_hash_mismatch_keeps_nothing(self):
        with mock.patch.object(
                model_download, "EXPECTED_V3_SHA256",
                "0" * 64):
            ok, message = self.downloader.download("v3")
        self.assertFalse(ok)
        self.assertIn("didn't finish", message)
        self.assertEqual(os.listdir(self.model_dir), [])


# -- panel: menu + versioned download ------------------------------------

class TestPanelModelVersion(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.model_dir = os.path.join(self._tmp.name, "appfolder")
        os.makedirs(self.model_dir)

    def _state(self, settings=None, downloader=None):
        return PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=settings or {"model_path": "",
                                 "model_version": "v1"},
            settings_fields=settings_fields(),
            on_save=lambda submitted: (True, "Settings saved."),
            model_dir=self.model_dir, model_downloader=downloader)

    def test_settings_menu_lists_both_versions_with_labels(self):
        import urllib.request

        from webui import PanelServer

        state = self._state()
        server = PanelServer(state, 0)
        server.start()
        self.addCleanup(server.stop)
        with urllib.request.urlopen(
                f"http://127.0.0.1:{server.port}/",
                timeout=5) as resp:
            text = resp.read().decode("utf-8")
        self.assertIn("v3 (newer 640px retrain)", text)
        self.assertIn("v1 (the original model)", text)
        self.assertIn("if v3 isn", text)
        self.assertIn('{title: "AI model", keys: ["model_version", "use_home_model", "use_internet_model", "learn_backend"]}',
                      text)

    def test_save_of_v3_persists_through_settings(self):
        saved = {}
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"model_path": "", "model_version": "v1",
                      "scan_interval": 10},
            settings_fields=settings_fields(),
            on_save=lambda submitted: (
                saved.update(submitted), (True, "Settings saved."))[1],
            model_dir=self.model_dir)
        ok, _message = state.save_settings(
            {"model_version": "v3", "_form": "settings"})
        self.assertTrue(ok)
        self.assertEqual(saved["model_version"], "v3")

    def test_download_v3_through_the_panel(self):
        import json as _json
        import urllib.parse
        import urllib.request

        from webui import PanelServer

        body = b"fake-v3-model-bytes"
        sha = hashlib.sha256(body).hexdigest()
        calls = []

        def fake_transport(url, timeout, max_bytes):
            calls.append(url)
            return body

        downloader = ModelDownloader(
            self.model_dir, transport=fake_transport)
        state = self._state(
            settings={"model_path": "", "model_version": "v3"},
            downloader=downloader)
        server = PanelServer(state, 0)
        server.start()
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"
        data = urllib.parse.urlencode(
            {"token": state.form_token, "version": "v3"}).encode("utf-8")
        req = urllib.request.Request(
            base + "/model/download", data=data, method="POST")
        with mock.patch.object(
                model_download, "EXPECTED_V3_SHA256", sha):
            with urllib.request.urlopen(req, timeout=5) as resp:
                code, payload = resp.status, _json.loads(resp.read())
        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(
            [f["name"] for f in payload["model_files"]],
            ["bearded_dragon_v3.onnx"])
        self.assertEqual(calls, [model_download.MODEL_V3_URL])


if __name__ == "__main__":
    unittest.main()
