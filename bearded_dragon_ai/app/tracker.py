"""Lightweight cross-frame tracker for the pet (v1.10.0).

The detector (app/detector.py) is per-frame: every scan it reports
boxes for the whole picture, with no memory of the previous scan.
That is fine for presence, but it cannot tell "the same animal
moved" from "a new event" — the same basking dragon counted again
every 10 seconds looks like endless activity.

This module adds the memory, on top of the detector, without
replacing it:

- One track only. There is one animal in the enclosure (the pet),
  so there is one track, id 1. A second box in a frame is never a
  second animal here — the best (highest-confidence) bearded
  dragon box is the track's observation.
- Association by centroid distance + box IoU: a new box joins the
  existing track when it is close to where the pet was (centroid
  shift under ``associate_distance``) or overlaps the last box
  (IoU over ``associate_iou``). A bearded dragon moves slowly,
  so both bars are generous; a box far away with no overlap
  starts a new track only after the old one has been lost for
  longer than the grace period.
- Grace period: a missed detection (obstruction, a lighting
  change, one bad frame) does NOT drop the track immediately.
  The track stays "coasting" for ``grace_seconds`` (default 30s,
  option ``track_grace_seconds``); if the pet reappears in that
  window the track continues and the gap is not a new event.
  Only after the grace expires is the track lost.
- Deduplication: ``update()`` reports ``moved`` only when the
  centroid actually shifted by more than the movement threshold
  since the last detection, and ``is_new_event`` only when a
  track starts (or restarts after being lost). A still animal
  is one continuing track, never a stream of new events.

Pure data, no I/O, no camera, no network — fully unit-testable.
Times are datetimes (the caller's clock); the grace math uses
wall time between observations, exactly like ActivityTracker.
"""
from __future__ import annotations

import math
from datetime import datetime

DEFAULT_GRACE_SECONDS = 30.0
DEFAULT_ASSOCIATE_DISTANCE = 0.25
DEFAULT_ASSOCIATE_IOU = 0.05
DEFAULT_MOVE_THRESHOLD = 0.02


def box_iou(a, b) -> float:
    """Intersection-over-union of two [x1, y1, x2, y2] boxes (0..1)."""
    ax1, ay1, ax2, ay2 = (float(v) for v in a)
    bx1, by1, bx2, by2 = (float(v) for v in b)
    ix1, iy1 = max(ax1, bx1), max(ay1, by1)
    ix2, iy2 = min(ax2, bx2), min(ay2, by2)
    iw, ih = ix2 - ix1, iy2 - iy1
    if iw <= 0 or ih <= 0:
        return 0.0
    inter = iw * ih
    area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
    area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def box_center(box) -> tuple[float, float]:
    x1, y1, x2, y2 = (float(v) for v in box)
    return ((x1 + x2) / 2.0, (y1 + y2) / 2.0)


class PetTracker:
    """One-track centroid + IoU tracker for a single animal."""

    def __init__(self, config: dict | None = None):
        cfg = dict(config or {})
        self.grace_s = float(cfg.get("track_grace_seconds", DEFAULT_GRACE_SECONDS))
        self.associate_distance = float(
            cfg.get("track_associate_distance", DEFAULT_ASSOCIATE_DISTANCE))
        self.associate_iou = float(
            cfg.get("track_associate_iou", DEFAULT_ASSOCIATE_IOU))
        self.move_threshold = float(
            cfg.get("moving_motion_threshold", DEFAULT_MOVE_THRESHOLD))
        self.track_id: int | None = None
        self.last_box: list[float] | None = None
        self.last_center: tuple[float, float] | None = None
        self.last_seen: datetime | None = None
        self.last_confidence: float | None = None
        self.missed_s: float = 0.0
        self._next_id = 1

    @property
    def active(self) -> bool:
        return self.track_id is not None

    def update(self, now: datetime, detections: list) -> dict:
        """Feed one scan's detections. Returns a track report dict.

        ``detections`` are detector Detection objects (or dicts with
        ``box``/``confidence``/``label``) for this scan, already
        filtered to threshold-passing bearded-dragon boxes by the
        caller — or an empty list when nothing passed. The report:
        ``track_id`` (None when no track), ``matched`` (this scan
        joined the track), ``is_new`` (a track just started),
        ``is_new_event`` (a track started, i.e. a dedup boundary),
        ``lost`` (the track expired this scan), ``moved`` (the
        centroid shifted past the movement threshold),
        ``missed_s``, ``center``, ``box``, ``confidence``.
        """
        best = None
        best_conf = -1.0
        for det in detections or []:
            box = getattr(det, "box", None)
            if box is None and isinstance(det, dict):
                box = det.get("box")
            if box is None:
                continue
            conf = getattr(det, "confidence", None)
            if conf is None and isinstance(det, dict):
                conf = det.get("confidence", 0.0)
            conf = float(conf or 0.0)
            if conf > best_conf:
                best_conf = conf
                best = det
        if best is None:
            return self._missed(now)
        box = getattr(best, "box", None)
        if box is None and isinstance(best, dict):
            box = best.get("box")
        box = [float(v) for v in box]
        center = box_center(box)
        if self.track_id is None:
            return self._start(now, box, center, best_conf)
        # Association: close centroid OR overlapping box.
        dist = math.hypot(center[0] - self.last_center[0],
                          center[1] - self.last_center[1])
        iou = box_iou(box, self.last_box)
        if dist <= self.associate_distance or iou >= self.associate_iou:
            moved = dist >= self.move_threshold
            self.last_box = box
            self.last_center = center
            self.last_seen = now
            self.last_confidence = best_conf
            self.missed_s = 0.0
            return {
                "track_id": self.track_id, "matched": True,
                "is_new": False, "is_new_event": False, "lost": False,
                "moved": moved, "missed_s": 0.0, "center": center,
                "box": box, "confidence": best_conf,
                "distance": dist, "iou": iou,
            }
        # Far away with no overlap: the old track is not this box.
        # If the old track is still inside its grace window, keep
        # coasting on it (the new box may be a false positive) and
        # report the miss; otherwise drop it and start fresh.
        if self.last_seen is not None and \
                (now - self.last_seen).total_seconds() <= self.grace_s:
            return self._missed(now)
        self._drop()
        return self._start(now, box, center, best_conf)

    def _start(self, now, box, center, conf) -> dict:
        self.track_id = self._next_id
        self._next_id += 1
        self.last_box = box
        self.last_center = center
        self.last_seen = now
        self.last_confidence = conf
        self.missed_s = 0.0
        return {
            "track_id": self.track_id, "matched": True,
            "is_new": True, "is_new_event": True, "lost": False,
            "moved": False, "missed_s": 0.0, "center": center,
            "box": box, "confidence": conf, "distance": 0.0, "iou": 0.0,
        }

    def _missed(self, now: datetime) -> dict:
        if self.track_id is None:
            return {
                "track_id": None, "matched": False, "is_new": False,
                "is_new_event": False, "lost": False, "moved": False,
                "missed_s": 0.0, "center": None, "box": None,
                "confidence": None, "distance": 0.0, "iou": 0.0,
            }
        missed = (now - self.last_seen).total_seconds() if self.last_seen else 0.0
        self.missed_s = max(0.0, missed)
        if self.missed_s > self.grace_s:
            lost_id = self.track_id
            self._drop()
            return {
                "track_id": None, "matched": False, "is_new": False,
                "is_new_event": False, "lost": True, "lost_id": lost_id,
                "moved": False, "missed_s": self.missed_s,
                "center": None, "box": None, "confidence": None,
                "distance": 0.0, "iou": 0.0,
            }
        return {
            "track_id": self.track_id, "matched": False,
            "is_new": False, "is_new_event": False, "lost": False,
            "moved": False, "missed_s": self.missed_s,
            "center": self.last_center, "box": self.last_box,
            "confidence": self.last_confidence,
            "distance": 0.0, "iou": 0.0,
        }

    def _drop(self) -> None:
        self.track_id = None
        self.last_box = None
        self.last_center = None
        self.last_seen = None
        self.last_confidence = None
        self.missed_s = 0.0
