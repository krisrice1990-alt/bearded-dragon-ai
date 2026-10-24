"""Learning App inbox — receive user-labelled training examples.

Implements the add-on side of docs/LEARNING_CONTRACT.md (v1). The
phone Learning App publishes one JSON object per labelled example to
``animal_detector/<node>/learning/inbox`` and a retained status object
to ``animal_detector/<node>/learning/status``, over the SAME
authenticated MQTT connection this add-on already opens for
publishing (see app/mqtt_pub.py). This module is only the parsing /
validation / storage half — it opens no connections of any kind.

Storage is stdlib sqlite3: one row per event in ``learning_examples``,
``event_id`` as PRIMARY KEY, so a re-delivered message is a counted
no-op ("duplicate"), never an error and never a second row.

Validation policy (contract): required fields must be present and of
the right type; ``confirmed_label`` / ``behaviour_tag`` /
``ai_prediction`` / ``verification`` are closed enums;
``behaviour_tag`` is metadata, never a model class; a box is null or
{x, y, w, h} each in 0..1 with w/h > 0; ``ai_confidence`` is null or
in 0..1; ``version`` must be 1 and ``type`` must match the topic.
Anything else raises ValueError with a plain reason — the caller logs
it and drops the message; a malformed message must never crash the
worker.
"""
from __future__ import annotations

import json
import logging
import math
import os
import sqlite3
import threading
from datetime import datetime, timezone

log = logging.getLogger(__name__)

CONTRACT_VERSION = 1

CONFIRMED_LABELS = ("bearded_dragon", "no_dragon")
BEHAVIOUR_TAGS = (
    "basking",
    "in_hide",
    "moving",
    "eating",
    "drinking",
    "digging",
    "other",
    "uncertain",
)
VERIFICATION_STATES = ("confirmed", "corrected", "unconfirmed")

DEFAULT_LEARNING_DB_PATH = "/share/animal_detector/learning.db"


# -- parsing helpers -----------------------------------------------------

def _decode(payload) -> dict:
    if isinstance(payload, (bytes, bytearray)):
        try:
            text = bytes(payload).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError(f"payload is not valid UTF-8: {exc}") from exc
    elif isinstance(payload, str):
        text = payload
    else:
        raise ValueError(
            f"payload must be bytes or str, got {type(payload).__name__}")
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"payload is not valid JSON: {exc}") from exc
    if not isinstance(obj, dict):
        raise ValueError("payload must be a single JSON object")
    return obj


def _require(obj: dict, field: str):
    if field not in obj:
        raise ValueError(f"missing required field: {field}")
    return obj[field]


def _require_str(obj: dict, field: str) -> str:
    value = _require(obj, field)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    return value


def _optional_str(obj: dict, field: str):
    value = obj.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string or null")
    return value


def _check_type_and_version(obj: dict, expected_type: str) -> None:
    msg_type = _require(obj, "type")
    if msg_type != expected_type:
        raise ValueError(f"type must be {expected_type!r}, got {msg_type!r}")
    version = _require(obj, "version")
    if isinstance(version, bool) or version != CONTRACT_VERSION:
        raise ValueError(
            f"version must be {CONTRACT_VERSION}, got {version!r}")


def _check_iso8601(value, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be an ISO-8601 timestamp string")
    try:
        datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(
            f"{field} is not a valid ISO-8601 timestamp: {value!r}")
    return value


def _check_enum(value, field: str, allowed, *, nullable: bool = False):
    if value is None and nullable:
        return None
    if value not in allowed:
        raise ValueError(
            f"{field} must be one of {list(allowed)}"
            + (" or null" if nullable else "")
            + f", got {value!r}")
    return value


def _check_box(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("box must be an object {x, y, w, h} or null")
    box = {}
    for key in ("x", "y", "w", "h"):
        if key not in value:
            raise ValueError(f"box is missing key: {key}")
        coord = value[key]
        if isinstance(coord, bool) or not isinstance(coord, (int, float)):
            raise ValueError(f"box.{key} must be a number, got {coord!r}")
        coord = float(coord)
        if not math.isfinite(coord) or not 0.0 <= coord <= 1.0:
            raise ValueError(f"box.{key} must be between 0 and 1, got {coord}")
        box[key] = coord
    if box["w"] <= 0.0 or box["h"] <= 0.0:
        raise ValueError("box.w and box.h must be greater than 0")
    return box


def _check_confidence(value):
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"ai_confidence must be a number or null, got {value!r}")
    value = float(value)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueError(f"ai_confidence must be between 0 and 1, got {value}")
    return value


# -- contract messages -----------------------------------------------------

def parse_event(payload) -> dict:
    """Validate one learning_example message. Returns a normalised dict
    (defaults filled for optional fields) or raises ValueError."""
    obj = _decode(payload)
    _check_type_and_version(obj, "learning_example")

    notes = obj.get("notes", "")
    if not isinstance(notes, str):
        raise ValueError("notes must be a string")
    image_included = obj.get("image_included", False)
    if not isinstance(image_included, bool):
        raise ValueError("image_included must be true or false")

    return {
        "event_id": _require_str(obj, "event_id"),
        "type": "learning_example",
        "version": CONTRACT_VERSION,
        "captured_at": _check_iso8601(
            _require(obj, "captured_at"), "captured_at"),
        "confirmed_label": _check_enum(
            _require(obj, "confirmed_label"), "confirmed_label",
            CONFIRMED_LABELS),
        "behaviour_tag": _check_enum(
            obj.get("behaviour_tag"), "behaviour_tag", BEHAVIOUR_TAGS,
            nullable=True),
        "box": _check_box(obj.get("box")),
        "camera_id": _require_str(obj, "camera_id"),
        "model_name": _optional_str(obj, "model_name"),
        "model_version": _optional_str(obj, "model_version"),
        "ai_prediction": _check_enum(
            obj.get("ai_prediction"), "ai_prediction", CONFIRMED_LABELS,
            nullable=True),
        "ai_confidence": _check_confidence(obj.get("ai_confidence")),
        "verification": _check_enum(
            _require(obj, "verification"), "verification",
            VERIFICATION_STATES),
        "notes": notes,
        "image_included": image_included,
    }


def parse_status(payload) -> dict:
    """Validate one learning_status message. Returns a normalised dict
    or raises ValueError."""
    obj = _decode(payload)
    _check_type_and_version(obj, "learning_status")

    status = {
        "type": "learning_status",
        "version": CONTRACT_VERSION,
        "app_device": _require_str(obj, "app_device"),
        "app_version": _require_str(obj, "app_version"),
    }
    for field in ("total_examples", "pending_uploads"):
        value = _require(obj, field)
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{field} must be an integer >= 0, got {value!r}")
        status[field] = value
    last_sync_at = obj.get("last_sync_at")
    if last_sync_at is not None:
        last_sync_at = _check_iso8601(last_sync_at, "last_sync_at")
    status["last_sync_at"] = last_sync_at
    return status


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


# -- storage ---------------------------------------------------------------

class LearningStore:
    """SQLite store for received learning examples.

    Thread-safe (the MQTT network thread inserts while the worker
    thread reads stats): one connection guarded by a lock, following
    the same beside-the-activity-DB pattern as app/activity.py.
    """

    def __init__(self, db_path: str | None = None):
        self.db_path = db_path or DEFAULT_LEARNING_DB_PATH
        directory = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(directory, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        with self._lock:
            self._db.execute(
                """
                CREATE TABLE IF NOT EXISTS learning_examples (
                    event_id TEXT PRIMARY KEY,
                    captured_at TEXT,
                    confirmed_label TEXT,
                    behaviour_tag TEXT,
                    box_json TEXT,
                    camera_id TEXT,
                    model_name TEXT,
                    model_version TEXT,
                    ai_prediction TEXT,
                    ai_confidence REAL,
                    verification TEXT,
                    notes TEXT,
                    received_at TEXT
                )
                """
            )
            self._db.commit()

    def insert_event(self, event: dict, received_at: str | None = None) -> str:
        """Insert one validated event (from parse_event).

        Returns "inserted", or "duplicate" if the event_id is already
        stored (MQTT re-delivery is a no-op, not an error).
        """
        received = received_at or _now_iso()
        box = event.get("box")
        with self._lock:
            try:
                self._db.execute(
                    """
                    INSERT INTO learning_examples (
                        event_id, captured_at, confirmed_label,
                        behaviour_tag, box_json, camera_id, model_name,
                        model_version, ai_prediction, ai_confidence,
                        verification, notes, received_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        event["event_id"],
                        event.get("captured_at"),
                        event.get("confirmed_label"),
                        event.get("behaviour_tag"),
                        json.dumps(box) if box is not None else None,
                        event.get("camera_id"),
                        event.get("model_name"),
                        event.get("model_version"),
                        event.get("ai_prediction"),
                        event.get("ai_confidence"),
                        event.get("verification"),
                        event.get("notes", ""),
                        received,
                    ),
                )
                self._db.commit()
            except sqlite3.IntegrityError:
                self._db.rollback()
                return "duplicate"
        return "inserted"

    def stats(self) -> dict:
        """Current totals for the learning sensors.

        last_confirmed_activity skips verification == "unconfirmed"
        rows (contract: unconfirmed records are excluded from the
        activity stat) and rows with no behaviour_tag.
        """
        with self._lock:
            total = self._db.execute(
                "SELECT COUNT(*) FROM learning_examples").fetchone()[0]
            last_sync = self._db.execute(
                "SELECT MAX(received_at) FROM learning_examples"
            ).fetchone()[0]
            by_label = {
                label: count
                for label, count in self._db.execute(
                    "SELECT confirmed_label, COUNT(*) FROM learning_examples "
                    "GROUP BY confirmed_label")
            }
            row = self._db.execute(
                "SELECT behaviour_tag FROM learning_examples "
                "WHERE verification != 'unconfirmed' "
                "AND behaviour_tag IS NOT NULL "
                "ORDER BY received_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
        return {
            "total": int(total),
            "last_sync": last_sync,
            "last_confirmed_activity": row[0] if row else None,
            "by_label": by_label,
        }

    def close(self) -> None:
        with self._lock:
            self._db.close()
