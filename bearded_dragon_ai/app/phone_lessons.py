"""Phone lessons — Dragon Learning contract v2 (v1.12.59).

The phone app's one job is: take a picture of the pet, the owner
outlines him, send. This module is the add-on half of that send.
The phone publishes two MQTT messages per lesson on the broker the
add-on is already connected to (no new ports, no new listeners):

    animal_detector/<node>/learning/v2/frame/<event_id>   binary JPEG
    animal_detector/<node>/learning/v2/meta/<event_id>    small JSON

Meta arrival is the commit point: a frame with no meta is never
filed. When both halves are present and the meta validates, the
lesson is filed through the SAME function the panel's own Teach
spot uses — feedback.record_boxed_bytes into feedback/boxed/ with
a line in verdicts.jsonl — so a phone lesson is a first-class
lesson: it counts toward the Learn trigger and is merged by
learn.merge_lessons exactly like a lesson taught in the panel.
The add-on then publishes a FILING ack (not a broker ack):

    animal_detector/<node>/learning/v2/ack/<event_id>
        {"event_id": ..., "status": "filed"|"duplicate"|"error",
         "filed": bool, "reason": ... (errors only)}

Dedupe: the stored filename is derived from the event
(phone_<event_id>.jpg) and a seen-set is rebuilt at startup from
verdicts.jsonl, so a phone retrying after a lost ack gets
"duplicate" and files nothing twice.

Pairing: every meta carries a per-install pairing token (separate
from the broker password) so other clients that can reach the
broker cannot file lessons. The token lives in
/share/animal_detector/pairing.json (0600), is compared with
hmac.compare_digest, and can be rotated from the panel.

Discipline (mirrors the old branch LearningHandler): a malformed
message is logged and dropped; this module never raises into the
MQTT callback thread. Training data only — nothing here touches
detection, presence, or the running model.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import secrets
import threading
import time
from datetime import datetime

import feedback

log = logging.getLogger(__name__)

#: Contract limits. The phone downscales to <=1 MB before sending;
#: the add-on allows double that before refusing, so a slightly
#: larger legitimate photo is an error, never a silent truncation.
MAX_FRAME_BYTES = 2 * 1024 * 1024
MAX_PENDING = 20
CACHE_TTL_SECONDS = 600.0

SOURCES = ("out_of_cage", "cage", "legacy")

_META_FIELDS = {
    "event_id", "type", "version", "pairing_token", "captured_at",
    "box", "camera_id", "source", "test",
}

_EVENT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
_TOPIC_RE = re.compile(
    r"^animal_detector/[^/]+/learning/v2/(frame|meta)/([^/]+)$")


class LessonError(Exception):
    """A permanent lesson problem — a retry of the same message
    will fail the same way, so the phone is told plainly."""


def phone_filename(event_id: str) -> str:
    """The stored lesson filename for one event (dedupe key)."""
    return f"phone_{event_id}.jpg"


def parse_v2_topic(topic: str):
    """(kind, event_id) for a v2 frame/meta topic, else None."""
    match = _TOPIC_RE.match(str(topic or ""))
    if not match:
        return None
    return match.group(1), match.group(2)


def box_to_corners(box) -> list:
    """Phone box {x, y, w, h} (top-left + size, frame fractions)
    to the corner box [x1, y1, x2, y2] feedback.py works in.

    Getting this conversion wrong silently mislabels every phone
    lesson, so it is strict: exactly the four phone fields, all
    numbers, origin inside the frame, positive size, and the far
    corner may not pass the frame edge (beyond float dust).
    """
    if not isinstance(box, dict):
        raise LessonError("box is missing or not an object")
    if set(box) != {"x", "y", "w", "h"}:
        raise LessonError("box must have exactly x, y, w, h")
    if any(isinstance(box[key], bool) for key in ("x", "y", "w", "h")):
        raise LessonError("box values must be numbers")
    try:
        x = float(box["x"])
        y = float(box["y"])
        w = float(box["w"])
        h = float(box["h"])
    except (TypeError, ValueError):
        raise LessonError("box values must be numbers")
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        raise LessonError("box origin is outside the frame")
    if not (0.0 < w <= 1.0 and 0.0 < h <= 1.0):
        raise LessonError("box size is outside the frame")
    if x + w > 1.001 or y + h > 1.001:
        raise LessonError("box extends past the frame edge")
    return [x, y, min(1.0, x + w), min(1.0, y + h)]


def validate_meta(raw, expected_token: str) -> dict:
    """Validate one meta message (bytes or dict) -> normalised dict.

    Raises LessonError with a plain, phone-showable reason for
    every rejection. The returned dict carries the corner box
    under "corners" (None for a pairing test message).
    """
    # Reason wording matters beyond this module: the phone marks a
    # lesson permanently failed when the ack reason STARTS with one
    # of its known permanent prefixes (pairing / box / bad meta /
    # malformed / too large / bad image — see the phone's queue
    # logic), and keeps retrying otherwise. Every permanent
    # rejection below therefore starts with one of those prefixes;
    # transient failures (over-cap, save failure) deliberately do
    # not, so the phone keeps the lesson queued and retries.
    if isinstance(raw, (bytes, bytearray)):
        try:
            raw = json.loads(bytes(raw).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise LessonError("bad meta: meta is not valid JSON")
    if not isinstance(raw, dict):
        raise LessonError("bad meta: meta is not a JSON object")
    unknown = set(raw) - _META_FIELDS
    if unknown:
        raise LessonError(
            "bad meta: unexpected field(s): "
            f"{', '.join(sorted(unknown))}")
    if raw.get("type") != "phone_lesson":
        raise LessonError("bad meta: type is not phone_lesson")
    if raw.get("version") != 2:
        raise LessonError("bad meta: version is not 2")
    event_id = raw.get("event_id")
    if not isinstance(event_id, str) or not _EVENT_ID_RE.match(event_id):
        raise LessonError("bad meta: event_id is missing or malformed")
    token = raw.get("pairing_token")
    if not isinstance(token, str) or not expected_token \
            or not hmac.compare_digest(token, expected_token):
        raise LessonError(
            "pairing token not recognised — connect again from "
            "Home Assistant")
    captured_at = raw.get("captured_at")
    if not isinstance(captured_at, str) or not captured_at.strip():
        raise LessonError("bad meta: captured_at is missing")
    source = raw.get("source", "out_of_cage")
    if source not in SOURCES:
        raise LessonError(f"bad meta: unknown lesson source: {source!r}")
    camera_id = raw.get("camera_id", "phone_camera")
    if not isinstance(camera_id, str) or len(camera_id) > 64:
        raise LessonError("bad meta: camera_id is malformed")
    if "test" in raw and not isinstance(raw.get("test"), bool):
        raise LessonError("bad meta: test must be true or false")
    is_test = raw.get("test") is True
    corners = None
    if not is_test:
        corners = box_to_corners(raw.get("box"))
    return {
        "event_id": event_id,
        "captured_at": captured_at,
        "source": source,
        "camera_id": camera_id,
        "test": is_test,
        "corners": corners,
    }


def build_ack(event_id: str, status: str, reason: str | None = None,
              test: bool = False) -> dict:
    """One ack payload. ``filed`` says whether the lesson is on
    file in the add-on's learning pool after this message — true
    for a fresh filing AND for a duplicate (it was filed before),
    false for errors and for the pairing test."""
    ack = {
        "event_id": event_id,
        "status": status,
        "filed": status in ("filed", "duplicate"),
    }
    if reason:
        ack["reason"] = reason
    if test:
        ack["test"] = "ok"
        ack["filed"] = False
    return ack


def load_seen_event_ids(feedback_root: str) -> set:
    """Event ids already filed as phone lessons, from the index.

    The index (verdicts.jsonl) is the persistence — no new
    database. A phone lesson's line names phone_<event_id>.jpg as
    its source_frame (and inside stored_as)."""
    seen = set()
    index_path = os.path.join(str(feedback_root), "verdicts.jsonl")
    try:
        with open(index_path, encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError:
        return seen
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        for key in ("source_frame", "stored_as"):
            name = os.path.basename(str(record.get(key) or ""))
            if name.startswith("phone_") and name.endswith(".jpg"):
                seen.add(name[len("phone_"):-len(".jpg")])
    return seen


def load_or_create_pairing_token(path: str) -> str:
    """The per-install pairing token, created once at ``path``
    (JSON, file mode 0600). A malformed existing file is replaced
    — a pairing nobody can use is worse than a fresh one, and
    re-pairing a phone takes seconds."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
        token = str(data.get("pairing_token") or "")
        if len(token) >= 32:
            return token
    except (OSError, ValueError):
        pass
    return rotate_pairing_token(path)


def rotate_pairing_token(path: str) -> str:
    """Generate and store a fresh pairing token (0600). Phones
    paired with the old token get a plain error ack and must
    connect again from Home Assistant."""
    token = secrets.token_hex(32)
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"pairing_token": token}, fh)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)
    return token


class PhoneLessonHandler:
    """Pairs frame+meta messages and files completed lessons.

    ``token_provider`` is a zero-arg callable returning the
    current pairing token (read live, so a panel rotation takes
    effect without a restart). ``ack`` is a callable
    (event_id, ack_dict) supplied by the transport (mqtt_pub).
    Thread-safe: paho delivers on its own thread.
    """

    def __init__(self, feedback_root: str, token_provider,
                 clock=time.monotonic):
        self._feedback_root = str(feedback_root)
        self._token_provider = token_provider
        self._clock = clock
        self._lock = threading.Lock()
        self._frames: dict = {}   # event_id -> (bytes, monotonic ts)
        self._metas: dict = {}    # event_id -> (meta dict, ts)
        self._seen = load_seen_event_ids(self._feedback_root)
        self._filed_count = 0
        self._last_filed_at: str | None = None

    # -- transport entry point -------------------------------------
    def handle(self, topic: str, payload, ack) -> None:
        """One inbound v2 message. Never raises."""
        try:
            self._handle(topic, payload, ack)
        except Exception:
            log.exception("phone lesson handling failed for %s", topic)

    def _handle(self, topic: str, payload, ack) -> None:
        parsed = parse_v2_topic(topic)
        if parsed is None:
            log.warning("phone lesson on unexpected topic %s — dropped",
                        topic)
            return
        kind, event_id = parsed
        if not _EVENT_ID_RE.match(event_id):
            log.warning("phone lesson with malformed event id — dropped")
            return
        with self._lock:
            self._purge_expired()
            if kind == "frame":
                self._take_frame(event_id, payload, ack)
            else:
                self._take_meta(event_id, payload, ack)

    def _take_frame(self, event_id: str, payload, ack) -> None:
        data = bytes(payload or b"")
        if not data:
            ack(event_id, build_ack(
                event_id, "error",
                reason="bad image: photo is empty"))
            return
        if len(data) > MAX_FRAME_BYTES:
            ack(event_id, build_ack(
                event_id, "error",
                reason=f"too large: photo is too large ({len(data)} bytes)"))
            return
        if event_id not in self._frames \
                and len(self._frames) >= MAX_PENDING:
            ack(event_id, build_ack(
                event_id, "error",
                reason="too many photos waiting — try again shortly"))
            return
        self._frames[event_id] = (data, self._clock())
        self._try_complete(event_id, ack)

    def _take_meta(self, event_id: str, payload, ack) -> None:
        try:
            meta = validate_meta(payload, self._token_provider())
        except LessonError as exc:
            ack(event_id, build_ack(event_id, "error", reason=str(exc)))
            return
        if meta["event_id"] != event_id:
            ack(event_id, build_ack(
                event_id, "error",
                reason="bad meta: event_id does not match its topic"))
            return
        if meta["test"]:
            # Pairing verification: token checked, nothing filed.
            ack(event_id, build_ack(event_id, "test_ok", test=True))
            return
        self._metas[event_id] = (meta, self._clock())
        self._try_complete(event_id, ack)

    # -- completion --------------------------------------------------
    def _try_complete(self, event_id: str, ack) -> None:
        frame = self._frames.get(event_id)
        item = self._metas.get(event_id)
        if frame is None or item is None:
            return
        data = frame[0]
        meta = item[0]
        del self._frames[event_id]
        del self._metas[event_id]
        if event_id in self._seen:
            ack(event_id, build_ack(event_id, "duplicate"))
            return
        try:
            feedback.record_boxed_bytes(
                data, phone_filename(event_id), meta["corners"],
                self._feedback_root)
        except ValueError as exc:
            ack(event_id, build_ack(event_id, "error", reason=str(exc)))
            return
        except OSError:
            log.exception("could not file phone lesson %s", event_id)
            ack(event_id, build_ack(
                event_id, "error",
                reason="could not save that lesson"))
            return
        self._seen.add(event_id)
        self._filed_count += 1
        self._last_filed_at = datetime.now().astimezone().isoformat()
        log.info("phone lesson filed: %s", phone_filename(event_id))
        ack(event_id, build_ack(event_id, "filed"))

    def _purge_expired(self) -> None:
        now = self._clock()
        for store in (self._frames, self._metas):
            expired = [key for key, (_v, ts) in store.items()
                       if now - ts > CACHE_TTL_SECONDS]
            for key in expired:
                del store[key]

    # -- panel stats ---------------------------------------------------
    def stats(self) -> dict:
        with self._lock:
            return {
                "filed_count": self._filed_count,
                "last_filed_at": self._last_filed_at,
                "pending": len(set(self._frames) | set(self._metas)),
            }
