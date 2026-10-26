"""Full app report: PanelState.full_report() + GET /api/report.

The report is the owner's one-tap check: plain text covering
the whole app (detector + model fingerprint, camera,
presence/activity, zones, counts, non-secret settings, PC
health, MQTT, problems). These tests pin the whitelist
behaviour — above all that no secret value can ever appear
in it, even if the caller hands the panel an unmasked
setting — and the HTTP contract (GET serves it as text,
POST is refused like every other non-write path).
"""
import hashlib
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import PanelServer, PanelState  # noqa: E402

MODEL_BYTES = b"fake-model-bytes-for-sha-test"


class ReportCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        self.crashdir = os.path.join(self._tmp.name, "logs")
        for path in (self.snaps, self.uncertain, self.crashdir):
            os.makedirs(path)
        self.model_path = os.path.join(self._tmp.name, "model.onnx")
        with open(self.model_path, "wb") as fh:
            fh.write(MODEL_BYTES)
        self.model_sha = hashlib.sha256(MODEL_BYTES).hexdigest()

    def make_state(self, settings=None, activity_summary=None,
                   crash_log_dir=None):
        base = {
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
            "confidence_threshold": 0.45,
            "mqtt_host": "core-mosquitto",
            "mqtt_port": 1883,
            "mqtt_use_tls": False,
            "mqtt_username": "homeassistant",
            "mqtt_password": "SECRET-MQTT-PASSWORD",
            "live_stream_url": "SECRET-RTSP-URL",
            "discovery_prefix": "homeassistant",
            "activity_enabled": True,
            "model_path": self.model_path,
        }
        if settings:
            base.update(settings)
        return PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=base,
            crash_log_dir=(self.crashdir
                           if crash_log_dir is None else crash_log_dir),
            activity_summary=activity_summary)


class TestFullReport(ReportCase):
    def test_report_contains_all_sections(self):
        state = self.make_state(activity_summary=lambda: [{
            "class": "bearded_dragon", "date": "2026-10-24",
            "current_zone": "basking", "basking_minutes": 61.5,
            "hide_minutes": 0.0, "feed_minutes": 4.0,
            "elsewhere_minutes": 0.0, "unknown_minutes": 0.0,
            "basking_visits": 2, "first_seen": "2026-10-24T09:00:00",
            "last_seen": "2026-10-24T10:02:00",
            "baseline_basking_minutes": 55.0, "baseline_days": 14}])
        state.update(
            present={"bearded_dragon": True},
            confidence={"bearded_dragon": 0.9}, camera_ok=True)
        state.add_event("present", "bearded_dragon",
                        "2026-10-24T10:02:00+00:00")
        report = state.full_report()
        for section in ("Detector", "Camera", "Presence",
                        "Activity today", "Zones", "Counts",
                        "Settings (non-secret)", "PC health", "MQTT",
                        "Problems"):
            self.assertIn(section, report)
        self.assertIn("Bearded Dragon Detector — full report", report)
        self.assertIn("Video decode: CPU", report)
        self.assertIn("one of the camera's two stream slots", report)
        self.assertIn("Model SHA-256 on disk: " + self.model_sha, report)
        self.assertIn("bearded_dragon: seen (confidence 0.90)", report)
        self.assertIn("basking 61.5 min", report)
        self.assertIn("14-day baseline basking 55.0 min/day", report)
        self.assertIn("Broker: core-mosquitto:1883", report)
        self.assertIn("Presence events kept: 1", report)
        self.assertIn("None noted.", report)

    def test_report_shows_last_camera_error(self):
        # v1.9.3: when the camera is down, the report says WHY
        # (the proxy's answer), not just that it is offline —
        # the owner should not have to pull the add-on logs to
        # tell a dead camera from a broken proxy path.
        state = self.make_state()
        state.update(
            camera_ok=False, failures_today=10,
            camera_error="camera_proxy for camera.terrarium "
                         "returned HTTP 500")
        report = state.full_report()
        self.assertIn(
            "Camera last error: camera_proxy for camera.terrarium "
            "returned HTTP 500", report)
        state.update(camera_error=None)
        self.assertNotIn("Camera last error:", state.full_report())

    def test_report_never_prints_secrets(self):
        # Even with RAW secret values handed in (the caller
        # normally masks them first), the report must print
        # "set" / "not set" only — never the value itself.
        state = self.make_state(settings={
            "mqtt_password": "SECRET-MQTT-PASSWORD",
            "live_stream_url": "SECRET-RTSP-URL",
            "some_api_token": "SECRET-TOKEN-VALUE"})
        report = state.full_report()
        for sentinel in ("SECRET-MQTT-PASSWORD", "SECRET-RTSP-URL",
                         "SECRET-TOKEN-VALUE"):
            self.assertNotIn(sentinel, report)
        self.assertIn("mqtt_password: set", report)
        self.assertIn("live_stream_url: set", report)
        self.assertIn("some_api_token: set", report)
        # The per-boot form token must never appear either.
        self.assertNotIn("form_token", report)
        self.assertNotIn(state.form_token, report)

    def test_report_unset_secrets_print_not_set(self):
        state = self.make_state(settings={
            "mqtt_password": "", "live_stream_url": ""})
        report = state.full_report()
        self.assertIn("mqtt_password: not set", report)
        self.assertIn("live_stream_url: not set", report)

    def test_report_model_missing_says_unavailable(self):
        state = self.make_state(settings={
            "model_path": os.path.join(self._tmp.name, "nope.onnx")})
        report = state.full_report()
        self.assertIn("Model SHA-256 on disk: unavailable", report)
        self.assertNotIn("Model matches the pinned download", report)

    def test_report_model_mismatch_is_plain(self):
        # The test model is not the pinned v1 download: the
        # report must say so plainly, not claim a match.
        state = self.make_state()
        report = state.full_report()
        self.assertIn("Model matches the pinned download: no", report)

    def test_report_crash_names_only(self):
        with open(os.path.join(
                self.crashdir, "crash_20261024_120000.log"), "w") as fh:
            fh.write("SECRET-CRASH-CONTENT\ntraceback here\n")
        with open(os.path.join(
                self.crashdir,
                "crash_20261023_090000.log.reported"), "w") as fh:
            fh.write("old report\n")
        state = self.make_state()
        report = state.full_report()
        self.assertIn("crash_20261024_120000.log", report)
        self.assertIn("crash_20261023_090000.log.reported", report)
        self.assertNotIn("SECRET-CRASH-CONTENT", report)
        self.assertNotIn("traceback here", report)

    def test_report_crash_folder_absent_says_so(self):
        state = self.make_state(crash_log_dir="")
        report = state.full_report()
        self.assertIn("Crash report folder is not available", report)

    def test_report_activity_off_says_so(self):
        state = self.make_state(settings={"activity_enabled": False})
        report = state.full_report()
        self.assertIn("Activity tracking is off", report)

    def test_report_activity_callable_failure_degrades(self):
        def boom():
            raise RuntimeError("db gone")

        state = self.make_state(activity_summary=boom)
        report = state.full_report()
        self.assertIn("Activity today", report)
        self.assertIn("no activity data is available", report)
        self.assertIn("Detector", report)

    def test_report_problems_list_camera_and_failures(self):
        state = self.make_state()
        state.update(camera_ok=False, failures_today=3)
        report = state.full_report()
        self.assertIn("Camera is offline", report)
        self.assertIn("Camera failures today: 3", report)
        self.assertNotIn("None noted.", report)


class TestReportHttp(ReportCase):
    def setUp(self):
        super().setUp()
        self.state = self.make_state()
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def test_api_report_serves_text(self):
        code, body, headers = self.fetch("/api/report")
        self.assertEqual(code, 200)
        self.assertIn("text/plain", headers.get("Content-Type", ""))
        text = body.decode("utf-8")
        self.assertIn("Bearded Dragon Detector — full report", text)
        self.assertIn("Detector", text)
        self.assertNotIn("SECRET-MQTT-PASSWORD", text)

    def test_api_report_post_refused(self):
        code, _, _ = self.fetch("/api/report", method="POST", data=b"{}")
        self.assertEqual(code, 405)


if __name__ == "__main__":
    unittest.main()
