"""v1.10.0 integration: hourly history, timeline, feeding
("possible" only), manual log + confirm, camera test +
source-change history, inference reuse, quiet-hours config,
and the notify-only safety pin (again, for the new event type).
"""
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from activity import ActivityTracker
from config import ConfigError, load_config
from detector import Detection

UTC = timezone.utc
CLS = "bearded_dragon"
BASK = (0.75, 0.25)
FEED = (0.50, 0.75)
HIDE = (0.15, 0.75)


def base_time(hour=12, minute=0, second=0):
    return datetime(2026, 10, 24, hour, minute, second, tzinfo=UTC)


def make_tracker(**overrides):
    tmp = tempfile.mkdtemp()
    cfg = {
        "basking_zone": [0.55, 0.05, 0.95, 0.45],
        "hide_zone": [0.02, 0.55, 0.30, 0.95],
        "feed_zone": [0.40, 0.60, 0.60, 0.95],
        "basking_settle_seconds": 0,
        "hide_timeout_minutes": 30,
        "moving_motion_threshold": 0.02,
        "activity_gap_seconds": 300,
        "retention_days_observations": 14,
        "retention_days_summaries": 365,
        "feeding_settle_seconds": 60,
        "activity_db_path": os.path.join(tmp, "activity.db"),
        "export_dir": os.path.join(tmp, "exports"),
        "backup_dir": os.path.join(tmp, "backups"),
    }
    cfg.update(overrides)
    tracker = ActivityTracker(cfg)
    tracker._tmp = tmp
    return tracker


class TestHourlyAndTimeline(unittest.TestCase):
    def test_hourly_buckets_split_at_the_hour(self):
        tracker = make_tracker()
        try:
            t0 = base_time(11, 59, 0)
            tracker.observe(t0, CLS, BASK)
            tracker.observe(base_time(12, 1, 0), CLS, BASK)
            hourly = tracker.hourly_summary(CLS, "2026-10-24")
            by_hour = {h["hour"]: h for h in hourly}
            self.assertIn(11, by_hour)
            self.assertIn(12, by_hour)
            # 60s in hour 11, 60s in hour 12 (basking, settle=0).
            self.assertAlmostEqual(by_hour[11]["basking_s"], 60.0, delta=1.0)
            self.assertAlmostEqual(by_hour[12]["basking_s"], 60.0, delta=1.0)
        finally:
            tracker.close()

    def test_zone_enter_exit_are_recorded_once(self):
        tracker = make_tracker()
        try:
            tracker.observe(base_time(12, 0), CLS, BASK)
            # Second basking detection confirms the session
            # (settle=0): only then is the zone "entered".
            tracker.observe(base_time(12, 1), CLS, BASK)
            tracker.observe(base_time(12, 2), CLS, HIDE)
            timeline = tracker.timeline(CLS)
            kinds = [(e["type"], e["zone"]) for e in timeline]
            self.assertIn(("zone_enter", "basking"), kinds)
            self.assertIn(("zone_exit", "basking"), kinds)
            self.assertIn(("zone_enter", "hide"), kinds)
            # No duplicate enter for staying in the same zone.
            tracker.observe(base_time(12, 3), CLS, HIDE)
            timeline = tracker.timeline(CLS)
            enters = [e for e in timeline
                      if e["type"] == "zone_enter" and e["zone"] == "hide"]
            self.assertEqual(len(enters), 1)
        finally:
            tracker.close()

    def test_daily_trend_reads_summaries(self):
        tracker = make_tracker()
        try:
            tracker.observe(base_time(12, 0), CLS, BASK)
            tracker.observe(base_time(12, 1), CLS, BASK)
            trend = tracker.daily_trend(CLS, days=7)
            self.assertEqual(len(trend), 1)
            self.assertEqual(trend[0]["date"], "2026-10-24")
            self.assertGreater(trend[0]["basking_s"], 0)
        finally:
            tracker.close()

    def test_old_database_still_opens_and_gains_new_tables(self):
        # A pre-1.10.0 database: only sessions + daily_summaries.
        import sqlite3
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "activity.db")
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE sessions (id INTEGER PRIMARY KEY, class TEXT,"
                   " zone TEXT, start_ts REAL, end_ts REAL, duration_s REAL,"
                   " end_reason TEXT)")
        db.execute("CREATE TABLE daily_summaries (date TEXT, class TEXT,"
                   " basking_s REAL DEFAULT 0, hide_s REAL DEFAULT 0,"
                   " elsewhere_s REAL DEFAULT 0, unknown_s REAL DEFAULT 0,"
                   " active_s REAL DEFAULT 0, rest_s REAL DEFAULT 0,"
                   " basking_visits INTEGER DEFAULT 0, first_seen TEXT,"
                   " last_seen TEXT, PRIMARY KEY (date, class))")
        db.commit()
        db.close()
        cfg = {"activity_db_path": path, "feeding_settle_seconds": 60}
        tracker = ActivityTracker(cfg)
        try:
            tracker.observe(base_time(12, 0), CLS, BASK)
            self.assertEqual(tracker.hourly_summary(CLS), [])
            # feed_s column was migrated in; hourly table exists.
            self.assertIsInstance(tracker.timeline(CLS), list)
        finally:
            tracker.close()


class TestFeedingPossible(unittest.TestCase):
    def test_feed_dwell_fires_once_and_says_possible(self):
        tracker = make_tracker()
        try:
            events = tracker.observe(base_time(12, 0), CLS, FEED,
                                     confidence=0.9)
            self.assertEqual(
                [e for e in events if e["type"] == "feeding_possible"], [])
            events = tracker.observe(base_time(12, 1, 5), CLS, FEED,
                                     confidence=0.9)
            possible = [e for e in events if e["type"] == "feeding_possible"]
            self.assertEqual(len(possible), 1)
            self.assertIn("Possible", possible[0]["reason"])
            self.assertNotIn("ate", possible[0]["reason"].replace(
                "not proof Spike ate", ""))
            self.assertLessEqual(possible[0]["confidence"], 0.90)
            # Still in the feed zone: no second event.
            events = tracker.observe(base_time(12, 2, 5), CLS, FEED,
                                     confidence=0.9)
            self.assertEqual(
                [e for e in events if e["type"] == "feeding_possible"], [])
            # Timeline carries it, labelled possible.
            timeline = tracker.timeline(CLS)
            self.assertTrue(any(
                e["type"] == "feeding_possible" for e in timeline))
        finally:
            tracker.close()

    def test_short_feed_visit_fires_nothing(self):
        tracker = make_tracker()
        try:
            tracker.observe(base_time(12, 0), CLS, FEED, confidence=0.9)
            events = tracker.observe(base_time(12, 0, 30), CLS, BASK,
                                     confidence=0.9)
            self.assertEqual(
                [e for e in events if e["type"] == "feeding_possible"], [])
        finally:
            tracker.close()

    def test_manual_log_and_confirm_correct(self):
        tracker = make_tracker()
        try:
            entry_id = tracker.log_feeding(
                base_time(8, 0), source="manual", note="5 crickets")
            self.assertIsNotNone(entry_id)
            log = tracker.list_feeding_log()
            self.assertEqual(len(log), 1)
            self.assertEqual(log[0]["note"], "5 crickets")
            # Confirm / correct a possible-feeding event.
            tracker.observe(base_time(12, 0), CLS, FEED, confidence=0.9)
            tracker.observe(base_time(12, 1, 5), CLS, FEED, confidence=0.9)
            event = [e for e in tracker.timeline(CLS)
                     if e["type"] == "feeding_possible"][0]
            self.assertTrue(tracker.confirm_event(event["id"], "no"))
            self.assertEqual(
                [e for e in tracker.timeline(CLS)
                 if e["id"] == event["id"]][0]["verdict"], "no")
            self.assertFalse(tracker.confirm_event(999999, "yes"))
            self.assertFalse(tracker.confirm_event(event["id"], "maybe"))
        finally:
            tracker.close()


class TestConfigV110(unittest.TestCase):
    def test_new_defaults(self):
        cfg = load_config("/nonexistent/options.json")
        self.assertEqual(cfg["quiet_hours_start"], "")
        self.assertEqual(cfg["quiet_hours_end"], "")
        self.assertEqual(cfg["track_grace_seconds"], 30)
        self.assertEqual(cfg["feeding_settle_seconds"], 60)
        # feeding_possible is a KNOWN event but NOT on by default
        # (like activity_unusual) — the owner opts into it.
        self.assertNotIn("feeding_possible", cfg["notify_events"] or [])

    def test_quiet_hours_validated(self):
        def load_with(options):
            with tempfile.NamedTemporaryFile(
                    "w", suffix=".json", delete=False) as fh:
                json.dump(options, fh)
                path = fh.name
            try:
                return load_config(path)
            finally:
                os.unlink(path)
        self.assertEqual(
            load_with({"quiet_hours_start": "22:00",
                       "quiet_hours_end": "07:00"})["quiet_hours_start"],
            "22:00")
        with self.assertRaises(ConfigError):
            load_with({"quiet_hours_start": "22:00"})
        with self.assertRaises(ConfigError):
            load_with({"quiet_hours_start": "25:00",
                       "quiet_hours_end": "07:00"})
        with self.assertRaises(ConfigError):
            load_with({"track_grace_seconds": 1})
        with self.assertRaises(ConfigError):
            load_with({"feeding_settle_seconds": 5})

    def test_feeding_possible_is_a_known_notify_event(self):
        with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False) as fh:
            json.dump({"notify_events": ["feeding_possible"]}, fh)
            path = fh.name
        try:
            cfg = load_config(path)
        finally:
            os.unlink(path)
        self.assertIn("feeding_possible", cfg["notify_events"])


class TestCameraTestConnection(unittest.TestCase):
    def test_camera_connection_uses_rtsp_source(self):
        worker = TestWorkerV110()._worker(_FixedDetector())
        result = worker.test_camera_connection()
        self.assertTrue(result["ok"])
        self.assertIn("RTSP", result["detail"])
        self.assertEqual(result["cameras"], ["camera.terrarium"])

    def test_camera_connection_failure_is_plain(self):
        worker = TestWorkerV110()._worker(_FixedDetector())
        worker.rtsp_source._failed = True
        worker.rtsp_source.frame = None
        result = worker.test_camera_connection()
        self.assertFalse(result["ok"])
        self.assertIn("RTSP", result["detail"])
        self.assertEqual(result["cameras"], ["camera.terrarium"])


class TestWorkerV110(unittest.TestCase):
    """Source-change history, inference reuse, camera status."""

    def _worker(self, detector):
        import main as worker_main
        from ha_api import HAError
        from mqtt_pub import MqttPublisher
        from uncertain import UncertainFrameCollector

        tmp = tempfile.mkdtemp()
        cfg = {
            "camera_entity": "camera.terrarium",
            "confidence_threshold": 0.45,
            "uncertainty_low": 0.20,
            "analysis_width": 64,
            "scan_interval": 10,
            "heartbeat_interval": 60,
            "snapshot_dir": os.path.join(tmp, "snapshots"),
            "basking_zone": [0.55, 0.05, 0.95, 0.45],
            "hide_zone": [0.02, 0.55, 0.30, 0.95],
            "feed_zone": [0.40, 0.60, 0.60, 0.95],
            "basking_settle_seconds": 0,
            "activity_enabled": False,
            "live_stream_url":
                "rtsp://spikecam:secretpass@192.168.1.42:554/stream2",
            "audio_enabled": False,
            "audio_threshold": 0.08,
        }
        client = _FakeClient()
        pub = MqttPublisher(
            {"host": "core-mosquitto", "port": 1883, "username": "a",
             "password": "s", "use_tls": False},
            "camera.terrarium", ["bearded_dragon"], client=client,
            activity_enabled=False)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        collector = UncertainFrameCollector(
            os.path.join(tmp, "uncertain"), max_frames=10)
        worker = worker_main.Worker(
            cfg, _FakeHA(), detector, pub, collector,
            tracker=None, panel=_RecordingPanel(),
            rtsp_source=_FakeRtspSource())
        worker._tmp = tmp
        return worker

    def test_source_change_is_recorded_with_reason(self):
        # RTSP only (v1.11.0): the history tracks the frame
        # source — "rtsp" / "no frame". Frames come from the
        # fake RTSP source; the first good frame records
        # "rtsp", a second identical cycle adds none.
        worker = self._worker(_FixedDetector())
        try:
            worker.run_once()
            self.assertEqual(len(worker._source_history), 1)
            entry = worker._source_history[0]
            self.assertIsNone(entry["from"])
            self.assertEqual(entry["to"], "rtsp")
            self.assertIn("frame from rtsp", entry["reason"])
            # Same source again: no duplicate history entry.
            worker.run_once()
            self.assertEqual(len(worker._source_history), 1)
        finally:
            pass

    def test_inference_reuse_only_for_flagged_detectors(self):
        # A detector WITHOUT the reuse flag is re-run every cycle,
        # even on the identical frame (the existing tests rely on
        # this: same JPEG, changing fake detections).
        worker = self._worker(_CountingDetector())
        try:
            # Frames come from the fake RTSP source.
            worker.run_once()
            worker.run_once()
            self.assertEqual(worker.detector.calls, 2)
            self.assertEqual(worker._inference_reused, 0)
        finally:
            pass
        # A detector WITH the flag (real ONNX/NCNN) reuses.
        worker = self._worker(_ReusableDetector())
        try:
            worker.run_once()
            worker.run_once()
            self.assertEqual(worker.detector.calls, 1)
            self.assertEqual(worker._inference_reused, 1)
            self.assertEqual(worker._inference_runs, 1)
        finally:
            pass

    def test_diagnostics_run_reports_plainly(self):
        worker = self._worker(_FixedDetector())
        try:
            result = worker.run_diagnostics()
            self.assertIn("checks", result)
            self.assertIn("summary", result)
            ids = {c["id"] for c in result["checks"]}
            self.assertEqual(
                ids, {"frames", "model", "detection",
                      "mqtt", "storage", "activity", "audio",
                      # v1.12.0: the inference source is named.
                      "source"})
        finally:
            pass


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


class _FakeHA:
    def __init__(self):
        self.fail = False

    def get_state(self, entity_id):
        return {"state": "31.5", "attributes": {}}

    def notify(self, service, title, message):
        pass

    def list_camera_entities(self):
        return ["camera.terrarium"]


class _FakeRtspSource:
    """RtspSource stand-in: always delivers the fake JPEG."""

    source_kind = "rtsp"

    def __init__(self):
        self.frame = _jpeg()
        self.status = "listening"
        self.audio_status = "off"
        self.last_rms = None
        self.last_spike_at = None
        self.last_error = None
        self._seq = 0
        self._failed = False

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
        return True

    def stop(self):
        pass


_JPEG = None


def _jpeg():
    global _JPEG
    if _JPEG is None:
        from PIL import Image
        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
        _JPEG = buf.getvalue()
    return _JPEG


class _FixedDetector:
    mode = "model"
    class_names = ("bearded_dragon",)

    def detect(self, frame):
        return [Detection("bearded_dragon", 0.90, 0.60, 0.10, 0.85, 0.40)]


class _CountingDetector(_FixedDetector):
    def __init__(self):
        self.calls = 0

    def detect(self, frame):
        self.calls += 1
        return super().detect(frame)


class _ReusableDetector(_CountingDetector):
    reuse_on_identical_frame = True


class _RecordingPanel:
    def __init__(self):
        self.updates = []

    def update(self, **kwargs):
        self.updates.append(dict(kwargs))

    def add_event(self, kind, cls, at, snapshot=None):
        pass


class TestSafetyV110(unittest.TestCase):
    def test_notify_only_still_enforced(self):
        import ha_api
        self.assertEqual(ha_api.ALLOWED_SERVICE_DOMAINS, ("notify",))
        api = ha_api.HomeAssistantAPI(token="x")
        for domain in ("light", "switch", "climate", "fan"):
            with self.assertRaises(ha_api.HAError):
                api.call_service(domain, "turn_on", {})

    def test_panel_camera_status_values(self):
        # RTSP only (v1.11.0): camera_status is plain words
        # end to end, set by the worker — the panel never
        # derives it. A machine value handed in is translated
        # to plain words.
        from webui import PanelState
        state = PanelState("camera.terrarium", "model", "/tmp")
        self.assertEqual(state.status()["camera_status"],
                         "Connecting to RTSP stream")
        state.update(
            camera_status="RTSP stream unavailable — retrying",
            frame_failures=2,
            last_error="connection refused")
        self.assertEqual(state.status()["camera_status"],
                         "RTSP stream unavailable — retrying")
        self.assertEqual(state.status()["frame_failures"], 2)
        self.assertEqual(state.status()["camera_last_error"],
                         "connection refused")
        state.update(camera_status="connected")
        self.assertEqual(state.status()["camera_status"],
                         "Connected — receiving frames")

    def test_panel_diagnostics_and_feeding_routes(self):
        from webui import PanelState
        tracker = make_tracker()
        try:
            state = PanelState("camera.terrarium", "model", "/tmp",
                               tracker=tracker)
            ok, _msg = state.log_feeding("5 crickets at noon")
            self.assertTrue(ok)
            self.assertEqual(len(state.behaviour_history()["feeding_log"]), 1)
            report = state.diagnostics_report()
            self.assertIn("diagnostics report", report.lower())
            self.assertIn("not a veterinary diagnosis", report)
            full = state.full_report()
            self.assertIn("Diagnostics", full)
            self.assertIn("Behaviour history", full)
            self.assertIn("Feeding", full)
            self.assertIn("not a veterinary diagnosis", full)
        finally:
            tracker.close()


if __name__ == "__main__":
    unittest.main()
