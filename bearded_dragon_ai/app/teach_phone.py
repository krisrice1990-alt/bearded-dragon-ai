"""Teach-to-phone — teach contract v1 (companion to learning v2).

The panel's Teach queue (the uncertain frames the collector saves
in the uncertain dir) becomes answerable in the Dragon Learner
phone app, over the SAME broker connection and the SAME pairing
as phone lessons (app/phone_lessons.py). Full design:
docs — teach-to-phone SPEC (~/workspace/teach-to-phone/SPEC.md).

Downlink (add-on -> phone), retained QoS 1:

    animal_detector/<node>/teach/v1/question/<question_id>
        binary — the SEALED view copy (never a plaintext picture)
    animal_detector/<node>/teach/v1/meta/<question_id>
        small JSON; published after its question — meta arrival
        is the phone's commit point
    animal_detector/<node>/teach/v1/queue
        {"awaiting", "pushed"} totals; published LAST in every
        sync pass, so pushed always equals the number of live
        published question+meta pairs at publish time

Uplink (phone -> add-on), one small JSON per answer:

    animal_detector/<node>/teach/v1/answer/<question_id>
    animal_detector/<node>/teach/v1/ack/<question_id>
        {"question_id", "status": filed|already_answered|gone|
         error, "filed": bool, "reason"?} — a FILING ack, like v2:
        it states what actually happened to the lesson.

question_id is the uncertain frame's filename stem. The add-on is
the source of truth: the queue IS the uncertain dir plus
verdicts.jsonl. A phone answer files through the exact functions
the panel's own /answer calls — feedback.record_verdict /
feedback.record_boxed with the original frame path — so a
phone-filed lesson is indistinguishable from a panel-filed one.
Withdrawal is a retained tombstone (zero-byte publish) when a
frame leaves the dir: answered anywhere, or pruned.

Lockdown (SPEC §10): no new listener/port/endpoint; answers are
accepted only with the current pairing token (hmac.compare_digest,
read live — a panel rotation rejects old pairings immediately);
question pictures are SEALED under keys derived from the pairing
token before they are published, because on a shared broker any
authenticated client can subscribe to any topic — the ciphertext
is what makes the picture openable only by the paired device.
Rotation also re-seals: the sync engine watches the token
fingerprint and republishes the live set under the new token.

Sealing construction (stdlib only — the add-on's dependency set
has no AEAD library; SPEC §10.3), byte-pinned so the phone opens
exactly what this seals:

  HKDF-SHA256, salt = 32 zero bytes, IKM = the pairing token
  STRING's UTF-8 bytes (not hex-decoded), info "teach/v1 enc" /
  "teach/v1 mac", L = 32 for both sub-keys; keystream block i =
  HMAC(K_enc, nonce || i as 8-byte big-endian), i from 0;
  tag = HMAC(K_mac, b"teach/v1" || nonce || ciphertext);
  nonce/tag ride in the meta as base64url WITHOUT padding.

Discipline mirrors phone_lessons: malformed messages are logged
and dropped or error-acked; nothing here raises into the MQTT
callback thread. Training data only — detection, presence and
zones are untouched.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime

import feedback
from phone_lessons import LessonError, box_to_corners

log = logging.getLogger(__name__)

#: Contract constants (SPEC §6/§7/§9).
TEACH_PUSH_CAP = 20
VIEW_MAX_DIM = 960
VIEW_FALLBACK_DIM = 720
VIEW_TARGET_BYTES = 250_000
VIEW_MAX_BYTES = 512_000
SYNC_INTERVAL_S = 15

SEAL_ALG = "hmac-sha256-ctr+etm/v1"
_NONCE_BYTES = 16

_VERDICTS = ("yes", "no", "boxed")
_ANSWER_FIELDS = {
    "type", "version", "question_id", "pairing_token",
    "answered_at", "verdict", "box",
}

# A question_id is the stem of a collector filename
# (feedback._FRAME_RE without the .jpg): topic-safe by shape.
_QUESTION_ID_RE = re.compile(
    r"^uncertain_\d{8}-\d{6}_\d+(?:\.\d+)?(?:_\d+)?$")
_TOPIC_RE = re.compile(
    r"^animal_detector/[^/]+/teach/v1/answer/([^/]+)$")
_EXIF_ORIENTATION_TAG = 0x0112


class TeachError(Exception):
    """A permanent answer problem — a retry of the same message
    will fail the same way (same convention as LessonError)."""


class SkipQuestion(Exception):
    """This frame must not be published to the phone.

    ``reason`` is one of "oversize" / "orientation" /
    "bad_image" — counted in diagnostics; the frame stays fully
    answerable in the panel either way.
    """

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


# ------------------------------------------------------------------
# Sealing (SPEC §10.3, byte-pinned)
# ------------------------------------------------------------------

def _hkdf_sha256(ikm: bytes, salt: bytes, info: bytes,
                 length: int) -> bytes:
    """HKDF (RFC 5869) over HMAC-SHA256."""
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    okm = b""
    block = b""
    counter = 1
    while len(okm) < length:
        block = hmac.new(
            prk, block + info + bytes([counter]),
            hashlib.sha256).digest()
        okm += block
        counter += 1
    return okm[:length]


def derive_keys(pairing_token: str) -> tuple[bytes, bytes]:
    """(K_enc, K_mac) for one pairing token, per the pins:
    salt = 32 zero bytes; IKM = the token STRING's UTF-8 bytes;
    info ASCII "teach/v1 enc" / "teach/v1 mac"; L = 32 each."""
    ikm = str(pairing_token).encode("utf-8")
    salt = b"\x00" * 32
    return (
        _hkdf_sha256(ikm, salt, b"teach/v1 enc", 32),
        _hkdf_sha256(ikm, salt, b"teach/v1 mac", 32),
    )


def token_fingerprint(pairing_token: str) -> str:
    """A short keyed hash of the token — enough to notice a
    rotation, useless for reconstructing or using the token.
    The token itself is never published, stored or logged."""
    return hmac.new(
        str(pairing_token).encode("utf-8"),
        b"teach/v1 fingerprint", hashlib.sha256).hexdigest()[:16]


def _keystream(k_enc: bytes, nonce: bytes, nbytes: int) -> bytes:
    out = bytearray()
    i = 0
    while len(out) < nbytes:
        out += hmac.new(
            k_enc, nonce + i.to_bytes(8, "big"),
            hashlib.sha256).digest()
        i += 1
    return bytes(out[:nbytes])


def _b64url(data: bytes) -> str:
    """base64url (RFC 4648 §5) WITHOUT padding — the meta form."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(text: str) -> bytes:
    if not isinstance(text, str):
        raise ValueError("not a string")
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def seal_view(pairing_token: str, plaintext: bytes,
              nonce: bytes | None = None) -> dict:
    """Seal one view copy. Returns {"nonce", "ciphertext", "tag"}
    (raw bytes); the meta carries nonce/tag via _b64url."""
    if nonce is None:
        nonce = secrets.token_bytes(_NONCE_BYTES)
    k_enc, k_mac = derive_keys(pairing_token)
    stream = _keystream(k_enc, nonce, len(plaintext))
    ciphertext = bytes(a ^ b for a, b in zip(plaintext, stream))
    tag = hmac.new(
        k_mac, b"teach/v1" + nonce + ciphertext,
        hashlib.sha256).digest()
    return {"nonce": nonce, "ciphertext": ciphertext, "tag": tag}


def open_view(pairing_token: str, nonce: bytes, ciphertext: bytes,
              tag: bytes) -> bytes | None:
    """Verify-then-decrypt (encrypt-then-MAC): any tampering or a
    wrong token yields None — no bytes are released."""
    k_enc, k_mac = derive_keys(pairing_token)
    expected = hmac.new(
        k_mac, b"teach/v1" + nonce + ciphertext,
        hashlib.sha256).digest()
    if not hmac.compare_digest(expected, bytes(tag)):
        return None
    stream = _keystream(k_enc, nonce, len(ciphertext))
    return bytes(a ^ b for a, b in zip(ciphertext, stream))


# ------------------------------------------------------------------
# View copy (SPEC §6)
# ------------------------------------------------------------------

def make_view_copy(data: bytes):
    """The downlink view copy for one uncertain frame.

    Returns (jpeg_bytes, (view_w, view_h), (frame_w, frame_h)).
    Downscale only, aspect always preserved, never cropped or
    padded — box fractions drawn on the view copy map 1:1 onto
    the original. A frame already small enough (<= 960 px long
    edge and <= the byte target) passes through byte-identical,
    exactly the picture the panel serves.

    Raises SkipQuestion: "orientation" for EXIF orientation
    2..8 (browsers auto-apply it, Android BitmapFactory does
    not — and transposing would put drawn fractions on a
    different pixel grid than the original filing uses; the
    frame stays panel-only), "oversize" when no encode in the
    quality ladder fits the hard cap, "bad_image" when the
    frame cannot be decoded at all.
    """
    from PIL import Image

    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise SkipQuestion("bad_image")
    frame_size = img.size
    try:
        exif = img.getexif()
        orientation = exif.get(_EXIF_ORIENTATION_TAG) if exif else None
    except Exception:
        orientation = None
    if orientation is not None and orientation != 1:
        raise SkipQuestion("orientation")
    if max(frame_size) <= VIEW_MAX_DIM and len(data) <= VIEW_TARGET_BYTES:
        return data, frame_size, frame_size
    rgb = img.convert("RGB")
    best = None  # (bytes, size)
    for max_dim in (VIEW_MAX_DIM, VIEW_FALLBACK_DIM):
        scale = min(1.0, max_dim / max(frame_size))
        if scale < 1.0:
            size = (max(1, round(frame_size[0] * scale)),
                    max(1, round(frame_size[1] * scale)))
            work = rgb.resize(size, Image.LANCZOS)
        else:
            size = frame_size
            work = rgb
        for quality in (75, 60, 45):
            buf = io.BytesIO()
            work.save(buf, format="JPEG", quality=quality)
            encoded = buf.getvalue()
            if best is None or len(encoded) < len(best[0]):
                best = (encoded, size)
            if len(encoded) <= VIEW_TARGET_BYTES:
                return encoded, size, frame_size
    if best is not None and len(best[0]) <= VIEW_MAX_BYTES:
        return best[0], best[1], frame_size
    raise SkipQuestion("oversize")


def question_id_for(entry: dict) -> str:
    """The contract id for one list_unanswered() entry."""
    filename = str(entry.get("filename") or "")
    return filename[:-len(".jpg")] if filename.endswith(".jpg") \
        else filename


def build_question(entry: dict, pairing_token: str):
    """(sealed_bytes, meta_dict) for one unanswered frame.

    The meta's field set is closed (SPEC §4.2): nothing else —
    no filename (it is question_id + ".jpg"), no pet name (the
    phone holds it from pairing), no credential or config ever.
    Raises SkipQuestion when the frame must not be published,
    OSError when the frame cannot be read.
    """
    with open(entry["path"], "rb") as fh:
        data = fh.read()
    view, view_size, frame_size = make_view_copy(data)
    sealed = seal_view(pairing_token, view)
    meta = {
        "type": "teach_question",
        "version": 1,
        "question_id": question_id_for(entry),
        "captured_at": entry.get("timestamp"),
        "confidence": entry.get("confidence"),
        "enc": {
            "alg": SEAL_ALG,
            "nonce": _b64url(sealed["nonce"]),
            "tag": _b64url(sealed["tag"]),
        },
        "view": {
            "width": view_size[0],
            "height": view_size[1],
            "bytes": len(sealed["ciphertext"]),
        },
        "frame": {"width": frame_size[0], "height": frame_size[1]},
    }
    return sealed["ciphertext"], meta


# ------------------------------------------------------------------
# Acks + answered-set (SPEC §4.6 / §7)
# ------------------------------------------------------------------

def build_teach_ack(question_id: str, status: str,
                    reason: str | None = None) -> dict:
    """One teach ack. ``filed`` mirrors v2's definition: a lesson
    for this question is on file after this message — true for a
    fresh filing AND for already_answered, false for gone (the
    frame vanished unfiled) and for errors."""
    ack = {
        "question_id": question_id,
        "status": status,
        "filed": status in ("filed", "already_answered"),
    }
    if reason:
        ack["reason"] = reason
    return ack


def load_answered_question_ids(feedback_root: str) -> set:
    """Question ids already answered, rebuilt from verdicts.jsonl.

    A panel or phone filing of an uncertain frame records the
    frame's path as source_frame; its basename is the collector
    filename, whose stem is the question id. Snapshot/live/phone
    filings name other files and never match the collector
    pattern, so they cannot masquerade as Teach answers."""
    answered = set()
    index_path = os.path.join(str(feedback_root), "verdicts.jsonl")
    try:
        with open(index_path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return answered
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        name = os.path.basename(str(record.get("source_frame") or ""))
        if name.endswith(".jpg") and _QUESTION_ID_RE.match(name[:-4]):
            answered.add(name[:-4])
    return answered


def parse_answer_topic(topic: str):
    """The question_id from a teach/v1 answer topic, else None."""
    match = _TOPIC_RE.match(str(topic or ""))
    return match.group(1) if match else None


def validate_answer(raw, expected_token: str) -> dict:
    """Validate one answer message (bytes or dict) -> normalised
    {"question_id", "verdict", "corners"}.

    Reason wording follows v2's discipline: every PERMANENT
    rejection starts with one of the phone's known prefixes
    (pairing / box / bad meta / malformed / too large / bad
    image) so its queue logic marks the answer permanently
    failed; transient failures never come from here. The pairing
    token is checked first, right after the JSON parse — a
    stranger who can reach the broker but is not paired files
    nothing and learns nothing beyond "not recognised".
    """
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = json.loads(bytes(raw).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TeachError("malformed: answer is not valid JSON")
    if not isinstance(raw, dict):
        raise TeachError("bad meta: answer is not a JSON object")
    token = raw.get("pairing_token")
    if not isinstance(token, str) or not expected_token \
            or not hmac.compare_digest(token, expected_token):
        raise TeachError(
            "pairing token not recognised — connect again from "
            "Home Assistant")
    unknown = set(raw) - _ANSWER_FIELDS
    if unknown:
        # A "boxes" field lands here too — multi-box object
        # lessons are panel-only in teach/v1, and the contract
        # rejects them loudly rather than filing a dragon-only
        # lesson by accident (SPEC §4.5).
        raise TeachError(
            "bad meta: unexpected field(s): "
            f"{', '.join(sorted(unknown))}")
    if raw.get("type") != "teach_answer":
        raise TeachError("bad meta: type is not teach_answer")
    if raw.get("version") != 1:
        raise TeachError("bad meta: version is not 1")
    question_id = raw.get("question_id")
    if not isinstance(question_id, str) \
            or not _QUESTION_ID_RE.match(question_id):
        raise TeachError("bad meta: question_id is missing or malformed")
    answered_at = raw.get("answered_at")
    if answered_at is not None and not isinstance(answered_at, str):
        raise TeachError("bad meta: answered_at is malformed")
    verdict = raw.get("verdict")
    if verdict not in _VERDICTS:
        raise TeachError(f"bad meta: unknown verdict: {verdict!r}")
    corners = None
    if verdict == "boxed":
        corners = box_to_corners(raw.get("box"))
    elif "box" in raw:
        raise TeachError(
            "bad meta: a box is only for a boxed verdict")
    return {
        "question_id": question_id,
        "verdict": verdict,
        "corners": corners,
    }


# ------------------------------------------------------------------
# Answer handler (SPEC §8)
# ------------------------------------------------------------------

class TeachAnswerHandler:
    """Files phone answers through the panel's own feedback path.

    ``token_provider`` is the live pairing-token callable (shared
    with the phone-lessons handler, so a panel rotation applies
    here at the same instant). ``after_filed`` is an optional
    callable(question_id) invoked after a successful filing —
    main wires it to the sync engine so the answered question is
    withdrawn from the retained set at once. Thread-safe; never
    raises into the MQTT callback thread.
    """

    def __init__(self, uncertain_dir: str, feedback_root: str,
                 token_provider):
        self._uncertain_dir = str(uncertain_dir)
        self._feedback_root = str(feedback_root)
        self._token_provider = token_provider
        self._lock = threading.Lock()
        self._answered = load_answered_question_ids(self._feedback_root)
        self._filed_count = 0
        self._last_filed_at: str | None = None
        self.after_filed = None

    def handle(self, topic: str, payload, ack) -> None:
        """One inbound teach/v1 answer. Never raises."""
        try:
            self._handle(topic, payload, ack)
        except Exception:
            log.exception("teach answer handling failed for %s", topic)

    def _handle(self, topic: str, payload, ack) -> None:
        question_id = parse_answer_topic(topic)
        if question_id is None:
            log.warning("teach answer on unexpected topic %s — dropped",
                        topic)
            return
        if not _QUESTION_ID_RE.match(question_id):
            log.warning(
                "teach answer with malformed question id — dropped")
            ack(question_id, build_teach_ack(
                question_id, "error",
                reason="bad meta: question_id is malformed"))
            return
        try:
            answer = validate_answer(payload, self._token_provider())
        except (TeachError, LessonError) as exc:
            reason = str(exc)
            if reason.startswith("pairing"):
                # Lockdown (SPEC §10.2): a wrong-token answer is a
                # security event worth a visible log line — the
                # question id only, never the token.
                log.warning(
                    "teach answer for %s rejected: pairing token "
                    "not recognised", question_id)
            ack(question_id, build_teach_ack(
                question_id, "error", reason=reason))
            return
        if answer["question_id"] != question_id:
            ack(question_id, build_teach_ack(
                question_id, "error",
                reason="bad meta: question_id does not match its topic"))
            return
        with self._lock:
            self._file_answer(question_id, answer, ack)

    def _file_answer(self, question_id: str, answer: dict,
                     ack) -> None:
        if question_id in self._answered:
            ack(question_id, build_teach_ack(
                question_id, "already_answered"))
            return
        entry = self._resolve(question_id)
        if entry is None:
            # Not live: either answered since our startup snapshot
            # (the panel, most likely) or pruned unfiled. Refresh
            # the answered-set from disk before concluding.
            self._answered |= load_answered_question_ids(
                self._feedback_root)
            status = ("already_answered"
                      if question_id in self._answered else "gone")
            ack(question_id, build_teach_ack(question_id, status))
            return
        try:
            if answer["verdict"] == "boxed":
                feedback.record_boxed(
                    entry["path"], answer["corners"],
                    self._feedback_root)
            else:
                feedback.record_verdict(
                    entry["path"], answer["verdict"],
                    self._feedback_root)
        except ValueError as exc:
            # feedback's own box messages start with "box" — a
            # permanent rejection, worded for the phone as-is.
            ack(question_id, build_teach_ack(
                question_id, "error", reason=str(exc)))
            return
        except FileNotFoundError:
            # The panel won a race between resolve and filing.
            # Re-resolve once: its fresh verdict line (or the
            # prune) decides the truthful ack.
            self._answered |= load_answered_question_ids(
                self._feedback_root)
            status = ("already_answered"
                      if question_id in self._answered else "gone")
            ack(question_id, build_teach_ack(question_id, status))
            return
        except OSError:
            log.exception(
                "could not file teach answer %s", question_id)
            ack(question_id, build_teach_ack(
                question_id, "error",
                reason="could not save that answer"))
            return
        self._answered.add(question_id)
        self._filed_count += 1
        self._last_filed_at = datetime.now().astimezone().isoformat()
        log.info("teach answer filed from phone: %s (%s)",
                 question_id, answer["verdict"])
        if self.after_filed is not None:
            try:
                self.after_filed(question_id)
            except Exception:
                # Withdrawal is reconciled by the next sync pass
                # regardless; it must never eat the filing ack.
                log.exception(
                    "teach after-filed hook failed for %s", question_id)
        ack(question_id, build_teach_ack(question_id, "filed"))

    def _resolve(self, question_id: str):
        """The live list_unanswered() entry for one id, or None.

        The id is only ever MATCHED against a fresh listing —
        never turned into a filesystem path directly."""
        filename = question_id + ".jpg"
        for entry in feedback.list_unanswered(self._uncertain_dir):
            if entry["filename"] == filename:
                return entry
        return None

    def stats(self) -> dict:
        with self._lock:
            return {
                "answers_filed": self._filed_count,
                "last_answer_at": self._last_filed_at,
            }


# ------------------------------------------------------------------
# Sync engine (SPEC §7)
# ------------------------------------------------------------------

class TeachQuestionSync:
    """Keeps the retained teach/v1 topics equal to the queue.

    ``publisher`` is the MqttPublisher (or a test fake) with the
    publish_teach_* / withdraw_teach_question methods. A pass:

      1. lists the true queue (feedback.list_unanswered),
      2. computes the desired set — the newest TEACH_PUSH_CAP
         publishable questions (skips never consume a slot),
      3. issues ALL question/meta publishes and tombstones,
      4. publishes teach/v1/queue LAST (the §4.3 completeness
         guarantee rides on this ordering).

    Published-set bookkeeping is in-memory (question_id -> file
    signature + sealing-token fingerprint); a restarted engine
    republishes the full current set, and a token-fingerprint
    change force-republishes it sealed under the new token.
    """

    def __init__(self, uncertain_dir: str, token_provider, publisher):
        self._uncertain_dir = str(uncertain_dir)
        self._token_provider = token_provider
        self._publisher = publisher
        self._lock = threading.Lock()
        self._published: dict = {}   # qid -> (size, mtime, fingerprint)
        self._skipped: dict = {}     # qid -> (size, mtime, reason)
        self._last_queue: tuple | None = None  # (awaiting, pushed)
        self._passes = 0
        self._last_sync_at: str | None = None

    # -- passes ------------------------------------------------------
    def reconcile(self) -> None:
        """Full reconcile (connect/reconnect): republish the
        whole current set, withdraw anything no longer live."""
        self.sync_once(force_republish=True)

    def sync_once(self, force_republish: bool = False) -> dict:
        with self._lock:
            return self._sync_pass(force_republish)

    def _sync_pass(self, force_republish: bool) -> dict:
        token = self._token_provider()
        fingerprint = token_fingerprint(token)
        entries = feedback.list_unanswered(self._uncertain_dir)
        awaiting = len(entries)
        desired: dict = {}   # qid -> (entry, sig)
        publish: list = []   # (entry, sig) needing (re)publish
        for entry in entries:
            if len(desired) >= TEACH_PUSH_CAP:
                break
            qid = question_id_for(entry)
            sig = self._signature(entry)
            if sig is None:
                continue  # vanished between glob and stat
            skip = self._skipped.get(qid)
            if skip is not None and skip[:2] == sig:
                continue  # known-unpublishable; consumes no slot
            current = self._published.get(qid)
            if current is not None and current[:2] == sig \
                    and current[2] == fingerprint \
                    and not force_republish:
                desired[qid] = (entry, sig)
                continue
            try:
                sealed, meta = build_question(entry, token)
            except SkipQuestion as exc:
                self._skipped[qid] = (sig[0], sig[1], exc.reason)
                log.info(
                    "teach question %s not published (%s) — "
                    "panel-only", qid, exc.reason)
                continue
            except OSError:
                continue  # vanished mid-pass; not desired
            desired[qid] = (entry, sig)
            publish.append((qid, sig, sealed, meta))
        withdraw = [qid for qid in self._published if qid not in desired]
        # Ordering rule (§7): every question/meta publish and
        # every tombstone goes out BEFORE the queue message.
        for qid in withdraw:
            self._publisher.withdraw_teach_question(qid)
            del self._published[qid]
        for qid, sig, sealed, meta in publish:
            self._publisher.publish_teach_question(qid, sealed)
            self._publisher.publish_teach_meta(qid, meta)
            self._published[qid] = (sig[0], sig[1], fingerprint)
            self._skipped.pop(qid, None)
        pushed = len(self._published)
        if (awaiting, pushed) != self._last_queue or force_republish:
            self._publisher.publish_teach_queue({
                "type": "teach_queue",
                "version": 1,
                "awaiting": awaiting,
                "pushed": pushed,
                "ts": datetime.now().astimezone().isoformat(),
            })
            self._last_queue = (awaiting, pushed)
        self._passes += 1
        self._last_sync_at = datetime.now().astimezone().isoformat()
        return self._stats_locked(awaiting)

    def note_filed(self, question_id: str) -> None:
        """A phone answer just filed this question (handler hook):
        withdraw it at once and refresh the queue totals — the
        tombstone still precedes the queue message. A publish
        failure here is logged, never raised: the next sync pass
        reconciles regardless."""
        with self._lock:
            try:
                if question_id in self._published:
                    self._publisher.withdraw_teach_question(question_id)
                    del self._published[question_id]
                awaiting = len(feedback.list_unanswered(
                    self._uncertain_dir))
                pushed = len(self._published)
                if (awaiting, pushed) != self._last_queue:
                    self._publisher.publish_teach_queue({
                        "type": "teach_queue",
                        "version": 1,
                        "awaiting": awaiting,
                        "pushed": pushed,
                        "ts": datetime.now().astimezone().isoformat(),
                    })
                    self._last_queue = (awaiting, pushed)
            except Exception:
                log.exception(
                    "teach withdrawal after filing failed for %s",
                    question_id)

    # -- helpers -------------------------------------------------------
    @staticmethod
    def _signature(entry: dict):
        try:
            size = os.path.getsize(entry["path"])
        except OSError:
            return None
        return (size, entry.get("mtime"))

    def stats(self) -> dict:
        with self._lock:
            return self._stats_locked(None)

    def _stats_locked(self, awaiting) -> dict:
        if awaiting is None:
            awaiting = len(feedback.list_unanswered(self._uncertain_dir))
        skipped = {}
        for _qid, (_s, _m, reason) in self._skipped.items():
            skipped[reason] = skipped.get(reason, 0) + 1
        return {
            "awaiting": awaiting,
            "published": len(self._published),
            "skipped_oversize": skipped.get("oversize", 0),
            "skipped_orientation": skipped.get("orientation", 0),
            "skipped_bad_image": skipped.get("bad_image", 0),
            "sync_passes": self._passes,
            "last_sync_at": self._last_sync_at,
        }
