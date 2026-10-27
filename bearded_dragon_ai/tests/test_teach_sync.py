"""Teach-to-phone sync engine (teach contract v1).

Pins SPEC §13.1/§13.3/§13.9/§13.12/§13.13 against a recording
fake publisher that simulates the broker's retained store:
publish order (question before its meta; every publish and
tombstone before the queue message), the newest-20 cap and
window slide, withdrawal on panel answer / prune, backfill,
the completeness guarantee (queue pushed == retained pair
count at publish time), offline accumulation, rotation
republish (retained payloads re-sealed under the new token),
and the note_filed fast withdrawal.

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
import teach_phone  # noqa: E402
from teach_phone import TeachQuestionSync, open_view  # noqa: E402

TOKEN = "sync-pairing-" + "ab" * 16
NEW_TOKEN = "sync-pairing-" + "ef" * 16


def frame_name(minute: int, conf="0.31"):
    return f"uncertain_20261027-08{minute:02d}00_{conf}.jpg"


def qid_of(filename):
    return filename[:-len(".jpg")]


def write_frame(directory, filename, mtime, size=(320, 240)):
    from PIL import Image
    path = os.path.join(directory, filename)
    buf = io.BytesIO()
    Image.new("RGB", size, (90, 100, 80)).save(buf, format="JPEG")
    with open(path, "wb") as fh:
        fh.write(buf.getvalue())
    os.utime(path, (mtime, mtime))
    return path


class FakeTeachPublisher:
    """Records calls in order; simulates the retained store."""

    def __init__(self):
        self.calls = []       # (kind, qid) in issue order
        self.retained = {}    # qid -> {"question": bytes, "meta": dict}
        self.queue = None

    def publish_teach_question(self, qid, payload):
        self.calls.append(("question", qid))
        self.retained.setdefault(qid, {})["question"] = payload

    def publish_teach_meta(self, qid, meta):
        self.calls.append(("meta", qid))
        self.retained.setdefault(qid, {})["meta"] = meta

    def withdraw_teach_question(self, qid):
        self.calls.append(("withdraw", qid))
        self.retained.pop(qid, None)

    def publish_teach_queue(self, queue):
        self.calls.append(("queue", None))
        self.queue = queue

    def pairs(self):
        return {qid for qid, parts in self.retained.items()
                if "question" in parts and "meta" in parts}


class SyncCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.uncertain = os.path.join(self.tmp, "uncertain")
        self.root = os.path.join(self.tmp, "feedback")
        os.makedirs(self.uncertain)
        os.makedirs(self.root)
        self.token = [TOKEN]
        self.pub = FakeTeachPublisher()
        self.sync = TeachQuestionSync(
            self.uncertain, lambda: self.token[0], self.pub)

    def add_frames(self, count, start_minute=0, base_mtime=1_760_000_000):
        names = []
        for i in range(count):
            name = frame_name(start_minute + i)
            write_frame(self.uncertain, name,
                        base_mtime + i * 60)
            names.append(name)
        return names  # oldest first; newest is names[-1]

    def assert_completeness(self):
        """§4.3: the retained queue message's pushed == the live
        retained pair count, and (when this pass published a
        queue message) it was the pass's last word."""
        self.assertIsNotNone(self.pub.queue)
        self.assertEqual(self.pub.queue["pushed"], len(self.pub.pairs()))
        queue_calls = [i for i, c in enumerate(self.pub.calls)
                       if c[0] == "queue"]
        if queue_calls:
            self.assertEqual(queue_calls[-1], len(self.pub.calls) - 1)
            return queue_calls[-1]
        return -1


class TestPublish(SyncCase):
    def test_publishes_pairs_meta_after_question_queue_last(self):
        names = self.add_frames(3)
        self.sync.sync_once()
        self.assertEqual(len(self.pub.pairs()), 3)
        for name in names:
            qid = qid_of(name)
            kinds = [c[0] for c in self.pub.calls if c[1] == qid]
            self.assertEqual(kinds, ["question", "meta"])
            meta = self.pub.retained[qid]["meta"]
            self.assertEqual(meta["question_id"], qid)
        last_queue = self.assert_completeness()
        self.assertEqual(last_queue, len(self.pub.calls) - 1)
        self.assertEqual(self.pub.queue["awaiting"], 3)
        self.assertEqual(self.pub.queue["pushed"], 3)

    def test_meta_field_set_is_closed_and_exact(self):
        self.add_frames(1)
        self.sync.sync_once()
        meta = next(iter(self.pub.retained.values()))["meta"]
        self.assertEqual(
            set(meta),
            {"type", "version", "question_id", "captured_at",
             "confidence", "enc", "view", "frame"})
        self.assertEqual(set(meta["enc"]), {"alg", "nonce", "tag"})
        self.assertEqual(meta["type"], "teach_question")
        self.assertEqual(meta["version"], 1)
        self.assertEqual(meta["captured_at"], "2026-10-27T08:00:00")
        self.assertEqual(meta["confidence"], 0.31)
        self.assertEqual(meta["enc"]["alg"], teach_phone.SEAL_ALG)
        self.assertNotIn("=", meta["enc"]["nonce"])  # no padding
        self.assertNotIn("=", meta["enc"]["tag"])
        self.assertEqual(meta["view"]["bytes"],
                         len(next(iter(
                             self.pub.retained.values()))["question"]))

    def test_question_payload_is_sealed_not_a_jpeg(self):
        self.add_frames(1)
        self.sync.sync_once()
        payload = next(iter(self.pub.retained.values()))["question"]
        self.assertFalse(payload.startswith(b"\xff\xd8"))
        meta = next(iter(self.pub.retained.values()))["meta"]
        from teach_phone import _b64url_decode
        opened = open_view(
            TOKEN, _b64url_decode(meta["enc"]["nonce"]), payload,
            _b64url_decode(meta["enc"]["tag"]))
        self.assertIsNotNone(opened)
        self.assertTrue(opened.startswith(b"\xff\xd8"))

    def test_second_pass_republishes_nothing(self):
        self.add_frames(2)
        self.sync.sync_once()
        calls_after_first = len(self.pub.calls)
        self.sync.sync_once()
        self.assertEqual(len(self.pub.calls), calls_after_first)

    def test_cap_newest_20(self):
        names = self.add_frames(25)
        self.sync.sync_once()
        newest20 = {qid_of(n) for n in names[-20:]}
        self.assertEqual(self.pub.pairs(), newest20)
        self.assertEqual(self.pub.queue["awaiting"], 25)
        self.assertEqual(self.pub.queue["pushed"], 20)
        self.assert_completeness()

    def test_window_slides_withdraws_oldest(self):
        names = self.add_frames(20)
        self.sync.sync_once()
        new_name = frame_name(40)
        write_frame(self.uncertain, new_name, 1_760_000_000 + 40 * 60)
        self.pub.calls.clear()
        self.sync.sync_once()
        self.assertIn(("withdraw", qid_of(names[0])), self.pub.calls)
        self.assertEqual(len(self.pub.pairs()), 20)
        self.assertIn(qid_of(new_name), self.pub.pairs())
        self.assert_completeness()


class TestWithdraw(SyncCase):
    def test_panel_answer_withdraws_and_backfills(self):
        names = self.add_frames(21)
        self.sync.sync_once()
        answered_path = os.path.join(self.uncertain, names[-1])
        feedback.record_verdict(answered_path, "yes", self.root)
        self.pub.calls.clear()
        self.sync.sync_once()
        self.assertIn(("withdraw", qid_of(names[-1])), self.pub.calls)
        self.assertNotIn(qid_of(names[-1]), self.pub.pairs())
        self.assertIn(qid_of(names[0]), self.pub.pairs())  # backfill
        self.assertEqual(self.pub.queue["awaiting"], 20)
        self.assertEqual(self.pub.queue["pushed"], 20)
        self.assert_completeness()

    def test_prune_withdraws(self):
        names = self.add_frames(2)
        self.sync.sync_once()
        os.remove(os.path.join(self.uncertain, names[0]))
        self.sync.sync_once()
        self.assertNotIn(qid_of(names[0]), self.pub.pairs())
        self.assertEqual(self.pub.queue["pushed"], 1)
        self.assert_completeness()

    def test_note_filed_withdraws_immediately_queue_after(self):
        names = self.add_frames(2)
        self.sync.sync_once()
        self.pub.calls.clear()
        self.sync.note_filed(qid_of(names[-1]))
        kinds = [c[0] for c in self.pub.calls]
        self.assertEqual(kinds, ["withdraw", "queue"])
        self.assertNotIn(qid_of(names[-1]), self.pub.pairs())
        self.assertEqual(self.pub.queue["pushed"], 1)


class TestRotationAndReconnect(SyncCase):
    def test_rotation_reseals_everything(self):
        self.add_frames(2)
        self.sync.sync_once()
        before = {qid: parts["question"]
                  for qid, parts in self.pub.retained.items()}
        self.token[0] = NEW_TOKEN
        self.pub.calls.clear()
        self.sync.sync_once()
        self.assertEqual(len(self.pub.pairs()), 2)
        for qid, parts in self.pub.retained.items():
            self.assertNotEqual(parts["question"], before[qid])
            from teach_phone import _b64url_decode
            meta = parts["meta"]
            self.assertIsNone(open_view(
                TOKEN, _b64url_decode(meta["enc"]["nonce"]),
                parts["question"], _b64url_decode(meta["enc"]["tag"])))
            self.assertIsNotNone(open_view(
                NEW_TOKEN, _b64url_decode(meta["enc"]["nonce"]),
                parts["question"], _b64url_decode(meta["enc"]["tag"])))
        self.assert_completeness()

    def test_reconnect_republishes_full_set(self):
        self.add_frames(2)
        self.sync.sync_once()
        self.pub.calls.clear()
        self.sync.reconcile()
        kinds = [c[0] for c in self.pub.calls]
        self.assertEqual(kinds.count("question"), 2)
        self.assertEqual(kinds[-1], "queue")
        self.assert_completeness()

    def test_offline_phone_questions_simply_wait(self):
        names = self.add_frames(3)
        self.sync.sync_once()
        self.sync.sync_once()
        # No subscriber exists in this simulation at all: the
        # retained set IS the waiting state, complete pairs.
        self.assertEqual(self.pub.pairs(),
                         {qid_of(n) for n in names})
        self.assert_completeness()


class TestSkips(SyncCase):
    def test_orientation_frame_never_published_never_counted(self):
        from PIL import Image
        good = frame_name(1)
        write_frame(self.uncertain, good, 1_760_000_100)
        bad = frame_name(2)
        path = os.path.join(self.uncertain, bad)
        img = Image.new("RGB", (320, 240), (10, 20, 30))
        exif = Image.Exif()
        exif[0x0112] = 6
        buf = io.BytesIO()
        img.save(buf, format="JPEG", exif=exif)
        with open(path, "wb") as fh:
            fh.write(buf.getvalue())
        os.utime(path, (1_760_000_200, 1_760_000_200))
        self.sync.sync_once()
        self.assertEqual(self.pub.pairs(), {qid_of(good)})
        self.assertEqual(self.pub.queue["awaiting"], 2)
        self.assertEqual(self.pub.queue["pushed"], 1)
        stats = self.sync.stats()
        self.assertEqual(stats["skipped_orientation"], 1)
        # Still listed as unanswered — the panel can teach it.
        listed = {e["filename"]
                  for e in feedback.list_unanswered(self.uncertain)}
        self.assertEqual(listed, {good, bad})
        self.assert_completeness()


if __name__ == "__main__":
    unittest.main()
