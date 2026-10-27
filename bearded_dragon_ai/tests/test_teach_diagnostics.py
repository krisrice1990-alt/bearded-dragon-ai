"""Teach-to-phone diagnostics line (teach contract v1, SPEC §9).

The teach check is additive and conditional: a diagnostics
state with no teach_phone entry produces exactly the checks it
always did; with the stats attached, one informational check
summarises published/awaiting, answers filed from the phone,
and the skip counters (oversize / orientation / bad image).
"""
import os
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from diagnostics import run_checks  # noqa: E402

BASE_STATE = {"audio_enabled": False}


def teach_check(state):
    for check in run_checks(state):
        if check["id"] == "teach_phone":
            return check
    return None


class TestTeachDiagnostics(unittest.TestCase):
    def test_no_teach_state_no_teach_check(self):
        self.assertIsNone(teach_check(dict(BASE_STATE)))
        self.assertIsNone(teach_check({}))

    def test_teach_check_summarises_stats(self):
        state = dict(BASE_STATE)
        state["teach_phone"] = {
            "awaiting": 7, "published": 5, "answers_filed": 3,
            "skipped_oversize": 1, "skipped_orientation": 1,
            "skipped_bad_image": 0, "sync_passes": 9,
            "last_sync_at": "2026-10-27T08:00:00-02:30",
            "last_answer_at": None,
        }
        check = teach_check(state)
        self.assertIsNotNone(check)
        self.assertEqual(check["status"], "ok")
        self.assertIn("5 of 7", check["detail"])
        self.assertIn("3 answers filed from the phone", check["detail"])
        self.assertIn("too large to send", check["detail"])
        self.assertIn("rotation tag (panel-only)", check["detail"])

    def test_teach_check_without_skips_has_no_skip_sentence(self):
        state = dict(BASE_STATE)
        state["teach_phone"] = {
            "awaiting": 0, "published": 0, "answers_filed": 0,
            "skipped_oversize": 0, "skipped_orientation": 0,
            "skipped_bad_image": 0,
        }
        check = teach_check(state)
        self.assertIsNotNone(check)
        self.assertNotIn("Skipped:", check["detail"])


if __name__ == "__main__":
    unittest.main()
