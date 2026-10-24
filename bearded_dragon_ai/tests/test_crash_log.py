"""Crash reports: written on a fatal crash, pruned, surfaced once."""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from config import load_config


def boom():
    try:
        raise RuntimeError("kaboom for test")
    except RuntimeError as exc:
        return exc


class FakeHA:
    def __init__(self):
        self.notes = []

    def notify(self, service, title, message):
        self.notes.append((service, title, message))


class TestCrashLog(unittest.TestCase):
    def test_write_crash_log_contains_traceback(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = worker_main.write_crash_log(tmp, boom())
            self.assertIsNotNone(path)
            with open(path) as fh:
                text = fh.read()
            self.assertIn("RuntimeError: kaboom for test", text)
            self.assertIn("Traceback", text)

    def test_prune_keeps_newest(self):
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(5):
                p = os.path.join(tmp, f"crash_2026010{i}_000000.log")
                with open(p, "w") as fh:
                    fh.write("x")
            worker_main.write_crash_log(tmp, boom(), keep=3)
            left = [f for f in os.listdir(tmp) if f.startswith("crash_")]
            self.assertEqual(len(left), 3)

    def test_report_flow_notifies_once_and_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = worker_main.write_crash_log(tmp, boom())
            ha = FakeHA()
            cfg = {
                "crash_log_dir": tmp,
                "notify_service": "notify.mobile_app_phone",
                "notify_events": ["crash"],
            }
            worker_main.report_previous_crashes(cfg, ha)
            self.assertEqual(len(ha.notes), 1)
            self.assertIn("crash", ha.notes[0][1].lower())
            self.assertIn("kaboom for test", ha.notes[0][2])
            # Marked reported: a second start stays silent.
            self.assertEqual(worker_main.unreported_crash_logs(tmp), [])
            worker_main.report_previous_crashes(cfg, ha)
            self.assertEqual(len(ha.notes), 1)
            self.assertTrue(os.path.exists(path + ".reported"))

    def test_report_without_notify_service_still_marks(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker_main.write_crash_log(tmp, boom())
            cfg = {"crash_log_dir": tmp, "notify_service": "", "notify_events": []}
            worker_main.report_previous_crashes(cfg, FakeHA())
            self.assertEqual(worker_main.unreported_crash_logs(tmp), [])

    def test_crash_is_a_known_notify_event(self):
        import json

        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as fh:
            json.dump(
                {"camera_entity": "camera.x", "notify_events": ["crash"]}, fh
            )
            path = fh.name
        try:
            cfg = load_config(path)
        finally:
            os.unlink(path)
        self.assertIn("crash", cfg["notify_events"])
        self.assertEqual(cfg["crash_log_dir"], "/share/animal_detector/logs")


if __name__ == "__main__":
    unittest.main()
