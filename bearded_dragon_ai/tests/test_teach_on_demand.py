"""Teach on demand (teach contract v1 extension, SPEC §14).

The phone asks for the camera's current picture; the add-on
grabs the pipeline's current frame (fresh or honestly
nothing), registers it as a requested teach item, and from
there the item is an ordinary teach question — sealed
publish, same answers, same filing. These tests pin the
whole flow at the add-on boundary: request → registration →
sealed publish (meta marked requested), boxed answer filed
from the ORIGINAL frame, camera-down honesty, trust, the
rate limit, idempotent replays, replacement of the one
outstanding item, and the panel separation.
"""
import io
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from PIL import Image  # noqa: E402

import feedback  # noqa: E402
import teach_phone  # noqa: E402
from teach_phone import (  # noqa: E402
    TeachAnswerHandler, TeachQuestionSync, TeachRequestHandler,
    list_requested, list_teach_frames, open_view,
)

TOKEN = "pairing-token-for-on-demand-tests"
NODE = "direct_rtsp"


def jpeg_bytes(size=(320, 240), color=(90, 140, 70), exif=None):
    buf = io.BytesIO()
    img = Image.new("RGB", size, color)
    if exif:
        img.save(buf, format="JPEG", exif=exif)
    else:
        img.save(buf, format="JPEG")
    return buf.getvalue()


def noisy_jpeg_bytes(size=(1600, 1200)):
    import random
    rng = random.Random(99)
    img = Image.frombytes(
        "RGB", size, rng.randbytes(size[0] * size[1] * 3))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def exif_with_orientation(value):
    exif = Image.Exif()
    exif[0x0112] = value
    return exif


def write_uncertain(unc_dir, name, data=None, mtime=None):
    path = os.path.join(unc_dir, name)
    with open(path, "wb") as fh:
        fh.write(data if data is not None else jpeg_bytes())
    if mtime is not None:
        os.utime(path, (mtime, mtime))
    return path


def read_index(root):
    path = os.path.join(root, "verdicts.jsonl")
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


class FakeSyncPublisher:
    """Recording stand-in for the sync engine + request
    statuses: a simulated retained store, like the broker's."""

    def __init__(self):
        self.questions = {}   # qid -> sealed bytes
        self.metas = {}       # qid -> meta dict
        self.queue = None
        self.calls = []
        self.statuses = []    # (request_id, status dict)

    def publish_teach_question(self, qid, payload):
        self.questions[qid] = payload
        self.calls.append(("question", qid))

    def publish_teach_meta(self, qid, meta):
        self.metas[qid] = meta
        self.calls.append(("meta", qid))

    def withdraw_teach_question(self, qid):
        self.questions.pop(qid, None)
        self.metas.pop(qid, None)
        self.calls.append(("withdraw", qid))

    def publish_teach_queue(self, queue):
        self.queue = queue
        self.calls.append(("queue", queue["pushed"]))

    def publish_teach_request_status(self, request_id, status):
        self.statuses.append((request_id, status))
        self.calls.append(("status", request_id))


class OnDemandCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "data")
        self.unc = os.path.join(self.root, "uncertain")
        os.makedirs(self.unc)
        self.pub = FakeSyncPublisher()
        self.answers = TeachAnswerHandler(
            self.unc, self.root, lambda: TOKEN)
        self.sync = TeachQuestionSync(self.unc, lambda: TOKEN, self.pub)
        self.answers.after_filed = self.sync.note_filed
        self.now = [1000.0]
        self.requests = TeachRequestHandler(
            self.unc, lambda: TOKEN, clock=lambda: self.now[0])
        self.requests.on_registered = self.sync.sync_once
        self.provider_calls = []
        self.frame = jpeg_bytes()
        self.frame_age = 1.0

        def provider():
            self.provider_calls.append(1)
            return self.frame, self.frame_age

        self.requests.frame_provider = provider
        self.acks = []
        self.statuses = []

    # -- drivers ---------------------------------------------------
    def send_request(self, request_id="req-00000001", token=TOKEN,
                     payload=None, topic_id=None):
        body = payload if payload is not None else json.dumps({
            "type": "teach_request", "version": 1,
            "request_id": request_id, "pairing_token": token,
            "requested_at": "2026-10-27T21:05:00-02:30",
        }).encode()
        topic = (f"animal_detector/{NODE}/teach/v1/request/"
                 f"{topic_id or request_id}")
        before = len(self.statuses)
        self.requests.handle(
            topic, body,
            lambda rid, st: (
                self.statuses.append((rid, st)),
                self.pub.publish_teach_request_status(rid, st)))
        new = self.statuses[before:]
        self.assertEqual(len(new), 1, "exactly one status per request")
        return new[0][1]

    def answer(self, question_id, verdict="boxed", box=None):
        payload = {
            "type": "teach_answer", "version": 1,
            "question_id": question_id, "pairing_token": TOKEN,
            "answered_at": "2026-10-27T21:06:00-02:30",
            "verdict": verdict,
        }
        if verdict == "boxed":
            payload["box"] = box
        topic = f"animal_detector/{NODE}/teach/v1/answer/{question_id}"
        self.answers.handle(
            topic, json.dumps(payload).encode(),
            lambda qid, ack: self.acks.append((qid, ack)))
        return self.acks[-1][1]

    def advance(self, seconds):
        self.now[0] += seconds


class TestRequestToPublish(OnDemandCase):
    def test_request_registers_and_publishes_marked(self):
        status = self.send_request()
        self.assertEqual(status["status"], "sent")
        qid = status["question_id"]
        self.assertTrue(qid.startswith("requested_"))
        # The original is on disk in the uncertain dir...
        path = os.path.join(self.unc, qid + ".jpg")
        self.assertTrue(os.path.exists(path))
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), self.frame)
        # ...and the kicked sync pass published it sealed,
        # marked as requested, with no invented confidence.
        self.assertIn(qid, self.pub.questions)
        meta = self.pub.metas[qid]
        self.assertIs(meta["requested"], True)
        self.assertIsNone(meta["confidence"])
        self.assertNotEqual(self.pub.questions[qid][:2], b"\xff\xd8")
        opened = open_view(
            TOKEN,
            teach_phone._b64url_decode(meta["enc"]["nonce"]),
            self.pub.questions[qid],
            teach_phone._b64url_decode(meta["enc"]["tag"]))
        self.assertEqual(opened[:2], b"\xff\xd8")
        # Queue totals describe the merged phone queue.
        self.assertEqual(self.pub.queue["awaiting"], 1)
        self.assertEqual(self.pub.queue["pushed"], 1)

    def test_ordinary_question_meta_has_no_requested_field(self):
        write_uncertain(
            self.unc, "uncertain_20261027-120000_512345.jpg",
            mtime=100)
        self.sync.sync_once()
        (qid,) = tuple(self.pub.metas)
        self.assertNotIn("requested", self.pub.metas[qid])

    def test_works_with_completely_empty_queue(self):
        self.assertEqual(feedback.list_unanswered(self.unc), [])
        status = self.send_request()
        self.assertEqual(status["status"], "sent")


class TestAnswerFilesFromOriginal(OnDemandCase):
    def test_boxed_answer_files_the_provider_frame(self):
        big = noisy_jpeg_bytes()          # view copy will differ
        self.frame = big
        status = self.send_request()
        qid = status["question_id"]
        self.assertNotEqual(self.pub.questions[qid], big)
        ack = self.answer(qid, "boxed",
                          box={"x": 0.25, "y": 0.25, "w": 0.5, "h": 0.5})
        self.assertEqual(ack["status"], "filed")
        (line,) = read_index(self.root)
        self.assertEqual(line["verdict"], "boxed")
        stored = os.path.join(self.root, line["stored_as"])
        with open(stored, "rb") as fh:
            self.assertEqual(fh.read(), big)   # the ORIGINAL
        self.assertFalse(os.path.exists(
            os.path.join(self.unc, qid + ".jpg")))
        # Withdrawn from the retained set by the filing hook.
        self.assertNotIn(qid, self.pub.questions)


class TestCameraDown(OnDemandCase):
    def test_no_provider_no_picture(self):
        self.requests.frame_provider = None
        status = self.send_request()
        self.assertEqual(status["status"], "no_picture")
        self.assertIn("No picture right now", status["reason"])
        self.assertEqual(list_requested(self.unc), [])
        self.assertEqual(self.pub.questions, {})

    def test_provider_returns_none(self):
        self.requests.frame_provider = lambda: None
        self.assertEqual(self.send_request()["status"], "no_picture")
        self.assertEqual(list_requested(self.unc), [])

    def test_stale_frame_is_no_picture(self):
        self.frame_age = 31.0
        self.assertEqual(self.send_request()["status"], "no_picture")
        self.assertEqual(list_requested(self.unc), [])

    def test_freshness_boundary_is_inclusive(self):
        self.frame_age = teach_phone.FRESH_FRAME_MAX_AGE_S
        self.assertEqual(self.send_request()["status"], "sent")

    def test_undecodable_frame_is_no_picture_and_leaves_nothing(self):
        self.frame = b"definitely not a jpeg"
        self.assertEqual(self.send_request()["status"], "no_picture")
        self.assertEqual(os.listdir(self.unc), [])

    def test_rotated_frame_is_no_picture_and_leaves_nothing(self):
        self.frame = jpeg_bytes(exif=exif_with_orientation(6))
        status = self.send_request()
        self.assertEqual(status["status"], "no_picture")
        self.assertIn("rotation", status["reason"])
        self.assertEqual(os.listdir(self.unc), [])

    def test_failed_request_never_displaces_a_waiting_item(self):
        first = self.send_request()
        self.assertEqual(first["status"], "sent")
        self.advance(10)
        self.frame_age = 999.0     # camera dies
        second = self.send_request("req-00000002")
        self.assertEqual(second["status"], "no_picture")
        waiting = list_requested(self.unc)
        self.assertEqual(len(waiting), 1)
        self.assertEqual(
            teach_phone.question_id_for(waiting[0]),
            first["question_id"])
        self.assertIn(first["question_id"], self.pub.questions)


class TestRequestTrust(OnDemandCase):
    def test_wrong_token_gets_pairing_error_and_nothing_happens(self):
        status = self.send_request(token="not-the-token")
        self.assertEqual(status["status"], "error")
        self.assertTrue(status["reason"].startswith("pairing"))
        self.assertEqual(self.provider_calls, [])  # never consulted
        self.assertEqual(os.listdir(self.unc), [])

    def test_unknown_field_and_bad_version_are_permanent_errors(self):
        body = json.dumps({
            "type": "teach_request", "version": 1,
            "request_id": "req-00000001", "pairing_token": TOKEN,
            "requested_at": "x", "sneaky": True}).encode()
        status = self.send_request(payload=body)
        self.assertEqual(status["status"], "error")
        self.assertTrue(status["reason"].startswith("bad meta"))
        body = json.dumps({
            "type": "teach_request", "version": 2,
            "request_id": "req-00000001", "pairing_token": TOKEN,
        }).encode()
        status = self.send_request(payload=body)
        self.assertTrue(status["reason"].startswith("bad meta"))

    def test_malformed_json_and_id_mismatch(self):
        status = self.send_request(payload=b"{ not json")
        self.assertEqual(status["status"], "error")
        self.assertTrue(status["reason"].startswith("malformed"))
        body = json.dumps({
            "type": "teach_request", "version": 1,
            "request_id": "req-99999999", "pairing_token": TOKEN,
        }).encode()
        status = self.send_request(payload=body)
        self.assertEqual(status["status"], "error")
        self.assertIn("does not match its topic", status["reason"])
        self.assertEqual(self.provider_calls, [])

    def test_handler_never_raises_on_garbage(self):
        self.requests.handle(
            "animal_detector/x/teach/v1/request/req-00000001",
            b"\x00\xff\xfe", lambda rid, st: None)
        self.requests.handle("totally/unrelated", b"{}",
                             lambda rid, st: None)


class TestRateLimitAndDuplicates(OnDemandCase):
    def test_second_distinct_request_inside_window_is_rate_limited(self):
        first = self.send_request()
        self.assertEqual(first["status"], "sent")
        self.advance(2)
        second = self.send_request("req-00000002")
        self.assertEqual(second["status"], "rate_limited")
        self.assertEqual(len(self.provider_calls), 1)
        self.assertEqual(len(list_requested(self.unc)), 1)

    def test_duplicate_replay_returns_recorded_status_no_new_work(self):
        first = self.send_request()
        self.advance(2)
        replay = self.send_request()   # same request_id
        self.assertEqual(replay, first)
        self.assertEqual(len(self.provider_calls), 1)
        self.assertEqual(len(list_requested(self.unc)), 1)

    def test_window_does_not_restart_on_rate_limited_attempts(self):
        self.send_request()
        self.advance(4)
        self.assertEqual(
            self.send_request("req-00000002")["status"], "rate_limited")
        self.advance(2)   # 6 s after the ACCEPTED request
        self.assertEqual(
            self.send_request("req-00000003")["status"], "sent")


class TestReplacement(OnDemandCase):
    def test_new_request_replaces_waiting_requested_item(self):
        write_uncertain(
            self.unc, "uncertain_20261027-120000_512345.jpg",
            mtime=100)
        self.sync.sync_once()
        first = self.send_request()
        first_qid = first["question_id"]
        self.assertIn(first_qid, self.pub.questions)
        self.advance(10)
        second = self.send_request("req-00000002")
        self.assertEqual(second["status"], "sent")
        second_qid = second["question_id"]
        self.assertNotEqual(first_qid, second_qid)
        # Old file gone, old pair tombstoned, new item live —
        # and the genuine question was never touched.
        self.assertFalse(os.path.exists(
            os.path.join(self.unc, first_qid + ".jpg")))
        self.assertNotIn(first_qid, self.pub.questions)
        self.assertIn(second_qid, self.pub.questions)
        self.assertIn("uncertain_20261027-120000_512345",
                      self.pub.questions)
        # A late answer to the replaced item acks gone.
        ack = self.answer(first_qid, "yes")
        self.assertEqual(ack["status"], "gone")
        self.assertIs(ack["filed"], False)

    def test_answered_requested_item_is_not_replaced_but_cleared(self):
        first = self.send_request()
        qid = first["question_id"]
        ack = self.answer(qid, "yes")
        self.assertEqual(ack["status"], "filed")
        self.assertEqual(list_requested(self.unc), [])
        # Retry of the same answer is already_answered, even
        # for a fresh handler (answered-set rebuilt from disk).
        fresh = TeachAnswerHandler(self.unc, self.root, lambda: TOKEN)
        acks = []
        payload = {
            "type": "teach_answer", "version": 1,
            "question_id": qid, "pairing_token": TOKEN,
            "answered_at": "2026-10-27T21:07:00-02:30",
            "verdict": "yes",
        }
        fresh.handle(
            f"animal_detector/{NODE}/teach/v1/answer/{qid}",
            json.dumps(payload).encode(),
            lambda q, a: acks.append(a))
        self.assertEqual(acks[-1]["status"], "already_answered")


class TestPanelSeparation(OnDemandCase):
    def test_requested_frames_stay_out_of_the_panel_queue(self):
        write_uncertain(
            self.unc, "uncertain_20261027-120000_512345.jpg",
            mtime=100)
        status = self.send_request()
        panel_listing = feedback.list_unanswered(self.unc)
        self.assertEqual(
            [e["filename"] for e in panel_listing],
            ["uncertain_20261027-120000_512345.jpg"])
        teach_listing = list_teach_frames(self.unc)
        self.assertEqual(len(teach_listing), 2)
        requested = [e for e in teach_listing if e["requested"]]
        self.assertEqual(len(requested), 1)
        # The queue message counts the merged set.
        self.assertEqual(self.pub.queue["awaiting"], 2)
        self.assertEqual(self.pub.queue["pushed"], 2)
        self.assertEqual(status["question_id"],
                         teach_phone.question_id_for(requested[0]))


class TestRequestTopicsAndPayloads(unittest.TestCase):
    def test_status_payload_shapes(self):
        sent = teach_phone.build_request_status(
            "req-1", "sent", question_id="requested_20261027-210500")
        self.assertEqual(sent, {
            "request_id": "req-1", "status": "sent",
            "question_id": "requested_20261027-210500"})
        down = teach_phone.build_request_status(
            "req-1", "no_picture", reason="No picture right now")
        self.assertEqual(down["status"], "no_picture")
        self.assertNotIn("question_id", down)

    def test_request_id_question_id_shapes(self):
        self.assertTrue(
            teach_phone._REQUEST_ID_RE.match("req-00000001"))
        self.assertFalse(teach_phone._REQUEST_ID_RE.match("short"))
        self.assertTrue(teach_phone._QUESTION_ID_RE.match(
            "requested_20261027-210500"))
        self.assertTrue(teach_phone._QUESTION_ID_RE.match(
            "uncertain_20261027-210500_012345"))
        self.assertFalse(teach_phone._QUESTION_ID_RE.match(
            "requested_20261027-210500_abc"))
        self.assertFalse(teach_phone._QUESTION_ID_RE.match(
            "requested_2026102-210500"))


if __name__ == "__main__":
    unittest.main()


class TestMainWiring(unittest.TestCase):
    """The wiring itself is pinned in main.py's source — the
    1.12.69 flicker restack silently dropped the whole teach
    block from main() and every suite stayed green, because
    nothing asserted the wiring exists. These pins are the
    tripwire: if a future restack drops teach (or teach on
    demand) from main(), the suite goes red."""

    @classmethod
    def setUpClass(cls):
        path = os.path.join(
            os.path.dirname(__file__), "..", "app", "main.py")
        with open(path, encoding="utf-8") as fh:
            cls.source = fh.read()

    def test_teach_wiring_present(self):
        for needle in (
            "import teach_phone",
            "teach_phone.TeachAnswerHandler(",
            "teach_phone.TeachQuestionSync(",
            "publisher.enable_teach(",
            "teach_phone_stats",
            '"teach-sync"',
        ):
            self.assertIn(needle, self.source)

    def test_on_demand_wiring_present(self):
        for needle in (
            "teach_phone.TeachRequestHandler(",
            "request_handler",
            "publish_teach_request_status",
            "teach_request_handler.frame_provider",
            "teach_request_handler.on_registered",
        ):
            self.assertIn(needle, self.source)


class TestRequestIdEcho(OnDemandCase):
    """SPEC §14.10 (item 22): the requested item's meta echoes
    the request_id that minted it — persisted in the registry
    so it survives restarts; a registry-less requested file
    publishes flag-only."""

    def test_meta_echoes_the_minting_request(self):
        status = self.send_request("req-00000042")
        qid = status["question_id"]
        self.assertEqual(self.pub.metas[qid]["request_id"],
                         "req-00000042")
        self.assertIs(self.pub.metas[qid]["requested"], True)

    def test_echo_survives_a_fresh_sync_engine(self):
        status = self.send_request("req-00000042")
        qid = status["question_id"]
        pub2 = FakeSyncPublisher()
        sync2 = TeachQuestionSync(self.unc, lambda: TOKEN, pub2)
        sync2.sync_once()
        self.assertEqual(pub2.metas[qid]["request_id"],
                         "req-00000042")

    def test_registry_less_requested_file_is_flag_only(self):
        write_uncertain(self.unc, "requested_20261027-090000.jpg",
                        mtime=100)
        self.sync.sync_once()
        meta = self.pub.metas["requested_20261027-090000"]
        self.assertIs(meta["requested"], True)
        self.assertNotIn("request_id", meta)

    def test_replacement_prunes_the_registry(self):
        first = self.send_request("req-00000001")
        self.advance(10)
        second = self.send_request("req-00000002")
        index = teach_phone._load_requested_index(self.unc)
        self.assertEqual(
            index, {second["question_id"]: "req-00000002"})
        self.assertNotIn(first["question_id"], index)
