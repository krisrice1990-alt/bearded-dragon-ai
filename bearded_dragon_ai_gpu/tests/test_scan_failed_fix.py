"""Scan-failed ProgrammingError fix (v1.12.52).

Owner live failure 2026-10-26 22:31 NDT, Teach tab: the pet
clearly visible in a fresh IR night frame, yet check-now
said "The immediate scan failed — nothing was registered.
Try again. (reason: scan_failed, detail: ProgrammingError)"
(with the reason text duplicated by the panel JS, see below).

Root cause, reproduced before the fix: ActivityTracker is
built in the worker thread (main()), but check-now runs
run_once() from the panel HTTP thread, and panel reports
call today_snapshot()/timeline() from that thread too.
sqlite3.connect() defaults to check_same_thread=True, so
any tracker DB use from the HTTP thread raised exactly
"SQLite objects created in a thread can only be used in
that same thread" — a ProgrammingError — and check-now
caught it as scan_failed, even though the pet was visible.

Fix: the tracker connection is opened with
check_same_thread=False and every public DB-touching
method runs under one RLock, so timed cycles, check-now
cycles and panel reads serialize on the same connection
instead of raising. Panel JS also no longer appends
"(reason: X)" when the message already carries a reason,
so a scan_failed message is shown once, with its detail,
never duplicated.
"""
import io
import os
import sys
import tempfile
import threading
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import main as worker_main
from activity import ActivityTracker
from detector import Detection
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector
from webui import _PAGE_HTML

SETTINGS = {"host": "core-mosquitto", "port": 1883,
            "username": "addons", "password": "secret", "use_tls": False}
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

    def __init__(self):
        self.frame = _jpeg()
        self._seq = 0

    def latest(self):
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return True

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


class ModelDetector:
    mode = "model"
    class_names = ("bearded_dragon",)

    def __init__(self, detections):
        self.detections = detections

    def detect(self, frame):
        return list(self.detections)


def _tracker(tmp):
    cfg = {"activity_db_path": os.path.join(tmp, "activity.db"),
           "export_dir": os.path.join(tmp, "exports"),
           "backup_dir": os.path.join(tmp, "backups"),
           "basking_zone": [0.55, 0.05, 0.95, 0.45],
           "hide_zone": [0.02, 0.55, 0.30, 0.95],
           "feed_zone": [0.40, 0.60, 0.60, 0.95]}
    return ActivityTracker(cfg)


class ScanFailedFixCase(unittest.TestCase):
    def test_tracker_cross_thread_observe_is_not_programming_error(self):
        # Pre-fix this raised ProgrammingError, the exact
        # exception type the owner saw at 22:31.
        with tempfile.TemporaryDirectory() as tmp:
            tracker = _tracker(tmp)
            errors = []

            def other_thread():
                try:
                    tracker.observe(datetime.now(timezone.utc),
                                    "bearded_dragon", (0.7, 0.2),
                                    camera_ok=True)
                    tracker.today_snapshot("bearded_dragon")
                except Exception as exc:  # noqa: BLE001
                    errors.append(exc)

            t = threading.Thread(target=other_thread)
            t.start()
            t.join()
            self.assertEqual(errors, [])

    def test_check_now_from_panel_thread_with_tracker_finds_spike(self):
        # The live shape: tracker built on the main thread,
        # check-now called from a different (panel HTTP) thread,
        # the pet visible at 0.90. Pre-fix: scan_failed /
        # ProgrammingError. Post-fix: found, presence ON.
        with tempfile.TemporaryDirectory() as tmp:
            client = FakeClient()
            pub = MqttPublisher(SETTINGS, "camera.terrarium",
                                ["bearded_dragon"], client=client)
            pub.connect()
            pub._on_connect(client, None, None, 0)
            collector = UncertainFrameCollector(
                os.path.join(tmp, "uncertain"), 10)
            cfg = dict(CFG, snapshot_dir=os.path.join(tmp, "snapshots"),
                       live_stream_url="rtsp://x:secretpass@192.0.2.42:554/s",
                       audio_enabled=False, audio_threshold=0.08)
            det = ModelDetector([Detection("bearded_dragon", 0.90,
                                            0.6, 0.3, 0.85, 0.6)])
            worker = worker_main.Worker(
                cfg, FakeHA(), det, pub, collector,
                tracker=_tracker(tmp), rtsp_source=FakeRtspSource())
            client.published.clear()
            results = []

            def panel_thread():
                results.append(worker.check_now())

            t = threading.Thread(target=panel_thread)
            t.start()
            t.join()
            self.assertEqual(len(results), 1)
            r = results[0]
            self.assertTrue(r["ok"], r)
            self.assertTrue(r["found"], r)
            self.assertNotEqual(r["reason"], "scan_failed")
            self.assertNotIn("ProgrammingError", r["message"])
            states = [p for top, p, _ in client.published
                      if top.endswith("/bearded_dragon/state")]
            self.assertIn("ON", states)

    def test_check_now_reason_is_not_duplicated_in_panel_js(self):
        # Worker/PanelState scan_failed messages already end
        # with "(reason: scan_failed, detail: X)"; the old JS
        # appended "(reason: scan_failed)" again, which is
        # the duplication in the owner's screenshot.
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn('includes("(reason:")', script)
        # The dedup guard must gate the append, not remove it:
        # messages without a reason still get one appended.
        self.assertIn('(reason: " + out.reason + ")"', script)


if __name__ == "__main__":
    unittest.main()
