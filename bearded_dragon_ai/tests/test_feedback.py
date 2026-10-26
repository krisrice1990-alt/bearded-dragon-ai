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
        # v1.6.0: the image lands with an EMPTY label file beside
        # it — a training-ready negative example.
        self.assertEqual(self.filed("no"),
                         ["uncertain_20261024-113000_0.30.jpg",
                          "uncertain_20261024-113000_0.30.txt"])
        label = os.path.join(
            self.root, "no", "uncertain_20261024-113000_0.30.txt")
        with open(label, "rb") as fh:
            self.assertEqual(fh.read(), b"")
        self.assertEqual(self.filed("yes"), [])
        (line,) = self.index_lines()
        self.assertEqual(line["verdict"], "no")

    def test_yes_files_no_label_file(self):
        # Only negatives and boxed lessons carry label files; a
        # plain "yes" is an image-only lesson, as before v1.6.0.
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        record_verdict(src, "yes", self.root)
        self.assertEqual(self.filed("yes"),
                         ["uncertain_20261024-113000_0.30.jpg"])

    def test_no_index_failure_rolls_back_image_and_label(self):
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        os.makedirs(self.root)
        # verdicts.jsonl as a directory: the index append fails,
        # and BOTH halves of the negative pair (image + empty
        # label) are rolled back; the original stays for a retry.
        os.makedirs(os.path.join(self.root, "verdicts.jsonl"))
        with self.assertRaises(OSError):
            record_verdict(src, "no", self.root)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("no"), [])

    def test_remove_source_false_keeps_the_original(self):
        # The snapshot-ask path: the lesson is a copy and the
        # pictured file (a gallery snapshot) stays where it was.
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        stored = record_verdict(src, "yes", self.root,
                                remove_source=False)
        self.assertTrue(os.path.exists(stored))
        self.assertTrue(os.path.exists(src))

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


def parse_yolo_label(path):
    """Parse a YOLO label file back: [(class, xc, yc, w, h)]."""
    with open(path, encoding="utf-8") as fh:
        lines = [line.split() for line in fh if line.strip()]
    return [(int(p[0]),) + tuple(float(v) for v in p[1:]) for p in lines]


class TestRecordBoxed(FeedbackCase):
    """Draw-the-box lessons (v1.6.0): image + YOLO label in
    boxed/, the index line gains the box, formats round-trip."""

    BOX = [0.10, 0.20, 0.50, 0.60]  # xc .30, yc .40, w .40, h .40

    def test_boxed_files_image_label_index_and_removes_original(self):
        from feedback import record_boxed

        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        stored = record_boxed(src, self.BOX, self.root)
        self.assertEqual(
            stored,
            os.path.join(self.root, "boxed",
                         "uncertain_20261024-113000_0.30.jpg"))
        with open(stored, "rb") as fh:
            self.assertEqual(fh.read(), JPEG)
        self.assertFalse(os.path.exists(src))  # never asked twice
        label = os.path.join(
            self.root, "boxed", "uncertain_20261024-113000_0.30.txt")
        (parsed,) = parse_yolo_label(label)
        self.assertEqual(parsed[0], 0)  # the labelmap's primary class
        self.assertAlmostEqual(parsed[1], 0.30)
        self.assertAlmostEqual(parsed[2], 0.40)
        self.assertAlmostEqual(parsed[3], 0.40)
        self.assertAlmostEqual(parsed[4], 0.40)
        (line,) = self.index_lines()
        self.assertEqual(line["verdict"], "boxed")
        self.assertEqual(line["stored_as"], stored)
        self.assertEqual(line["label_file"], label)
        self.assertEqual(line["box"], self.BOX)
        self.assertEqual(line["source_frame"], src)

    def test_boxed_label_line_round_trips_through_yolo_format(self):
        from feedback import record_boxed, yolo_label_line

        line = yolo_label_line([0.0, 0.0, 1.0, 1.0])
        parts = line.split()
        self.assertEqual(len(parts), 5)
        self.assertEqual(parts[0], "0")
        self.assertEqual([float(v) for v in parts[1:]],
                         [0.5, 0.5, 1.0, 1.0])
        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        record_boxed(src, [0.25, 0.25, 0.75, 0.75], self.root)
        label = os.path.join(
            self.root, "boxed", "uncertain_20261024-113000_0.30.txt")
        with open(label, encoding="utf-8") as fh:
            self.assertEqual(fh.read().strip(),
                             yolo_label_line([0.25, 0.25, 0.75, 0.75]))

    def test_boxed_normalizes_reversed_and_out_of_frame_drags(self):
        from feedback import record_boxed

        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        # Dragged bottom-right to top-left, past the frame edges:
        # clamped to 0..1 and corner-ordered server-side.
        stored = record_boxed(src, [1.20, 0.90, 0.30, -0.05], self.root)
        label = os.path.splitext(stored)[0] + ".txt"
        (parsed,) = parse_yolo_label(label)
        self.assertAlmostEqual(parsed[1], 0.65)   # (0.30+1.00)/2
        self.assertAlmostEqual(parsed[2], 0.45)   # (0.00+0.90)/2
        self.assertAlmostEqual(parsed[3], 0.70)
        self.assertAlmostEqual(parsed[4], 0.90)
        (line,) = self.index_lines()
        self.assertEqual(line["box"], [0.30, 0.0, 1.0, 0.90])

    def test_boxed_too_small_rejected_and_files_nothing(self):
        from feedback import record_boxed

        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        for bad in ([0.40, 0.40, 0.405, 0.60],   # too narrow
                    [0.40, 0.40, 0.60, 0.405],   # too short
                    [0.40, 0.40, 0.40, 0.40],    # a point
                    "not-a-box",
                    [0.1, 0.2, 0.3]):
            with self.assertRaises(ValueError, msg=repr(bad)):
                record_boxed(src, bad, self.root)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("boxed"), [])
        self.assertEqual(self.index_lines(), [])

    def test_boxed_missing_frame_raises_and_files_nothing(self):
        from feedback import record_boxed

        missing = os.path.join(self.uncertain,
                               "uncertain_20261024-113000_0.30.jpg")
        with self.assertRaises(FileNotFoundError):
            record_boxed(missing, self.BOX, self.root)
        self.assertEqual(self.filed("boxed"), [])
        self.assertEqual(self.index_lines(), [])

    def test_boxed_index_failure_rolls_back_image_and_label(self):
        from feedback import record_boxed

        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        os.makedirs(self.root)
        os.makedirs(os.path.join(self.root, "verdicts.jsonl"))
        with self.assertRaises(OSError):
            record_boxed(src, self.BOX, self.root)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("boxed"), [])

    def test_boxed_collision_never_overwrites_a_lesson_pair(self):
        from feedback import record_boxed

        first = self.frame("uncertain_20261024-113000_0.30.jpg",
                           content=b"first")
        record_boxed(first, self.BOX, self.root)
        second = self.frame("uncertain_20261024-113000_0.30.jpg",
                            content=b"second")
        stored = record_boxed(second, self.BOX, self.root)
        self.assertTrue(stored.endswith("_1.jpg"))
        self.assertTrue(os.path.exists(os.path.splitext(stored)[0] + ".txt"))
        with open(stored, "rb") as fh:
            self.assertEqual(fh.read(), b"second")


class TestRecordBytes(FeedbackCase):
    """Lessons from a frozen live frame (bytes, no source file)."""

    NAME = "live_20261024-120000.jpg"

    def test_verdict_bytes_yes(self):
        from feedback import record_verdict_bytes

        stored = record_verdict_bytes(JPEG, self.NAME, "yes", self.root)
        self.assertEqual(stored, os.path.join(self.root, "yes", self.NAME))
        with open(stored, "rb") as fh:
            self.assertEqual(fh.read(), JPEG)
        (line,) = self.index_lines()
        self.assertEqual(line["verdict"], "yes")
        self.assertEqual(line["source_frame"], self.NAME)

    def test_verdict_bytes_no_gets_empty_label(self):
        from feedback import record_verdict_bytes

        stored = record_verdict_bytes(JPEG, self.NAME, "no", self.root)
        label = os.path.splitext(stored)[0] + ".txt"
        self.assertTrue(os.path.exists(label))
        with open(label, "rb") as fh:
            self.assertEqual(fh.read(), b"")

    def test_boxed_bytes_files_pair_and_box(self):
        from feedback import record_boxed_bytes

        stored = record_boxed_bytes(
            JPEG, self.NAME, [0.10, 0.20, 0.50, 0.60], self.root)
        self.assertEqual(os.path.dirname(stored),
                         os.path.join(self.root, "boxed"))
        (parsed,) = parse_yolo_label(os.path.splitext(stored)[0] + ".txt")
        self.assertEqual(parsed[0], 0)
        self.assertAlmostEqual(parsed[1], 0.30)
        (line,) = self.index_lines()
        self.assertEqual(line["verdict"], "boxed")
        self.assertEqual(line["box"], [0.10, 0.20, 0.50, 0.60])

    def test_bytes_reject_bad_names_and_empty_data(self):
        from feedback import record_boxed_bytes, record_verdict_bytes

        for bad_name in ("../evil.jpg", "sub/dir.jpg", "", ".."):
            with self.assertRaises(ValueError, msg=bad_name):
                record_verdict_bytes(JPEG, bad_name, "yes", self.root)
        with self.assertRaises(ValueError):
            record_verdict_bytes(b"", self.NAME, "yes", self.root)
        with self.assertRaises(ValueError):
            record_verdict_bytes(JPEG, self.NAME, "maybe", self.root)
        with self.assertRaises(ValueError):
            record_boxed_bytes(JPEG, self.NAME, [0.1, 0.1, 0.105, 0.5],
                               self.root)
        self.assertEqual(self.index_lines(), [])
        self.assertEqual(self.filed("yes"), [])
        self.assertEqual(self.filed("boxed"), [])


class TestListLessons(FeedbackCase):
    """Lessons you've given (v1.9.0): list_lessons reads the
    store (verdicts.jsonl + filed pictures) newest first,
    capped with an honest total, display only — no undo, no
    writes, and a lesson whose picture is gone is not listed."""

    def test_newest_first_with_boxed_box_and_source(self):
        from feedback import list_lessons, record_boxed

        first = self.frame("uncertain_20261024-113000_0.30.jpg")
        record_verdict(first, "yes", self.root)
        second = self.frame("uncertain_20261024-113100_0.31.jpg")
        record_boxed(second, [0.10, 0.20, 0.50, 0.60], self.root)
        lessons, total = list_lessons(self.root)
        self.assertEqual(total, 2)
        self.assertEqual(
            [l["stored_name"] for l in lessons],
            ["uncertain_20261024-113100_0.31.jpg",
             "uncertain_20261024-113000_0.30.jpg"])
        self.assertEqual(lessons[0]["verdict"], "boxed")
        self.assertEqual(lessons[0]["box"], [0.10, 0.20, 0.50, 0.60])
        self.assertEqual(lessons[0]["source_frame"], second)
        self.assertEqual(lessons[1]["verdict"], "yes")
        self.assertIsNone(lessons[1]["box"])
        self.assertTrue(all(l["ts"] for l in lessons))

    def test_snapshot_lesson_source_is_the_snapshot_path(self):
        from feedback import list_lessons

        # A snapshot lesson is filed as a copy with the
        # snapshot's path as its recorded source — the mark
        # that distinguishes it in the list.
        snap = os.path.join(self._tmp.name, "snapshots",
                            "20261024_113052_bearded_dragon.jpg")
        os.makedirs(os.path.dirname(snap))
        with open(snap, "wb") as fh:
            fh.write(JPEG)
        record_verdict(snap, "no", self.root, remove_source=False)
        lessons, total = list_lessons(self.root)
        self.assertEqual(total, 1)
        self.assertEqual(lessons[0]["source_frame"], snap)
        self.assertEqual(lessons[0]["verdict"], "no")

    def test_cap_and_total(self):
        from feedback import list_lessons, record_verdict_bytes

        for i in range(7):
            record_verdict_bytes(
                JPEG, f"live_20261024-12000{i}.jpg", "yes", self.root)
        lessons, total = list_lessons(self.root, limit=3)
        self.assertEqual(total, 7)
        self.assertEqual(len(lessons), 3)
        self.assertEqual(lessons[0]["stored_name"],
                         "live_20261024-120006.jpg")
        all_lessons, _ = list_lessons(self.root, limit=None)
        self.assertEqual(len(all_lessons), 7)
        self.assertEqual(feedback.LESSONS_CAP, 20)

    def test_skips_malformed_missing_and_unknown(self):
        from feedback import list_lessons

        good = self.frame("uncertain_20261024-113000_0.30.jpg")
        record_verdict(good, "yes", self.root)
        index = os.path.join(self.root, "verdicts.jsonl")
        with open(index, "a", encoding="utf-8") as fh:
            fh.write("not json\n")
            fh.write(json.dumps({
                "ts": "2026-10-24T12:00:00", "verdict": "maybe",
                "stored_as": "/x/y.jpg",
                "source_frame": "z"}) + "\n")
            fh.write(json.dumps({
                "ts": "2026-10-24T12:01:00", "verdict": "yes",
                "stored_as": os.path.join(self.root, "yes", "gone.jpg"),
                "source_frame": "z"}) + "\n")
            fh.write(json.dumps(["not", "a", "dict"]) + "\n")
        lessons, total = list_lessons(self.root)
        self.assertEqual(total, 1)
        self.assertEqual(lessons[0]["verdict"], "yes")

    def test_missing_index_is_empty_never_error(self):
        from feedback import list_lessons

        self.assertEqual(
            list_lessons(os.path.join(self._tmp.name, "nope")), ([], 0))
        self.assertEqual(list_lessons(self.root), ([], 0))

    def test_display_only_writes_nothing(self):
        from feedback import list_lessons

        src = self.frame("uncertain_20261024-113000_0.30.jpg")
        record_verdict(src, "yes", self.root)
        index = os.path.join(self.root, "verdicts.jsonl")
        with open(index, "rb") as fh:
            before = fh.read()
        list_lessons(self.root)
        with open(index, "rb") as fh:
            self.assertEqual(fh.read(), before)
        self.assertEqual(
            self.filed("yes"), ["uncertain_20261024-113000_0.30.jpg"])


class TestSummary(FeedbackCase):
    def test_counts_awaiting_yes_and_no(self):
        self.frame("uncertain_20261024-113000_0.30.jpg")
        self.frame("uncertain_20261024-113100_0.31.jpg")
        answered = self.frame("uncertain_20261024-113200_0.32.jpg")
        record_verdict(answered, "yes", self.root)
        other = self.frame("uncertain_20261024-113300_0.33.jpg")
        record_verdict(other, "no", self.root)
        out = summary(self.root, self.uncertain)
        self.assertEqual(out, {"awaiting": 2, "yes": 1, "no": 1, "boxed": 0,
                            "boxed_per_class": {}, "object_lessons": 0})

    def test_missing_dirs_count_as_zero(self):
        out = summary(os.path.join(self._tmp.name, "no-feedback"),
                      os.path.join(self._tmp.name, "no-uncertain"))
        self.assertEqual(out, {"awaiting": 0, "yes": 0, "no": 0, "boxed": 0,
                            "boxed_per_class": {}, "object_lessons": 0})

    def test_counts_boxed_lessons(self):
        from feedback import record_boxed

        boxed = self.frame("uncertain_20261024-113200_0.32.jpg")
        record_boxed(boxed, [0.1, 0.1, 0.5, 0.5], self.root)
        out = summary(self.root, self.uncertain)
        self.assertEqual(out["boxed"], 1)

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
