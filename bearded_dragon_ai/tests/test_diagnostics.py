"""v1.10.0: diagnostics, quiet hours, alert dedup (app/diagnostics.py)."""
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from diagnostics import (AlertDedup, diagnostics_summary, in_quiet_hours,
                         quiet_hours_valid, run_checks)

UTC = timezone.utc


def at(hour, minute=0):
    return datetime(2026, 10, 24, hour, minute, tzinfo=UTC)


class TestQuietHours(unittest.TestCase):
    def test_blank_is_never_quiet(self):
        self.assertFalse(in_quiet_hours(at(23), "", ""))
        self.assertFalse(in_quiet_hours(at(23), None, None))

    def test_daytime_window(self):
        self.assertTrue(in_quiet_hours(at(23, 30), "22:00", "07:00"))
        self.assertTrue(in_quiet_hours(at(2), "22:00", "07:00"))
        self.assertFalse(in_quiet_hours(at(12), "22:00", "07:00"))
        self.assertFalse(in_quiet_hours(at(7), "22:00", "07:00"))
        self.assertTrue(in_quiet_hours(at(22), "22:00", "07:00"))

    def test_same_day_window(self):
        self.assertTrue(in_quiet_hours(at(13), "12:00", "14:00"))
        self.assertFalse(in_quiet_hours(at(15), "12:00", "14:00"))

    def test_validation(self):
        self.assertEqual(quiet_hours_valid("", ""), (True, None))
        self.assertEqual(quiet_hours_valid("22:00", "07:00"), (True, None))
        ok, err = quiet_hours_valid("22:00", "")
        self.assertFalse(ok)
        self.assertIn("both", err)
        ok, _err = quiet_hours_valid("25:00", "07:00")
        self.assertFalse(ok)
        ok, _err = quiet_hours_valid("10pm", "07:00")
        self.assertFalse(ok)


class TestAlertDedup(unittest.TestCase):
    def test_first_sends_repeat_suppressed_then_rearmed(self):
        dedup = AlertDedup(cooldown_s=3600.0, clock=lambda: 1000.0)
        self.assertTrue(dedup.should_send("feeding_possible:bearded_dragon"))
        self.assertFalse(dedup.should_send("feeding_possible:bearded_dragon"))
        dedup.clear("feeding_possible:bearded_dragon")
        self.assertTrue(dedup.should_send("feeding_possible:bearded_dragon"))

    def test_cooldown_expiry_sends_again(self):
        now = [1000.0]
        dedup = AlertDedup(cooldown_s=60.0, clock=lambda: now[0])
        self.assertTrue(dedup.should_send("x"))
        self.assertFalse(dedup.should_send("x"))
        now[0] += 61.0
        self.assertTrue(dedup.should_send("x"))

    def test_different_keys_are_independent(self):
        dedup = AlertDedup(cooldown_s=3600.0, clock=lambda: 1000.0)
        self.assertTrue(dedup.should_send("a"))
        self.assertTrue(dedup.should_send("b"))


class TestRunChecks(unittest.TestCase):
    def test_all_ok(self):
        checks = run_checks({
            "frigate_url": "http://ccab4aaf-frigate:5000",
            "frigate_camera": "spikecam", "frigate_reachable": True,
            "frame_source": "frigate",
            "frame_at": "2026-10-24T12:00:00+00:00", "stale": False,
            "camera_ok": True, "model_loaded": True,
            "model_path": "/share/animal_detector/bearded_dragon.onnx",
            "model_sha_matches": True,
            "last_detection_at": "2026-10-24T11:59:00+00:00",
            "mqtt_connected": True, "storage_free_mb": 5000.0,
            "storage_path": "/share", "activity_enabled": True,
            "activity_db_ok": True,
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["frigate"]["status"], "ok")
        self.assertEqual(by_id["frames"]["status"], "ok")
        self.assertEqual(by_id["model"]["status"], "ok")
        self.assertEqual(by_id["detection"]["status"], "ok")
        self.assertEqual(by_id["mqtt"]["status"], "ok")
        self.assertEqual(by_id["storage"]["status"], "ok")
        self.assertEqual(by_id["activity"]["status"], "ok")
        self.assertEqual(diagnostics_summary(checks), "all checks ok")

    def test_failures_say_why(self):
        checks = run_checks({
            "frigate_url": "http://ccab4aaf-frigate:5000",
            "frigate_camera": "spikecam", "frigate_reachable": False,
            "frigate_error": "connection refused",
            "camera_ok": False, "camera_error": "HTTP 500",
            "model_loaded": True, "model_sha_matches": False,
            "mqtt_connected": False, "storage_free_mb": 50.0,
            "activity_enabled": True, "activity_db_ok": False,
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["frigate"]["status"], "fail")
        self.assertIn("connection refused", by_id["frigate"]["detail"])
        self.assertEqual(by_id["frames"]["status"], "fail")
        self.assertIn("HTTP 500", by_id["frames"]["detail"])
        self.assertEqual(by_id["model"]["status"], "fail")
        self.assertIn("does NOT match", by_id["model"]["detail"])
        self.assertEqual(by_id["mqtt"]["status"], "fail")
        self.assertEqual(by_id["storage"]["status"], "fail")
        self.assertEqual(by_id["activity"]["status"], "fail")
        self.assertIn("failing", diagnostics_summary(checks))

    def test_missing_facts_are_unknown_not_invented(self):
        checks = run_checks({})
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["frigate"]["status"], "warn")
        self.assertEqual(by_id["frames"]["status"], "warn")
        self.assertEqual(by_id["model"]["status"], "warn")
        self.assertEqual(by_id["detection"]["status"], "warn")
        self.assertEqual(by_id["mqtt"]["status"], "warn")
        self.assertEqual(by_id["storage"]["status"], "warn")

    def test_stale_frame_is_a_failure_not_a_still_animal(self):
        checks = run_checks({
            "camera_ok": True, "stale": True,
            "frame_at": "2026-10-24T12:00:00+00:00",
        })
        by_id = {c["id"]: c for c in checks}
        self.assertEqual(by_id["frames"]["status"], "fail")
        self.assertIn("stale", by_id["frames"]["detail"])


if __name__ == "__main__":
    unittest.main()
