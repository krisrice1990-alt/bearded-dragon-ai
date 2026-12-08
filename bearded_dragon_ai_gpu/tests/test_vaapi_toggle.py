"""Video decode switch (v1.12.16, replaces the v1.12.4 use_vaapi
bool): decode_mode in Settings, default AUTO. AUTO runs the
startup GPU check and switches to GPU VA-API when usable,
otherwise to CPU, with no manual choice. OFF = CPU only,
probes skipped. ON = force VA-API, fall back once. The old
bool is mapped in load_config (True -> on, False -> off)
when no decode_mode was saved. Decode only: detection
behaviour does not change either way.
"""

import io
import json
import os
import sys
import tempfile
import time
import types
import unittest
import urllib.request
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import yaml  # noqa: E402

import rtsp_source  # noqa: E402
from config import DEFAULTS, ConfigError, validate_config  # noqa: E402
from rtsp_source import RtspSource  # noqa: E402
from selfconfig import OPTION_KINDS, settings_fields  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

RTSP_URL = "rtsp://testcam:secretpass@192.0.2.42:554/stream2"
JPEG = b"\xff\xd8fake-frame\xff\xd9"


class _FakeProc:
    """An ffmpeg stand-in: serves one JPEG, stays alive."""

    def __init__(self, video=JPEG, err_lines=()):
        self.stdout = io.BytesIO(video)
        self.stderr = io.BytesIO(
            b"".join(line + b"\n" for line in err_lines))
        self._video = video
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def kill(self):
        self._alive = False

    def wait(self, timeout=None):
        return 0


def _wait_for(cond, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


# -- the option ---------------------------------------------------------

class TestVaapiToggleConfig(unittest.TestCase):
    def test_default_is_auto(self):
        self.assertEqual(DEFAULTS["decode_mode"], "auto")
        self.assertEqual(OPTION_KINDS["decode_mode"], "decode_mode")
        fields = settings_fields()
        by_key = {f["key"]: f for f in fields}
        self.assertEqual(by_key["decode_mode"]["kind"], "decode_mode")
        self.assertEqual(by_key["decode_mode"]["choices"], ["auto", "off", "on"])
        self.assertEqual(len(OPTION_KINDS), 66)

    def test_schema_and_defaults(self):
        with open(os.path.join(
                os.path.dirname(__file__), "..", "config.yaml"),
                encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        self.assertEqual(doc["version"], "1.12.52")
        self.assertEqual(doc["options"]["decode_mode"], "auto")  # GPU build only
        self.assertEqual(doc["schema"]["decode_mode"], "list(auto|off|on)")
        self.assertEqual(len(doc["options"]), 66)
        self.assertEqual(len(doc["schema"]), 66)

    def test_validate_accepts_modes_rejects_the_rest(self):
        for good in ("auto", "off", "on"):
            cfg = validate_config({**DEFAULTS, "decode_mode": good})
            self.assertEqual(cfg["decode_mode"], good)
        for bad in ("yes", "false", 1, 0, ["on"]):
            with self.assertRaises(ConfigError):
                validate_config({**DEFAULTS, "decode_mode": bad})
        # Legacy bool via load path is tested in test_decode_switch;
        # validate_config keeps the use_vaapi echo for on only.
        cfg = validate_config({**DEFAULTS, "decode_mode": "on"})
        self.assertIs(cfg["use_vaapi"], True)


# -- the source: OFF never attempts VA-API, ON does ----------------------

class TestVaapiToggleSource(unittest.TestCase):
    def _spawned_cmd(self, **kwargs):
        calls = []

        def spawn(cmd, audio_w):
            calls.append(list(cmd))
            return _FakeProc()

        kwargs.setdefault("audio_enabled", False)
        kwargs.setdefault("reconnect_delay_s", 0.05)
        kwargs["_spawn"] = spawn
        src = RtspSource(RTSP_URL, **kwargs)
        self.assertTrue(src.start())
        self.addCleanup(src.stop)
        self.assertTrue(
            _wait_for(lambda: calls),
            "ffmpeg was never spawned")
        return src, calls[0]

    def test_off_never_attempts_vaapi_and_never_probes(self):
        # vaapi=False is what main() passes when the toggle is
        # OFF: the probe must not even run, let alone the
        # -hwaccel command.
        with mock.patch.object(
                rtsp_source, "vaapi_available",
                side_effect=AssertionError("probe ran while OFF")):
            src, cmd = self._spawned_cmd(vaapi=False)
        self.assertNotIn("-hwaccel", cmd)
        self.assertNotIn("vaapi", " ".join(cmd).lower())
        self.assertEqual(src.hwaccel, "cpu")
        self.assertFalse(src.vaapi_fallback)

    def test_on_probes_and_attempts_vaapi(self):
        # vaapi=None is what main() passes when the toggle is
        # ON: the probe runs once, and a reachable GPU means
        # the VA-API command.
        with mock.patch.object(
                rtsp_source, "vaapi_available", return_value=True):
            src, cmd = self._spawned_cmd(vaapi=None)
        self.assertIn("-hwaccel", cmd)
        self.assertEqual(cmd[cmd.index("-hwaccel") + 1], "vaapi")
        self.assertEqual(src.hwaccel, "vaapi")

    def test_on_with_no_gpu_is_cpu_without_a_failed_attempt(self):
        # ON but the probe says no GPU: the CPU command, and no
        # failed VA-API attempt first.
        with mock.patch.object(rtsp_source, "find_render_nodes", return_value=[]), \
             mock.patch.object(rtsp_source, "vaapi_available", return_value=False):
            src, cmd = self._spawned_cmd(vaapi=None)
        self.assertNotIn("-hwaccel", cmd)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertFalse(src.vaapi_fallback)


# -- the wiring: Worker passes the toggle through ------------------------

class TestVaapiToggleWorkerWiring(unittest.TestCase):
    def _worker_decode_mode(self, mode):
        import main as worker_main
        seen = []
        class _CapturingSource:
            def __init__(self, url, **kwargs):
                seen.append(kwargs)
            def start(self):
                return True
        cfg = {**DEFAULTS, "source_mode": "direct_rtsp",
               "live_stream_url": RTSP_URL, "audio_threshold": 0.08,
               "audio_enabled": False}
        if mode is not None:
            cfg["decode_mode"] = mode
        with mock.patch.object(worker_main, "RtspSource", _CapturingSource):
            detector = types.SimpleNamespace(mode="motion", class_names=())
            worker_main.Worker(cfg, None, detector, object(), object())
        self.assertEqual(len(seen), 1)
        return seen[0].get("decode_mode", "MISSING")
    def test_off_passes_off(self):
        self.assertEqual(self._worker_decode_mode("off"), "off")
    def test_missing_option_passes_auto(self):
        self.assertEqual(self._worker_decode_mode(None), "auto")
    def test_on_passes_on(self):
        self.assertEqual(self._worker_decode_mode("on"), "on")


# -- the panel: menu + warning -------------------------------------------

class TestVaapiTogglePanel(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"model_path": "", "model_version": "v1",
                      "decode_mode": "auto"},
            settings_fields=settings_fields(),
            on_save=lambda submitted: (True, "Settings saved."))
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _page(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            return resp.read().decode("utf-8")

    def test_toggle_in_camera_menu_with_warning(self):
        text = self._page()
        start = text.index("const SETTINGS_GROUPS")
        table = text[start:text.index("];", start)]
        self.assertIn('"decode_mode"', table)
        camera = table[table.index("Camera & scanning"):
                       table.index("Snapshots & storage")]
        self.assertIn('"decode_mode"', camera)
        self.assertIn("Video decode", text)
        self.assertIn("Automatic (recommended)", text)

    def test_save_of_on_persists_through_settings(self):
        saved = {}
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"model_path": "", "model_version": "v1",
                      "decode_mode": "auto", "scan_interval": 10},
            settings_fields=settings_fields(),
            on_save=lambda submitted: (
                saved.update(submitted), (True, "Settings saved."))[1])
        ok, _message = state.save_settings(
            {"decode_mode": "on", "_form": "settings"})
        self.assertTrue(ok)
        self.assertEqual(saved["decode_mode"], "on")


if __name__ == "__main__":
    unittest.main()
