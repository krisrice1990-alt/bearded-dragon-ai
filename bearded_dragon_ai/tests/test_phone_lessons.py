"""Phone lessons (v1.12.59, Dragon Learning contract v2).

The phone app publishes a JPEG frame + a small JSON meta per
lesson on the add-on's existing MQTT connection; the add-on
pairs them, validates, and files through
feedback.record_boxed_bytes into the same feedback/boxed pool
the panel's Teach spot writes, then answers with a filing ack.

These tests pin: meta validation per bad field, the pairing
token check (hmac compare), the top-left+size -> corners box
conversion, the frame/meta pairing cache (order, TTL, caps),
dedupe (a retry acks "duplicate" and files NOTHING — no _1
files), filing integration into a tmp feedback_root, a
learn.merge_lessons smoke proof that a phone lesson is merged
rather than skipped, and the pairing-test message (files
nothing, acks filed:false / test:"ok").

Fixtures use documentation-range addresses and generic values
only.
"""
import json
import os
import stat
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import feedback  # noqa: E402
import learn  # noqa: E402
import phone_lessons  # noqa: E402
from phone_lessons import (  # noqa: E402
    LessonError, PhoneLessonHandler, build_ack, box_to_corners,
    load_or_create_pairing_token, parse_v2_topic,
    phone_filename, rotate_pairing_token, validate_meta)

PT = "test-pairing-" + "ab" * 16          # the pairing secret in tests
WRONG_PT = "test-pairing-" + "cd" * 16
JPEG = b"\xff\xd8\xff\xe0" + b"phone-photo-bytes"
NODE = "direct_rtsp"
EVENT = "12345678-1234-1234-1234-1234567890ab"
EVENT2 = "22345678-1234-1234-1234-1234567890ab"
BOX = {"x": 0.125, "y": 0.25, "w": 0.25, "h": 0.5}
CORNERS = [0.125, 0.25, 0.375, 0.75]


def frame_topic(event_id):
    return f"animal_detector/{NODE}/learning/v2/frame/{event_id}"


def meta_topic(event_id):
    return f"animal_detector/{NODE}/learning/v2/meta/{event_id}"


def good_meta(event_id=EVENT, **over):
    meta = {
        "event_id": event_id,
        "type": "phone_lesson",
        "version": 2,
        "pairing_token": PT,
        "captured_at": "2026-10-27T03:00:00Z",
        "box": dict(BOX),
        "camera_id": "phone_camera",
        "source": "out_of_cage",
    }
    meta.update(over)
    return meta


class TestBoxConversion(unittest.TestCase):
    def test_known_box_top_left_size_to_corners(self):
        self.assertEqual(box_to_corners(BOX), CORNERS)

    def test_full_frame_box(self):
        self.assertEqual(
            box_to_corners({"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}),
            [0.0, 0.0, 1.0, 1.0])

    def test_float_dust_past_edge_is_clamped(self):
        corners = box_to_corners(
            {"x": 0.5, "y": 0.5, "w": 0.5005, "h": 0.25})
        self.assertEqual(corners[2], 1.0)
        self.assertAlmostEqual(corners[3], 0.75)


class TestValidateMeta(unittest.TestCase):
    def assert_bad(self, meta, prefix):
        with self.assertRaises(LessonError) as ctx:
            validate_meta(meta, PT)
        self.assertTrue(
            str(ctx.exception).startswith(prefix),
            f"{ctx.exception!r} does not start with {prefix!r}")

    def test_good_meta_normalises(self):
        out = validate_meta(json.dumps(good_meta()).encode(), PT)
        self.assertEqual(out["event_id"], EVENT)
        self.assertEqual(out["corners"], CORNERS)
        self.assertFalse(out["test"])
        self.assertEqual(out["source"], "out_of_cage")

    def test_each_bad_field_rejected(self):
        cases = []

        def case(mut, prefix="bad meta"):
            meta = good_meta()
            mut(meta)
            cases.append((meta, prefix))

        case(lambda m: m.update(extra_field=1))
        case(lambda m: m.update(type="something_else"))
        case(lambda m: m.update(version=1))
        case(lambda m: m.update(version=3))
        case(lambda m: m.pop("event_id"))
        case(lambda m: m.update(event_id="short"))
        case(lambda m: m.update(event_id="bad id with spaces!"))
        case(lambda m: m.pop("captured_at"))
        case(lambda m: m.update(captured_at="  "))
        case(lambda m: m.update(source="somewhere_else"))
        case(lambda m: m.update(camera_id="x" * 65))
        case(lambda m: m.update(box=None), "box")
        case(lambda m: m.update(box={"x": 0.1, "y": 0.2, "w": 0.3}),
             "box")
        case(lambda m: m.update(
            box={"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4, "z": 0.0}), "box")
        case(lambda m: m.update(
            box={"x": -0.1, "y": 0.2, "w": 0.3, "h": 0.4}), "box")
        case(lambda m: m.update(
            box={"x": 0.1, "y": 0.2, "w": 0.0, "h": 0.4}), "box")
        case(lambda m: m.update(
            box={"x": 0.8, "y": 0.2, "w": 0.3, "h": 0.4}), "box")
        case(lambda m: m.update(
            box={"x": 0.1, "y": 0.2, "w": "wide", "h": 0.4}), "box")
        case(lambda m: m.update(
            box={"x": True, "y": 0.2, "w": 0.3, "h": 0.4}), "box")
        case(lambda m: m.update(test="yes"))
        for meta, prefix in cases:
            with self.subTest(meta=meta):
                self.assert_bad(meta, prefix)

    def test_wrong_pairing_token_rejected(self):
        meta = good_meta()
        meta["pairing_token"] = WRONG_PT
        with self.assertRaises(LessonError) as ctx:
            validate_meta(meta, PT)
        self.assertTrue(str(ctx.exception).startswith("pairing"))

    def test_missing_pairing_token_rejected(self):
        meta = good_meta()
        del meta["pairing_token"]
        with self.assertRaises(LessonError) as ctx:
            validate_meta(meta, PT)
        self.assertTrue(str(ctx.exception).startswith("pairing"))

    def test_invalid_json_and_non_object_rejected(self):
        self.assert_bad(b"{not json", "bad meta")
        self.assert_bad(b"[1, 2, 3]", "bad meta")
        self.assert_bad("a string", "bad meta")

    def test_test_message_has_no_box(self):
        meta = good_meta(box=None, test=True)
        out = validate_meta(meta, PT)
        self.assertTrue(out["test"])
        self.assertIsNone(out["corners"])

    def test_defaults_for_optional_fields(self):
        meta = good_meta()
        del meta["source"]
        del meta["camera_id"]
        out = validate_meta(meta, PT)
        self.assertEqual(out["source"], "out_of_cage")
        self.assertEqual(out["camera_id"], "phone_camera")


class TestAckBuilder(unittest.TestCase):
    def test_ack_shapes(self):
        filed = build_ack(EVENT, "filed")
        self.assertEqual(filed["status"], "filed")
        self.assertTrue(filed["filed"])
        self.assertNotIn("test", filed)
        dup = build_ack(EVENT, "duplicate")
        self.assertTrue(dup["filed"])
        err = build_ack(EVENT, "error", reason="box is wrong")
        self.assertFalse(err["filed"])
        self.assertEqual(err["reason"], "box is wrong")
        test = build_ack(EVENT, "test_ok", test=True)
        self.assertFalse(test["filed"])
        self.assertEqual(test["test"], "ok")


class TestTopicParse(unittest.TestCase):
    def test_v2_topics(self):
        self.assertEqual(parse_v2_topic(frame_topic(EVENT)),
                         ("frame", EVENT))
        self.assertEqual(parse_v2_topic(meta_topic(EVENT)),
                         ("meta", EVENT))

    def test_other_topics_rejected(self):
        self.assertIsNone(parse_v2_topic(
            f"animal_detector/{NODE}/learning/v2/ack/{EVENT}"))
        self.assertIsNone(parse_v2_topic(
            f"animal_detector/{NODE}/bearded_dragon/state"))
        self.assertIsNone(parse_v2_topic(""))
        self.assertIsNone(parse_v2_topic(None))


class HandlerCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = os.path.join(self._tmp.name, "feedback")
        self.now = [1000.0]
        self.acks = []
        self.handler = PhoneLessonHandler(
            self.root, lambda: PT, clock=lambda: self.now[0])

    def ack(self, event_id, ack):
        self.acks.append((event_id, ack))

    def last_ack(self, event_id=EVENT):
        matches = [a for eid, a in self.acks if eid == event_id]
        return matches[-1] if matches else None

    def send_frame(self, event_id=EVENT, data=JPEG):
        self.handler.handle(frame_topic(event_id), data, self.ack)

    def send_meta(self, event_id=EVENT, **over):
        payload = json.dumps(good_meta(event_id, **over)).encode()
        self.handler.handle(meta_topic(event_id), payload, self.ack)

    def boxed_names(self):
        boxed = os.path.join(self.root, "boxed")
        if not os.path.isdir(boxed):
            return []
        return sorted(os.listdir(boxed))

    def verdict_lines(self):
        path = os.path.join(self.root, "verdicts.jsonl")
        if not os.path.isfile(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]


class TestHandlerFiling(HandlerCase):
    def test_frame_first_then_meta_files(self):
        self.send_frame()
        self.assertIsNone(self.last_ack())  # nothing before the commit point
        self.send_meta()
        ack = self.last_ack()
        self.assertEqual(ack["status"], "filed")
        self.assertTrue(ack["filed"])
        self.assertEqual(self.boxed_names(),
                         [phone_filename(EVENT),
                          phone_filename(EVENT).replace(".jpg", ".txt")])
        with open(os.path.join(self.root, "boxed",
                               phone_filename(EVENT)), "rb") as fh:
            self.assertEqual(fh.read(), JPEG)
        with open(os.path.join(self.root, "boxed",
                               phone_filename(EVENT).replace(
                                   ".jpg", ".txt")),
                  encoding="utf-8") as fh:
            self.assertEqual(
                fh.read(), feedback.yolo_label_line(CORNERS) + "\n")
        lines = self.verdict_lines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["verdict"], "boxed")
        self.assertEqual(lines[0]["source_frame"], phone_filename(EVENT))
        self.assertEqual(lines[0]["box"], CORNERS)

    def test_meta_first_then_frame_files(self):
        self.send_meta()
        self.assertIsNone(self.last_ack())
        self.send_frame()
        self.assertEqual(self.last_ack()["status"], "filed")
        self.assertEqual(len(self.verdict_lines()), 1)

    def test_stats_after_filing(self):
        self.send_frame()
        self.send_meta()
        stats = self.handler.stats()
        self.assertEqual(stats["filed_count"], 1)
        self.assertIsNotNone(stats["last_filed_at"])
        self.assertEqual(stats["pending"], 0)

    def test_wrong_token_acks_error_and_files_nothing(self):
        self.send_frame()
        self.send_meta(**{"pairing_token": WRONG_PT})
        ack = self.last_ack()
        self.assertEqual(ack["status"], "error")
        self.assertTrue(ack["reason"].startswith("pairing"))
        self.assertEqual(self.boxed_names(), [])
        self.assertEqual(self.verdict_lines(), [])

    def test_meta_event_mismatch_acks_error(self):
        payload = json.dumps(good_meta(EVENT2)).encode()
        self.handler.handle(meta_topic(EVENT), payload, self.ack)
        ack = self.last_ack()
        self.assertEqual(ack["status"], "error")
        self.assertTrue(ack["reason"].startswith("bad meta"))

    def test_test_message_acks_test_ok_and_files_nothing(self):
        test_id = "test-" + EVENT
        payload = json.dumps(
            good_meta(test_id, box=None, test=True)).encode()
        self.handler.handle(meta_topic(test_id), payload, self.ack)
        ack = self.last_ack(test_id)
        self.assertFalse(ack["filed"])
        self.assertEqual(ack["test"], "ok")
        self.assertEqual(self.boxed_names(), [])
        self.assertEqual(self.verdict_lines(), [])
        self.assertFalse(os.path.exists(self.root))

    def test_test_message_with_wrong_token_is_an_error(self):
        test_id = "test-" + EVENT
        payload = json.dumps(good_meta(
            test_id, box=None, test=True,
            **{"pairing_token": WRONG_PT})).encode()
        self.handler.handle(meta_topic(test_id), payload, self.ack)
        ack = self.last_ack(test_id)
        self.assertEqual(ack["status"], "error")
        self.assertNotIn("test", ack)


class TestHandlerCache(HandlerCase):
    def test_ttl_expiry_drops_frame(self):
        self.send_frame()
        self.now[0] += phone_lessons.CACHE_TTL_SECONDS + 1
        self.send_meta()
        self.assertIsNone(self.last_ack())   # frame expired: no commit
        self.assertEqual(self.boxed_names(), [])
        # The meta is still cached; a fresh frame completes it.
        self.send_frame()
        self.assertEqual(self.last_ack()["status"], "filed")

    def test_ttl_expiry_drops_meta(self):
        self.send_meta()
        self.now[0] += phone_lessons.CACHE_TTL_SECONDS + 1
        self.send_frame()
        self.assertIsNone(self.last_ack())
        self.assertEqual(self.boxed_names(), [])

    def test_pending_frame_cap(self):
        for i in range(phone_lessons.MAX_PENDING):
            self.send_frame(f"event-{i:08d}")
        overflow = "event-overflow1"
        self.send_frame(overflow)
        ack = self.last_ack(overflow)
        self.assertEqual(ack["status"], "error")
        self.assertIn("try again", ack["reason"])
        self.assertEqual(self.boxed_names(), [])

    def test_oversize_frame_error_ack_files_nothing(self):
        big = b"\xff\xd8" + b"x" * phone_lessons.MAX_FRAME_BYTES
        self.send_frame(data=big)
        ack = self.last_ack()
        self.assertEqual(ack["status"], "error")
        self.assertTrue(ack["reason"].startswith("too large"))
        # A following meta cannot complete an oversize frame.
        self.send_meta()
        self.assertEqual(self.boxed_names(), [])
        self.assertEqual(self.verdict_lines(), [])

    def test_empty_frame_error_ack(self):
        self.send_frame(data=b"")
        ack = self.last_ack()
        self.assertEqual(ack["status"], "error")
        self.assertTrue(ack["reason"].startswith("bad image"))

    def test_handler_never_raises(self):
        # Garbage in every shape: dropped or error-acked, never raised.
        self.handler.handle("not/a/topic", b"junk", self.ack)
        self.handler.handle(meta_topic(EVENT), b"{not json", self.ack)
        self.assertEqual(self.last_ack()["status"], "error")
        self.handler.handle(frame_topic("bad id!"), JPEG, self.ack)
        self.handler.handle(meta_topic(EVENT), None, self.ack)
        self.assertEqual(self.boxed_names(), [])


class TestDedupe(HandlerCase):
    def test_retry_after_filing_acks_duplicate_and_files_nothing(self):
        self.send_frame()
        self.send_meta()
        self.assertEqual(self.last_ack()["status"], "filed")
        before = self.boxed_names()
        self.send_frame()
        self.send_meta()
        ack = self.last_ack()
        self.assertEqual(ack["status"], "duplicate")
        self.assertTrue(ack["filed"])
        self.assertEqual(self.boxed_names(), before)
        self.assertNotIn(phone_filename(EVENT).replace(".jpg", "_1.jpg"),
                         self.boxed_names())
        self.assertEqual(len(self.verdict_lines()), 1)
        self.assertEqual(self.handler.stats()["filed_count"], 1)

    def test_dedupe_survives_handler_restart(self):
        self.send_frame()
        self.send_meta()
        self.assertEqual(self.last_ack()["status"], "filed")
        restarted = PhoneLessonHandler(
            self.root, lambda: PT, clock=lambda: self.now[0])
        acks2 = []
        restarted.handle(frame_topic(EVENT), JPEG,
                         lambda eid, a: acks2.append((eid, a)))
        restarted.handle(
            meta_topic(EVENT),
            json.dumps(good_meta()).encode(),
            lambda eid, a: acks2.append((eid, a)))
        self.assertEqual(acks2[-1][1]["status"], "duplicate")
        self.assertEqual(len(self.verdict_lines()), 1)


class TestMergeSmoke(HandlerCase):
    def test_phone_lesson_is_merged_not_skipped(self):
        self.send_frame()
        self.send_meta()
        self.assertEqual(self.last_ack()["status"], "filed")
        out_dir = os.path.join(self._tmp.name, "dataset")
        report = learn.merge_lessons(self.root, out_dir)
        merged_stems = [e["stem"] for e in report["merged"]]
        self.assertIn("phone_" + EVENT, merged_stems)
        skipped_names = [str(s.get("stored_as", ""))
                         for s in report["skipped"]]
        self.assertFalse(any("phone_" in name for name in skipped_names))
        found = []
        for _dirpath, _dirs, files in os.walk(out_dir):
            found.extend(files)
        self.assertIn(phone_filename(EVENT), found)


class TestPairingTokenFile(unittest.TestCase):
    def test_load_or_create_and_rotate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pairing.json")
            first = load_or_create_pairing_token(path)
            self.assertEqual(len(first), 64)
            int(first, 16)  # hex
            mode = stat.S_IMODE(os.stat(path).st_mode)
            self.assertEqual(mode, 0o600)
            self.assertEqual(load_or_create_pairing_token(path), first)
            rotated = rotate_pairing_token(path)
            self.assertNotEqual(rotated, first)
            self.assertEqual(load_or_create_pairing_token(path), rotated)
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)

    def test_malformed_pairing_file_is_replaced(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "pairing.json")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write("{not json")
            fresh = load_or_create_pairing_token(path)
            self.assertEqual(len(fresh), 64)


if __name__ == "__main__":
    unittest.main()
