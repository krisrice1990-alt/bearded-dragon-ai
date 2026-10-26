"""Diagnostics & Downloads hub: one hub, one bundle, no second renderer.

Live > System + Diagnostics and Teach > learning/Learn reports are
moved into one hub on Live; Teach keeps pointers only. The bundle
assembles the existing generators in fixed order, with a final
redaction pass. Nothing here invents a report: single-writer is
proved by call counts, not by grepping source text.
"""
import os
import re
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import PanelServer, PanelState, _PAGE_HTML  # noqa: E402

SECRET_URL = "http://user:SECRET-PASS@10.0.0.3:1984/api/frame.jpeg?src=spikecam"
SECRET_KAGGLE = "SECRET-KAGGLE-KEY-123"
SECRET_MQTT = "SECRET-MQTT-PASSWORD-456"
SECRET_RTSP = "SECRET-RTSP-URL-789"


class HubCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        self.crashdir = os.path.join(self._tmp.name, "logs")
        for path in (self.snaps, self.uncertain, self.crashdir):
            os.makedirs(path)

    def make_state(self, settings=None, diagnostics_provider=None):
        base = {
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
            "source_mode": "http_jpeg",
            "snapshot_url": SECRET_URL,
            "mqtt_host": "core-mosquitto",
            "mqtt_port": 1883,
            "mqtt_username": "homeassistant",
            "mqtt_password": SECRET_MQTT,
            "live_stream_url": SECRET_RTSP,
            "learn_kaggle_api_key": SECRET_KAGGLE,
            "learn_kaggle_username": "krisrice420",
            "model_path": "",
        }
        if settings:
            base.update(settings)
        return PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=base, crash_log_dir=self.crashdir,
            diagnostics_provider=diagnostics_provider)

    def _panes(self, text):
        found = {}
        for m in re.finditer(
                r'<section class="tabpane" id="tab-([a-z]+)"[^>]*>(.*?)'
                r"</section>", text, re.DOTALL):
            found[m.group(1)] = m.group(2)
        return found


class TestHubMove(HubCase):
    def test_hub_on_live_teach_has_pointers_only(self):
        panes = self._panes(_PAGE_HTML)
        self.assertIn("hub", panes["live"])
        self.assertIn('id="bundle-download"', panes["live"])
        self.assertIn('id="bundle-copy"', panes["live"])
        self.assertIn('id="copyreport"', panes["live"])
        self.assertIn('id="diagreport"', panes["live"])
        self.assertIn('id="learningreport"', panes["live"])
        self.assertIn('id="learn-copy-report"', panes["live"])
        self.assertIn('id="learning"', panes["live"])
        self.assertIn('id="diagnostics"', panes["live"])
        # Exactly one copy of each moved control in the whole page.
        self.assertEqual(_PAGE_HTML.count('id="learn-copy-report"'), 1)
        self.assertEqual(_PAGE_HTML.count('id="learning"'), 1)
        self.assertEqual(_PAGE_HTML.count('id="learningreport"'), 1)
        self.assertNotIn('id="learn-copy-report"', panes["teach"])
        self.assertNotIn('id="learningreport"', panes["teach"])
        self.assertNotIn('id="learning"', panes["teach"])
        self.assertGreaterEqual(
            panes["teach"].count("Open Diagnostics"), 2)
        # Bundle link is relative (Ingress-safe), never absolute.
        self.assertIn('href="api/diagnostics-bundle"', panes["live"])
        self.assertNotIn('href="/api/diagnostics-bundle"', _PAGE_HTML)
        # Hub carries no model-download control of its own.
        hub = panes["live"]
        self.assertNotIn("modeldownload", hub)

    def test_hub_js_wiring_present(self):
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn("function renderHub(s){", script)
        self.assertIn("async function copyBundle(){", script)
        self.assertIn('api/diagnostics-bundle?token=', script)


class TestBundleAssembly(HubCase):
    def test_single_writer_fixed_order(self):
        state = self.make_state()
        calls = {}

        def counting(name, text):
            def fn():
                calls[name] = calls.get(name, 0) + 1
                return text
            return fn

        state.full_report = counting("full", "FULL-CHANGED-123\n")
        state.diagnostics_report = counting("diag", "DIAG-X\n")
        state.learning_report = counting("learn-progress", "LEARNPROG-X\n")
        state.learn_report = counting("learn", "LEARN-X\n")
        text, meta = state.diagnostics_bundle()
        self.assertEqual(calls, {"full": 1, "diag": 1,
                                 "learn-progress": 1, "learn": 1})
        self.assertFalse(meta["partial"])
        self.assertIn("FULL-CHANGED-123", text)
        idx = [text.index("===== Full report ====="),
               text.index("===== Diagnostics ====="),
               text.index("===== Learning progress ====="),
               text.index("===== Learn =====")]
        self.assertEqual(idx, sorted(idx))
        self.assertIn("Bearded Dragon Detector — diagnostics bundle", text)
        self.assertIn("Running model:", text)

    def test_stale_and_current_labels(self):
        state = self.make_state()
        old = (datetime.now(timezone.utc)
               - timedelta(hours=2)).isoformat()
        state._diagnostics_last = {"checks": [], "summary": "old",
                                   "at": old}
        text, meta = state.diagnostics_bundle()
        self.assertTrue(meta["diagnostics_stale"])
        self.assertIn("stale", text)
        self.assertIn(old, text)
        fresh = datetime.now(timezone.utc).isoformat()
        state._diagnostics_last = {"checks": [], "summary": "ok",
                                   "at": fresh}
        text, meta = state.diagnostics_bundle()
        self.assertFalse(meta["diagnostics_stale"])
        self.assertIn("current", text)

    def test_partial_failure_never_omits(self):
        state = self.make_state()

        def boom():
            raise RuntimeError("boom-test")
        state.learning_report = boom
        text, meta = state.diagnostics_bundle()
        self.assertTrue(meta["partial"])
        self.assertIn("Learning progress", meta["failed_sections"])
        self.assertIn("could not generate — boom-test", text)
        self.assertIn("===== Full report =====", text)
        self.assertIn("===== Learn =====", text)

    def test_size_guard_refuses_huge_bundle(self):
        state = self.make_state()
        state.full_report = lambda: "x" * 600000
        text, meta = state.diagnostics_bundle()
        self.assertTrue(meta["too_large"])
        self.assertTrue(meta["partial"])
        self.assertIn("too large", text)
        self.assertNotIn("x" * 1000, text)


class TestBundleRedaction(HubCase):
    def test_planted_secrets_absent_everywhere(self):
        state = self.make_state()
        token = state.form_token
        texts = {
            "full": state.full_report(),
            "learning": state.learning_report(),
            "diagnostics": state.diagnostics_report(),
            "learn": state.learn_report(),
        }
        bundle, _meta = state.diagnostics_bundle()
        texts["bundle"] = bundle
        for name, text in texts.items():
            for secret in (SECRET_URL, "SECRET-PASS", SECRET_KAGGLE,
                           SECRET_MQTT, SECRET_RTSP, token):
                self.assertNotIn(secret, text,
                                 f"{name} leaks a planted secret")
        # Redacted URL form survives, credentials do not.
        self.assertIn("http://***@10.0.0.3:1984/api/frame.jpeg"
                      "?src=spikecam", bundle)
        self.assertIn("key set: yes", bundle)
        self.assertNotIn("form_token", bundle)

    def test_crash_names_only_never_contents(self):
        secret_content = "crash with SECRET-CRASH-999 inside"
        path = os.path.join(self.crashdir, "crash_20261026.log")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(secret_content)
        state = self.make_state()
        listing = state.crash_report_list()
        self.assertEqual(len(listing), 1)
        self.assertEqual(listing[0]["name"], "crash_20261026.log")
        self.assertIn("size", listing[0])
        self.assertIn("modified", listing[0])
        self.assertNotIn("contents", listing[0])
        bundle, _meta = state.diagnostics_bundle()
        self.assertIn("crash_20261026.log", bundle)
        self.assertNotIn("SECRET-CRASH-999", bundle)
        status = state.status()
        self.assertEqual(status["crash_reports"][0]["name"],
                         "crash_20261026.log")


class TestBundleHandler(HubCase):
    def test_bundle_endpoint_token_and_headers(self):
        state = self.make_state()
        server = PanelServer(state, 0)
        server.start()
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(base + "/api/diagnostics-bundle",
                                   timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        with urllib.request.urlopen(
                base + "/api/diagnostics-bundle?token="
                + state.form_token, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.headers.get_content_type(), "text/plain")
            disp = resp.headers.get("Content-Disposition") or ""
            self.assertIn("attachment", disp)
            self.assertIn("bearded-dragon-diagnostics-", disp)
            body = resp.read().decode("utf-8")
        self.assertIn("===== Full report =====", body)
        self.assertIn("===== Learn =====", body)
        for secret in ("SECRET-PASS", SECRET_KAGGLE, SECRET_MQTT,
                       SECRET_RTSP, state.form_token):
            self.assertNotIn(secret, body)


if __name__ == "__main__":
    unittest.main()
