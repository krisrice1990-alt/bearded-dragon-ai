"""Owner verdicts on uncertain frames (app/feedback.py).

Everything runs on fixture files in temp dirs — no real uncertain
or feedback directory is touched. The pins: listing is newest
first with only the metadata the collector actually encodes in its
filenames (timestamp + confidence, nothing invented), a verdict
files the picture under yes/ or no/ with one verdicts.jsonl line,
the original is removed ONLY after a successful copy + index (a
failure at either step keeps the original and files nothing), and
summary() counts awaiting/yes/no honestly, zeros included.
"""
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import feedback  # noqa: E402
from feedback import list_unanswered, record_verdict, summary  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0fake-jpeg-bytes"


class FeedbackCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        self.root = os.path.join(self._tmp.name, "feedback")
        os.makedirs(self.uncertain)

    def frame(self, name, content=JPEG, mtime=None):
        path = os.path.join(self.uncertain, name)
        with open(path, "wb") as fh:
            fh.write(content)
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def index_lines(self):
        path = os.path.join(self.root, "verdicts.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    def filed(self, verdict):
        folder = os.path.join(self.root, verdict)
        if not os.path.isdir(folder):
            return []
        return sorted(os.listdir(folder))


class TestListUnanswered(FeedbackCase):
    def test_newest_first_with_parsed_metadata(self):
        older = self.frame("uncertain_20261024-113000_0.30.jpg",
                           mtime=1_000_000)
        newer = self.frame("uncertain_20261024-113100_0.31.jpg",
                           mtime=2_000_000)
        out = list_unanswered(self.uncertain)
        self.assertEqual([e["path"] for e in out], [newer, older])
        self.assertEqual(out[0]["filename"],
                         "uncertain_20261024-113100_0.31.jpg")
        self.assertEqual(out[0]["timestamp"], "2026-10-24T11:31:00")
        self.assertEqual(out[0]["confidence"], 0.31)
        self.assertEqual(out[1]["timestamp"], "2026-10-24T11:30:00")
        self.assertEqual(out[1]["confidence"], 0.30)

    def test_collision_suffix_name_still_parses(self):
        self.frame("uncertain_20261024-113200_0.42_1.jpg", mtime=3_000_000)
        (entry,) = list_unanswered(self.uncertain)
        self.assertEqual(entry["timestamp"], "2026-10-24T11:32:00")
        self.assertEqual(entry["confidence"], 0.42)

    def test_unparseable_name_reports_none_never_invents(self):
        self.frame("uncertain_weird.jpg", mtime=1_000_000)
        (entry,) = list_unanswered(self.uncertain)
        self.assertIsNone(entry["timestamp"])
        self.assertIsNone(entry["confidence"])

    def test_exclusions(self):
        keep = self.frame("uncertain_20261024-113000_0.30.jpg",
                          mtime=1_000_000)
        # None of these is a saved uncertain frame.
        self.frame("snapshot_20261024-113000.jpg")
        self.frame("uncertain_20261024-113000_0.30.png")
        self.frame("uncertain_notes.txt")
        self.frame("notes.txt")
        os.makedirs(os.path.join(
            self.uncertain, "uncertain_20261024-113500_0.40.jpg"))
        out = list_unanswered(self.uncertain)
        self.assertEqual([e["path"] for e in out], [keep])

    def test_missing_or_empty_dir_is_empty_list(self):
        self.assertEqual(
            list_unanswered(os.path.join(self._tmp.name, "nope")), [])
        self.assertEqual(list_unanswered(self.uncertain), [])
        self.assertEqual(list_unanswered(""), [])


class TestRecordVerdict(FeedbackCase):
    def test_yes_files_picture_index_line_and_removes_original(self):
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        stored = record_verdict(src, "yes", self.root)
        self.assertEqual(
            stored,
            os.path.join(self.root, "yes",
                         "uncertain_20261024-113000_0.30.jpg"))
        with open(stored, "rb") as fh:
            self.assertEqual(fh.read(), JPEG)
        self.assertFalse(os.path.exists(src))  # never asked twice
        (line,) = self.index_lines()
        self.assertEqual(set(line),
                         {"ts", "source_frame", "verdict", "stored_as"})
        self.assertEqual(line["source_frame"], src)
        self.assertEqual(line["verdict"], "yes")
        self.assertEqual(line["stored_as"], stored)
        self.assertTrue(line["ts"])  # an actual timestamp was written

    def test_no_files_under_no(self):
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        stored = record_verdict(src, "no", self.root)
        self.assertEqual(os.path.dirname(stored),
                         os.path.join(self.root, "no"))
        self.assertEqual(self.filed("no"),
                         ["uncertain_20261024-113000_0.30.jpg"])
        self.assertEqual(self.filed("yes"), [])
        (line,) = self.index_lines()
        self.assertEqual(line["verdict"], "no")

    def test_each_answer_appends_one_index_line(self):
        first = self.frame("uncertain_20261024-113000_0.30.jpg")
        second = self.frame("uncertain_20261024-113100_0.31.jpg")
        record_verdict(first, "yes", self.root)
        record_verdict(second, "no", self.root)
        lines = self.index_lines()
        self.assertEqual(len(lines), 2)
        self.assertEqual([l["verdict"] for l in lines], ["yes", "no"])

    def test_collision_never_overwrites_existing_lesson(self):
        os.makedirs(os.path.join(self.root, "yes"))
        prior = os.path.join(self.root, "yes",
                             "uncertain_20261024-113000_0.30.jpg")
        with open(prior, "wb") as fh:
            fh.write(b"prior lesson")
        src = self.frame("uncertain_20261024-113000_0.30.jpg",
                         content=b"new lesson")
        stored = record_verdict(src, "yes", self.root)
        self.assertEqual(
            stored,
            os.path.join(self.root, "yes",
                         "uncertain_20261024-113000_0.30_1.jpg"))
        with open(prior, "rb") as fh:
            self.assertEqual(fh.read(), b"prior lesson")
        with open(stored, "rb") as fh:
            self.assertEqual(fh.read(), b"new lesson")
        self.assertFalse(os.path.exists(src))

    def test_unknown_verdict_rejected_and_frame_kept(self):
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        with self.assertRaises(ValueError):
            record_verdict(src, "maybe", self.root)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.index_lines(), [])
        self.assertFalse(os.path.exists(self.root))

    def test_missing_frame_raises_and_files_nothing(self):
        missing = os.path.join(self.uncertain,
                               "uncertain_20261024-113000_0.30.jpg")
        with self.assertRaises(FileNotFoundError):
            record_verdict(missing, "yes", self.root)
        self.assertEqual(self.index_lines(), [])
        self.assertEqual(self.filed("yes"), [])

    def test_copy_failure_keeps_original_and_files_nothing(self):
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        with mock.patch.object(feedback.shutil, "copyfile",
                               side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                record_verdict(src, "yes", self.root)
        self.assertTrue(os.path.exists(src))  # the frame is not lost
        self.assertEqual(self.filed("yes"), [])  # no partial copy
        self.assertEqual(self.index_lines(), [])  # and no index line

    def test_index_failure_keeps_original_and_rolls_back_copy(self):
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        os.makedirs(self.root)
        # verdicts.jsonl as a directory: the append must fail.
        os.makedirs(os.path.join(self.root, "verdicts.jsonl"))
        with self.assertRaises(OSError):
            record_verdict(src, "yes", self.root)
        self.assertTrue(os.path.exists(src))
        # The copied lesson was rolled back — no unindexed orphan.
        self.assertEqual(self.filed("yes"), [])


class TestSummary(FeedbackCase):
    def test_counts_awaiting_yes_and_no(self):
        self.frame("uncertain_20261024-113000_0.30.jpg")
        self.frame("uncertain_20261024-113100_0.31.jpg")
        answered = self.frame("uncertain_20261024-113200_0.32.jpg")
        record_verdict(answered, "yes", self.root)
        other = self.frame("uncertain_20261024-113300_0.33.jpg")
        record_verdict(other, "no", self.root)
        out = summary(self.root, self.uncertain)
        self.assertEqual(out, {"awaiting": 2, "yes": 1, "no": 1})

    def test_missing_dirs_count_as_zero(self):
        out = summary(os.path.join(self._tmp.name, "no-feedback"),
                      os.path.join(self._tmp.name, "no-uncertain"))
        self.assertEqual(out, {"awaiting": 0, "yes": 0, "no": 0})

    def test_default_roots_are_the_live_ones(self):
        # The brief's defaults: lessons under /share, unanswered
        # frames in the collector's /data dir. Pin them so a
        # careless edit cannot silently reroute training data.
        self.assertEqual(feedback.DEFAULT_FEEDBACK_ROOT,
                         "/share/animal_detector/feedback")
        self.assertEqual(feedback.DEFAULT_UNCERTAIN_DIR, "/data/uncertain")
        self.assertEqual(
            record_verdict.__defaults__, (feedback.DEFAULT_FEEDBACK_ROOT,))


if __name__ == "__main__":
    unittest.main()
