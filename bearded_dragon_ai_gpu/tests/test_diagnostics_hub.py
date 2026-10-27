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
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import PanelServer, PanelState, _PAGE_HTML  # noqa: E402

SECRET_URL = "http://user:SECRET-PASS@192.0.2.3:1984/api/frame.jpeg?src=testcam"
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
            "learn_kaggle_username": "exampleuser",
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


class TestHubSingleSection(HubCase):
    """v1.12.34 correction: ONE hub section, not the 1.12.32 cards.

    The old TestHubMove asserted the multi-card layout (copyreport,
    diagreport, learningreport, learn-copy-report, system, learning
    elements on Live). That layout is exactly what the owner
    corrected: one section, one Download everything, one Copy
    everything, plus the evidence frame link. This test replaces
    it — it is a layout-change update, not a weakening: the new
    assertions are stricter about singularity than the old ones.
    """
    def test_hub_is_one_section_one_bundle_pair(self):
        panes = self._panes(_PAGE_HTML)
        live = panes["live"]
        self.assertIn('id="hub"', live)
        # Exactly one hub panelbox on Live: no second hub section.
        self.assertEqual(live.count('id="hub"'), 1)
        # Exactly one bundle pair in the whole page, both in the hub.
        self.assertEqual(_PAGE_HTML.count('id="bundle-download"'), 1)
        self.assertEqual(_PAGE_HTML.count('id="bundle-copy"'), 1)
        self.assertIn('id="bundle-download"', live)
        self.assertIn('id="bundle-copy"', live)
        # Actions that make the bundle current stay in the hub.
        self.assertIn('id="rundiag"', live)
        self.assertIn('id="testconn"', live)
        self.assertIn('id="diagnostics"', live)
        self.assertIn('id="hub-diag-state"', live)
        # Evidence frame link: not a report, not a second bundle.
        self.assertEqual(_PAGE_HTML.count('id="frame-download"'), 1)
        self.assertIn('id="frame-download"', live)
        self.assertIn('href="frame.jpg"', live)
        # No per-report download/copy buttons anywhere in the page.
        for gone in ('id="copyreport"', 'id="diagreport"',
                     'id="learningreport"', 'id="learn-copy-report"',
                     'id="hub-model"', 'id="hub-crash"',
                     'id="system"', 'id="learning"'):
            self.assertNotIn(gone, _PAGE_HTML, gone + " must be gone")
        # No per-report button in Teach either: pointers only.
        self.assertNotIn('id="bundle-download"', panes["teach"])
        self.assertNotIn('id="bundle-copy"', panes["teach"])
        self.assertGreaterEqual(panes["teach"].count("Open Diagnostics"), 2)
        # Bundle link is relative (Ingress-safe), never absolute.
        self.assertIn('href="api/diagnostics-bundle"', live)
        self.assertNotIn('href="/api/diagnostics-bundle"', _PAGE_HTML)
        # Hub carries no model-download control of its own.
        self.assertNotIn("modeldownload", live)

    def test_hub_js_wiring_present(self):
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn("function renderHub(s){", script)
        self.assertIn("async function copyBundle(){", script)
        self.assertIn('api/diagnostics-bundle?token=', script)
        self.assertIn("function liveLog(kind, detail){", script)
        self.assertIn('api/live-event', script)


class TestLiveEventRing(HubCase):
    def test_ring_caps_at_200_and_filters_kinds(self):
        state = self.make_state()
        for i in range(205):
            state.record_live_event("hero-promote", f"frame {i}")
        self.assertEqual(len(state._live_events), 200)
        self.assertEqual(state._live_events[0]["detail"], "frame 5")
        state.record_live_event("bogus-kind", "should be dropped")
        self.assertEqual(len(state._live_events), 200)
        text = state.live_events_section()
        self.assertIn("hero-promote", text)
        self.assertNotIn("bogus-kind", text)

    def test_update_records_transitions_not_scans(self):
        state = self.make_state()
        state.update(camera_ok=True, stale=False, frame_source="stream",
                     source_history=[])
        self.assertEqual(state._live_events, [])
        # Same values again: no new events.
        state.update(camera_ok=True, stale=False, frame_source="stream",
                     source_history=[])
        self.assertEqual(state._live_events, [])
        # A flip, a new source-history entry and a respawn: 3 events.
        state.update(camera_ok=False, stale=True, frame_source="no frame",
                     rtsp_reconnects=1,
                     source_history=[{"at": "t", "from": "stream",
                                      "to": "no frame",
                                      "reason": "camera down"}])
        kinds = [e["kind"] for e in state._live_events]
        self.assertEqual(kinds, ["source-history", "camera", "stale",
                                 "rtsp-reconnect"])

    def test_live_event_post_is_token_guarded(self):
        state = self.make_state()
        server = PanelServer(state, 0)
        server.start()
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"
        data = urllib.parse.urlencode(
            {"kind": "hero-promote", "detail": "live"}).encode()
        req = urllib.request.Request(base + "/api/live-event", data=data)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(ctx.exception.code, 403)
        data = urllib.parse.urlencode(
            {"token": state.form_token, "kind": "hero-promote",
             "detail": "live"}).encode()
        req = urllib.request.Request(base + "/api/live-event", data=data)
        with urllib.request.urlopen(req, timeout=5) as resp:
            self.assertEqual(resp.status, 200)
        self.assertEqual(len(state._live_events), 1)
        self.assertEqual(state._live_events[0]["kind"], "hero-promote")


class TestNewBundleSections(HubCase):
    def test_bundle_completeness_all_sections_present(self):
        # Crash file, cage object with baseline, object-suggest cache
        # entry with real fields, a live event, scan timing and MQTT
        # settings — every section the bundle promises must appear.
        crash = os.path.join(self.crashdir, "crash_20261026.log")
        with open(crash, "w", encoding="utf-8") as fh:
            fh.write("crash body never in bundle")
        state = self.make_state(settings={
            "activity_enabled": True,
            "decode_mode": "auto",
        })
        state._cage_objects = [{
            "id": "obj1", "name": "Stick",
            "box": [0.1, 0.1, 0.3, 0.3], "status": "in_place",
            "status_at": "2026-10-26T04:00:00+00:00",
            "moved_to": None, "has_baseline": True,
            "baseline": {"signature": [10.0, 20.0, 30.0]},
        }]
        state._object_suggest_cache = [{
            "object_name": "Stick", "suggested_name": "bowl",
            "suggested_label": "bowl", "score": 0.5}]
        state.record_live_event("hero-promote", "live")
        state.update(camera_ok=True, frame_source="stream",
                     inference_runs=3, last_inference_ms=42.5,
                     rtsp_reconnects=2)
        state._present = {"bearded_dragon": True}
        text, meta = state.diagnostics_bundle()
        self.assertFalse(meta["partial"])
        for heading in ("===== Full report =====",
                        "===== Diagnostics =====",
                        "===== Learning progress =====",
                        "===== Learn =====",
                        "===== Crash reports =====",
                        "===== Live feed events =====",
                        "===== Scan timing & decode =====",
                        "===== MQTT entities ====="):
            self.assertIn(heading, text, heading + " missing from bundle")
        self.assertIn("crash_20261026.log", text)
        self.assertNotIn("crash body never in bundle", text)
        self.assertIn("Stick", text)
        self.assertIn("hero-promote", text)
        self.assertIn("42.5 ms", text)
        self.assertIn("ffmpeg respawns", text)
        self.assertIn("bearded_dragon present", text)
        self.assertIn("heating_lamp", text)
        # Supervisor logs are out, with the pointer in the header.
        self.assertIn("Home Assistant add-on logs: NOT in this bundle", text)
        self.assertIn("Settings", text)
        self.assertIn("Add-ons", text)

    def test_scan_timing_reused_and_no_frame(self):
        state = self.make_state()
        state.update(inference_runs=5, last_inference_ms=None)
        text = state.scan_timing_section()
        self.assertIn("reused the previous inference", text)
        self.assertIn("no frame yet", text)
        self.assertIn("no /dev/dri", text)

    def test_mqtt_section_lists_orphans_honestly(self):
        state = self.make_state(settings={"activity_enabled": False})
        state._present = {"bearded_dragon": True}
        text = state.mqtt_entities_section()
        self.assertIn("animal_detector_camera_terrarium", text)
        self.assertIn("heating_lamp", text)
        self.assertIn("NOT broker-verified", text)
        self.assertIn("password set: yes", text)
        self.assertNotIn("SECRET-MQTT-PASSWORD-456", text)
        self.assertNotIn("SECRET-PASS", text)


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
        state._crash_reports_section = counting("crash", "CRASH-X\n")
        state.live_events_section = counting("events", "EVENTS-X\n")
        state.scan_timing_section = counting("scan", "SCAN-X\n")
        state.mqtt_entities_section = counting("mqtt", "MQTT-X\n")
        text, meta = state.diagnostics_bundle()
        self.assertEqual(calls, {"full": 1, "diag": 1,
                                 "learn-progress": 1, "learn": 1,
                                 "crash": 1, "events": 1,
                                 "scan": 1, "mqtt": 1})
        self.assertFalse(meta["partial"])
        self.assertIn("FULL-CHANGED-123", text)
        idx = [text.index("===== Full report ====="),
               text.index("===== Diagnostics ====="),
               text.index("===== Learning progress ====="),
               text.index("===== Learn ====="),
               text.index("===== Crash reports ====="),
               text.index("===== Live feed events ====="),
               text.index("===== Scan timing & decode ====="),
               text.index("===== MQTT entities =====")]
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
        self.assertIn("http://***@192.0.2.3:1984/api/frame.jpeg"
                      "?src=testcam", bundle)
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
