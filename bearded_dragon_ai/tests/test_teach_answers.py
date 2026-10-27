"""Teach-to-phone answer handling (teach contract v1).

Pins SPEC §13.4-§13.7 + §13.10: filing PARITY with the panel
(the same frame answered via feedback directly and via a phone
answer produces verdicts.jsonl lines identical in every field
but ts, identical stored bytes and labels, source removed in
both), idempotence (a retry acks already_answered and files
nothing twice), the races (panel wins mid-flight ->
already_answered; pruned unfiled -> gone with filed:false),
validation (closed fields incl. the loud `boxes` rejection,
pairing first, permanent-prefix reasons), the answered-set
rebuild from verdicts.jsonl, and that the handler never raises.

Fixtures use documentation values only.
"""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import feedback  # noqa: E402
from teach_phone import (  # noqa: E402
    TeachAnswerHandler, load_answered_question_ids)

TOKEN = "answer-pairing-" + "ab" * 16
WRONG_TOKEN = "answer-pairing-" + "cd" * 16
NAME = "uncertain_20261027-081500_0.31.jpg"
QID = NAME[:-len(".jpg")]
OTHER = "uncertain_20261027-090000_0.28.jpg"
OTHER_QID = OTHER[:-len(".jpg")]
BOX = {"x": 0.60, "y": 0.30, "w": 0.25, "h": 0.45}
CORNERS = [0.60, 0.30, 0.85, 0.75]


def write_frame(directory, filename):
    from PIL import Image
    path = os.path.join(directory, filename)
    buf = io.BytesIO()
    Image.new("RGB", (640, 480), (80, 90, 70)).save(buf, format="JPEG")
    with open(path, "wb") as fh:
        fh.write(buf.getvalue())
    return path


def answer_payload(qid=QID, verdict="yes", token=TOKEN, **extra):
    payload = {
        "type": "teach_answer",
        "version": 1,
        "question_id": qid,
        "pairing_token": token,
        "answered_at": "2026-10-27T08:16:00-02:30",
        "verdict": verdict,
    }
    payload.update(extra)
    return json.dumps(payload).encode()


def topic_for(qid):
    return f"animal_detector/direct_rtsp/teach/v1/answer/{qid}"


def read_index(root):
    path = os.path.join(root, "verdicts.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class AckSink:
    def __init__(self):
        self.acks = []

    def __call__(self, qid, ack):
        self.acks.append((qid, ack))

    def last(self):
        return self.acks[-1][1]


class HandlerCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.uncertain = os.path.join(self.tmp, "uncertain")
        self.root = os.path.join(self.tmp, "feedback")
        os.makedirs(self.uncertain)
        os.makedirs(self.root)
        self.token = [TOKEN]
        self.ack = AckSink()
        self.handler = TeachAnswerHandler(
            self.uncertain, self.root, lambda: self.token[0])

    def send(self, payload, qid=QID):
        self.handler.handle(topic_for(qid), payload, self.ack)
        return self.ack.last()


class TestFilingParity(HandlerCase):
    def _panel_twin(self, verdict, box=None):
        """A second, identical setup answered the PANEL way."""
        twin_tmp = tempfile.mkdtemp()
        twin_uncertain = os.path.join(twin_tmp, "uncertain")
        twin_root = os.path.join(twin_tmp, "feedback")
        os.makedirs(twin_uncertain)
        os.makedirs(twin_root)
        path = write_frame(twin_uncertain, NAME)
        if verdict == "boxed":
            feedback.record_boxed(path, box, twin_root)
        else:
            feedback.record_verdict(path, verdict, twin_root)
        return twin_root, twin_uncertain

    def _assert_parity(self, verdict, box=None):
        twin_root, twin_uncertain = self._panel_twin(verdict, box)
        mine = read_index(self.root)
        twin = read_index(twin_root)
        self.assertEqual(len(mine), 1)
        self.assertEqual(len(twin), 1)
        mine_line, twin_line = dict(mine[0]), dict(twin[0])
        mine_line.pop("ts")
        twin_line.pop("ts")
        # Paths differ by tmpdir; compare the relative shapes.
        for line in (mine_line, twin_line):
            line["source_frame"] = os.path.basename(line["source_frame"])
            line["stored_as"] = os.path.relpath(
                line["stored_as"],
                os.path.dirname(os.path.dirname(line["stored_as"])))
            if "label_file" in line:
                line["label_file"] = os.path.basename(line["label_file"])
        self.assertEqual(mine_line, twin_line)
        # Stored bytes + label bytes identical, source gone in both.
        my_stored = mine[0]["stored_as"]
        twin_stored = twin[0]["stored_as"]
        with open(my_stored, "rb") as fh:
            my_bytes = fh.read()
        with open(twin_stored, "rb") as fh:
            twin_bytes = fh.read()
        self.assertEqual(my_bytes, twin_bytes)
        if verdict == "boxed":
            with open(mine[0]["label_file"], encoding="utf-8") as fh:
                my_label = fh.read()
            with open(twin[0]["label_file"], encoding="utf-8") as fh:
                twin_label = fh.read()
            self.assertEqual(my_label, twin_label)
        self.assertFalse(os.path.exists(
            os.path.join(self.uncertain, NAME)))
        self.assertFalse(os.path.exists(
            os.path.join(twin_uncertain, NAME)))

    def test_yes_parity(self):
        write_frame(self.uncertain, NAME)
        ack = self.send(answer_payload(verdict="yes"))
        self.assertEqual(ack["status"], "filed")
        self.assertTrue(ack["filed"])
        self._assert_parity("yes")

    def test_no_parity_includes_empty_label(self):
        write_frame(self.uncertain, NAME)
        ack = self.send(answer_payload(verdict="no"))
        self.assertEqual(ack["status"], "filed")
        self._assert_parity("no")
        line = read_index(self.root)[0]
        label = os.path.join(
            os.path.dirname(line["stored_as"]),
            os.path.splitext(
                os.path.basename(line["stored_as"]))[0] + ".txt")
        self.assertTrue(os.path.exists(label))
        self.assertEqual(os.path.getsize(label), 0)

    def test_boxed_parity(self):
        write_frame(self.uncertain, NAME)
        ack = self.send(answer_payload(verdict="boxed", box=BOX))
        self.assertEqual(ack["status"], "filed")
        self._assert_parity("boxed", box=CORNERS)
        line = read_index(self.root)[0]
        self.assertEqual(line["box"], CORNERS)

    def test_summary_counts_move_like_the_panels(self):
        write_frame(self.uncertain, NAME)
        write_frame(self.uncertain, OTHER)
        self.send(answer_payload(verdict="yes"))
        summary = feedback.summary(self.root, self.uncertain)
        self.assertEqual(summary["yes"], 1)
        self.assertEqual(summary["awaiting"], 1)


class TestIdempotenceAndRaces(HandlerCase):
    def test_retry_after_lost_ack_files_nothing_twice(self):
        write_frame(self.uncertain, NAME)
        first = self.send(answer_payload(verdict="yes"))
        second = self.send(answer_payload(verdict="yes"))
        self.assertEqual(first["status"], "filed")
        self.assertEqual(second["status"], "already_answered")
        self.assertTrue(second["filed"])
        self.assertEqual(len(read_index(self.root)), 1)

    def test_panel_wins_the_race(self):
        write_frame(self.uncertain, NAME)
        # The panel answers AFTER this handler was constructed
        # (its answered-set snapshot is stale) but BEFORE the
        # phone's answer arrives.
        feedback.record_verdict(
            os.path.join(self.uncertain, NAME), "no", self.root)
        ack = self.send(answer_payload(verdict="yes"))
        self.assertEqual(ack["status"], "already_answered")
        self.assertTrue(ack["filed"])
        lines = read_index(self.root)
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["verdict"], "no")

    def test_pruned_unfiled_is_gone(self):
        write_frame(self.uncertain, NAME)
        os.remove(os.path.join(self.uncertain, NAME))
        ack = self.send(answer_payload(verdict="yes"))
        self.assertEqual(ack["status"], "gone")
        self.assertFalse(ack["filed"])
        self.assertEqual(read_index(self.root), [])

    def test_answered_set_rebuilt_from_index(self):
        write_frame(self.uncertain, NAME)
        feedback.record_verdict(
            os.path.join(self.uncertain, NAME), "yes", self.root)
        write_frame(self.uncertain, OTHER)
        os.remove(os.path.join(self.uncertain, OTHER))
        fresh = TeachAnswerHandler(
            self.uncertain, self.root, lambda: self.token[0])
        self.assertEqual(
            load_answered_question_ids(self.root), {QID})
        ack = AckSink()
        fresh.handle(topic_for(QID), answer_payload(), ack)
        self.assertEqual(ack.last()["status"], "already_answered")
        fresh.handle(topic_for(OTHER_QID),
                     answer_payload(qid=OTHER_QID), ack)
        self.assertEqual(ack.last()["status"], "gone")


class TestValidation(HandlerCase):
    def setUp(self):
        super().setUp()
        write_frame(self.uncertain, NAME)

    def assert_error(self, payload, prefix, qid=QID):
        ack = self.send(payload, qid=qid)
        self.assertEqual(ack["status"], "error")
        self.assertFalse(ack["filed"])
        self.assertTrue(
            ack["reason"].startswith(prefix),
            f"reason {ack['reason']!r} should start with {prefix!r}")
        self.assertEqual(read_index(self.root), [])
        self.assertTrue(os.path.exists(
            os.path.join(self.uncertain, NAME)))
        return ack

    def test_wrong_token_files_nothing(self):
        self.assert_error(answer_payload(token=WRONG_TOKEN), "pairing")

    def test_missing_token_files_nothing(self):
        payload = json.loads(answer_payload())
        del payload["pairing_token"]
        self.assert_error(json.dumps(payload).encode(), "pairing")

    def test_rotated_token_rejected_immediately(self):
        self.token[0] = "rotated-" + "ff" * 16
        self.assert_error(answer_payload(), "pairing")

    def test_malformed_json(self):
        self.assert_error(b"{not json", "malformed")

    def test_unknown_field_rejected(self):
        self.assert_error(answer_payload(extra="x"), "bad meta")

    def test_boxes_field_rejected_loudly(self):
        ack = self.assert_error(
            answer_payload(verdict="boxed",
                           boxes=[{"box": BOX, "class": "rock"}]),
            "bad meta")
        self.assertIn("boxes", ack["reason"])

    def test_unknown_verdict(self):
        self.assert_error(answer_payload(verdict="maybe"), "bad meta")

    def test_wrong_version(self):
        payload = json.loads(answer_payload())
        payload["version"] = 2
        self.assert_error(json.dumps(payload).encode(), "bad meta")

    def test_box_missing_for_boxed(self):
        self.assert_error(answer_payload(verdict="boxed"), "box")

    def test_box_bad_shapes(self):
        for bad in ({"x": 0.5, "y": 0.5, "w": 0.2},
                    {"x": 0.9, "y": 0.5, "w": 0.2, "h": 0.2},
                    {"x": -0.1, "y": 0.5, "w": 0.2, "h": 0.2},
                    {"x": 0.5, "y": 0.5, "w": 0.0, "h": 0.2},
                    "notabox"):
            self.assert_error(
                answer_payload(verdict="boxed", box=bad), "box")

    def test_box_with_yes_verdict_rejected(self):
        self.assert_error(answer_payload(verdict="yes", box=BOX),
                          "bad meta")

    def test_topic_payload_id_mismatch(self):
        ack = self.send(answer_payload(qid=OTHER_QID), qid=QID)
        self.assertEqual(ack["status"], "error")
        self.assertIn("does not match", ack["reason"])
        self.assertEqual(read_index(self.root), [])

    def test_handler_never_raises(self):
        for topic, payload in (
                ("nonsense", b""),
                (topic_for(QID), b""),
                (topic_for(QID), b"\xff\xfe binary"),
                (topic_for("bad id!"), answer_payload(qid="bad id!"))):
            self.handler.handle(topic, payload, self.ack)  # no raise


if __name__ == "__main__":
    unittest.main()
