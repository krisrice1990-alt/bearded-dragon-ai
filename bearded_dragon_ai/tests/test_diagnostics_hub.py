"""Support bundle: one home, one bundle, no second renderer.

The bundle assembles the existing generators in fixed order, with
a final redaction pass. Nothing here invents a report:
single-writer is proved by call counts, not by grepping source
text. Where the bundle's controls live has moved twice: the
v1.12.32/34 hub on Live (one Download/Copy everything pair), then
the logging consolidation — the hub and Teach's pointer buttons
are gone, and the only controls are in Settings → Help & support
(the "Copy support report" button, its quiet download link, and
Test camera connection), built by buildSupportCard.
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


class TestSupportConsolidation(HubCase):
    """Logging consolidation (owner, 2026-10-27): ONE home.

    Replaces TestHubSingleSection (the v1.12.34 hub layout) —
    a layout-change update, not a weakening: the singularity
    discipline is kept and widened. The Live "Diagnostics &
    downloads" hub is gone, Teach's two pointer buttons are
    gone, and every logging/report control lives in one card —
    Settings → Help & support, built by buildSupportCard like
    the AI-toggles card (non-form, appended to the settings
    host after the settings <form>). The bundle itself is
    unchanged: its contents, order, redaction and token gate
    stay pinned by the classes below.
    """
    def test_live_and_teach_carry_no_logging_controls(self):
        panes = self._panes(_PAGE_HTML)
        live = panes["live"]
        for gone in ('id="hub"', 'id="rundiag"', 'id="testconn"',
                     'id="bundle-download"', 'id="bundle-copy"',
                     'id="diagnostics"', 'id="hub-diag-state"',
                     'id="diagmsg"', 'id="bundlemsg"',
                     'id="frame-download"',
                     "Diagnostics &amp; downloads"):
            self.assertNotIn(gone, live, gone + " must leave Live")
        # The hub-era ids are gone from the whole page, and the
        # per-report buttons stay gone (v1.12.34 discipline).
        for gone in ('id="copyreport"', 'id="diagreport"',
                     'id="learningreport"', 'id="learn-copy-report"',
                     'id="hub-model"', 'id="hub-crash"',
                     'id="system"', 'id="learning"',
                     'id="rundiag"', 'id="testconn"',
                     'id="bundle-download"', 'id="bundle-copy"',
                     'id="hub"'):
            self.assertNotIn(gone, _PAGE_HTML, gone + " must be gone")
        # Teach: the pointer buttons are gone too — no jump
        # buttons, and no report buttons of its own.
        self.assertNotIn("Open Diagnostics", panes["teach"])
        self.assertNotIn("Open Diagnostics", _PAGE_HTML)
        self.assertNotIn('id="support-copy"', panes["teach"])
        # Live carries no model-download control of its own
        # (carried over from the hub test).
        self.assertNotIn("modeldownload", live)

    def test_support_card_is_the_one_home(self):
        # Exactly one of each support control in the whole page.
        # (The card's own id is a property assignment in
        # buildSupportCard — card.id = "support-card" — pinned
        # separately in the build test below.)
        for one in ('id="support-copy"',
                    'id="support-download"', 'id="support-testconn"',
                    'id="supportmsg"', 'id="support-connmsg"',
                    'id="support-diag-state"', 'id="diagnostics"',
                    'id="frame-download"'):
            self.assertEqual(_PAGE_HTML.count(one), 1, one)
        self.assertEqual(
            _PAGE_HTML.count('card.id = "support-card"'), 1)
        # The one button: a real button (never a submit), with
        # the plain label the owner approved.
        self.assertIn(
            '<button type="button" id="support-copy" '
            'class="savebtn">Copy support report</button>',
            _PAGE_HTML)
        # The quiet download link: same bundle, relative
        # (Ingress-safe), never absolute.
        self.assertIn(
            'id="support-download" href="api/diagnostics-bundle"',
            _PAGE_HTML)
        self.assertIn(">or download it as a file</a>", _PAGE_HTML)
        self.assertNotIn('href="/api/diagnostics-bundle"', _PAGE_HTML)
        # Evidence frame link rides along, unchanged.
        self.assertIn('id="frame-download" href="frame.jpg"', _PAGE_HTML)
        # Test camera connection lives in the same card.
        self.assertIn('id="support-testconn"', _PAGE_HTML)
        self.assertIn("Test camera connection", _PAGE_HTML)

    def test_card_built_like_ai_toggles_outside_the_form(self):
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn("function buildSupportCard(){", script)
        build = script.split("function buildSupportCard(){", 1)[1]
        build = build.split("function renderSettings", 1)[0]
        # Appended to the settings host, like the toggles card.
        self.assertIn('const host = $("settings");', build)
        self.assertIn("host.appendChild(card);", build)
        self.assertIn('card.id = "support-card"', build)
        self.assertIn('if (!host || $("support-card")) return;', build)
        # renderSettings builds it after the AI-toggles card,
        # which is itself built after the form markup is set —
        # the support card is the pane's last card, outside the
        # settings <form>, so a save can never clobber it.
        rs = script.split("function renderSettings(s){", 1)[1]
        self.assertLess(rs.index('host.innerHTML = parts.join("");'),
                        rs.index("buildAiTogglesCard();"))
        self.assertLess(rs.index("buildAiTogglesCard();"),
                        rs.index("buildSupportCard();"))
        form_region = rs.split('host.innerHTML = parts.join("");')[0]
        self.assertNotIn("support-card", form_region)

    def test_support_js_wiring_present(self):
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn("function renderSupport(s){", script)
        self.assertIn("async function copySupportReport(){", script)
        self.assertIn('api/diagnostics-bundle?token=', script)
        # Handlers bind at build time, in buildSupportCard.
        self.assertIn(
            'addEventListener("click", copySupportReport)', script)
        self.assertIn('addEventListener("click", testConnection)',
                      script)
        # The hub-era functions are gone.
        self.assertNotIn("function renderHub(", script)
        self.assertNotIn("async function copyBundle(", script)
        self.assertNotIn("async function runDiagnostics(", script)
        # Live-event wiring is untouched by the move.
        self.assertIn("function liveLog(kind, detail){", script)
        self.assertIn('api/live-event', script)

    def test_copy_flow_runs_checks_before_fetching_bundle(self):
        # The one tap must refresh the checks FIRST, so the
        # copied bundle is current: in copySupportReport, the
        # diagnostics/run POST precedes the bundle fetch.
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        flow = script.split("async function copySupportReport(){", 1)[1]
        flow = flow.split("async function postForm", 1)[0]
        self.assertLess(flow.index('postForm("diagnostics/run"'),
                        flow.index("api/diagnostics-bundle?token="))
        self.assertIn("navigator.clipboard", flow)
        self.assertIn("writeText", flow)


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
        from unittest.mock import patch
        with patch("webui.os.listdir", side_effect=FileNotFoundError):
            text = state.scan_timing_section()
        self.assertIn("reused the previous inference", text)
        self.assertIn("no frame yet", text)
        # Device visibility depends on the machine running the tests; the
        # report must state it rather than assuming this host has no GPU.
        self.assertIn("Render nodes visible to this container:", text)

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
