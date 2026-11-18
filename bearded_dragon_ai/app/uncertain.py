"""Uncertain-frame collection — the relabel/retrain loop hook.

The PurrView lesson: a custom detector stays honest only if fixing it is
easy. So whenever the model produces a *near-miss* (a candidate above the
uncertainty floor but below the presence threshold), the worker saves
that frame here. The owner later labels the saved frames with the label
tool, adds them to the dataset, and retrains — the loop that keeps the
detector accurate as the enclosure, lighting, and animal change.

Deliberately simple: JPEG files in one directory, named by timestamp,
pending reviews are never pruned to a count cap. When the caller hands over the candidate's
box, it is kept in a ``.json`` sidecar beside the frame — never drawn
into the frame itself, because the frame is training data. The sidecar
is what lets the phone's Teach picture show the box the model was
unsure about (see app/teach_phone.py).
"""
from __future__ import annotations

import glob
import json
import logging
import math
import os
import time

log = logging.getLogger(__name__)


def normalise_box(box):
    """A detection box as {"x", "y", "w", "h"} frame fractions, or
    None when the value is not a usable box.

    Shared by the collector (which saves boxes) and teach_phone
    (which reads them back), so both sides accept exactly the same
    boxes: all four values finite numbers, origin inside the frame,
    positive size, and the far corner inside the frame (a hair of
    overshoot is clamped, not rejected — detector boxes can land a
    fraction past the edge)."""
    if not isinstance(box, dict):
        return None
    try:
        vals = {k: float(box[k]) for k in ("x", "y", "w", "h")}
    except (KeyError, TypeError, ValueError):
        return None
    if not all(math.isfinite(v) for v in vals.values()):
        return None
    x, y, w, h = vals["x"], vals["y"], vals["w"], vals["h"]
    if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
        return None
    if w <= 0.0 or h <= 0.0:
        return None
    if x + w > 1.001 or y + h > 1.001:
        return None
    w = min(w, 1.0 - x)
    h = min(h, 1.0 - y)
    if w <= 0.0 or h <= 0.0:
        return None
    return {"x": x, "y": y, "w": w, "h": h}


def _sidecar_path(frame_path: str) -> str:
    if frame_path.endswith(".jpg"):
        return frame_path[:-len(".jpg")] + ".json"
    return frame_path + ".json"


def _remove_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


class UncertainFrameCollector:
    def __init__(self, directory: str, max_frames: int = 200):
        self.admission = None
        self.directory = directory
        self.max_frames = max(1, int(max_frames))
        os.makedirs(directory, exist_ok=True)

    def consider(
        self,
        jpeg_bytes: bytes,
        best_confidence: float,
        *,
        low: float,
        high: float,
        now: float | None = None,
        box: dict | None = None,
        source: str = "primary",
        _admission_checked: bool = False,
    ) -> str | None:
        """Save the frame if its best candidate confidence is in the
        uncertain band [low, high). Returns the saved path, else None.

        ``box`` is the candidate's box ({"x", "y", "w", "h"} frame
        fractions) when the caller has one: it is written to a .json
        sidecar beside the frame. A missing or unusable box never
        blocks the frame save — the frame is the lesson; the box is
        only an aid to answering it."""
        if not (low <= best_confidence < high):
            return None
        if self.admission is not None and not _admission_checked:
            return self.admission.collect(jpeg_bytes, source, lambda: self.consider(
                jpeg_bytes, best_confidence, low=low, high=high, now=now,
                box=box, source=source, _admission_checked=True), now=now)
        ts = time.strftime("%Y%m%d-%H%M%S", time.localtime(now or time.time()))
        path = os.path.join(
            self.directory, f"uncertain_{ts}_{best_confidence:.2f}.jpg"
        )
        # Same-second collisions get a suffix rather than an overwrite.
        n = 1
        base = path
        while os.path.exists(path):
            path = base[:-4] + f"_{n}.jpg"
            n += 1
        with open(path, "wb") as fh:
            fh.write(jpeg_bytes)
        clean_box = normalise_box(box)
        metadata = {"review_source": source}
        if clean_box is not None: metadata["box"] = clean_box
        try:
            with open(_sidecar_path(path), "w", encoding="utf-8") as fh:
                json.dump(metadata, fh)
        except OSError:
            log.warning("could not save sidecar for %s", path)
        log.debug("saved uncertain frame %s (conf %.2f)", path, best_confidence)
        self._prune()
        return path

    def _prune(self) -> None:
        files = sorted(glob.glob(os.path.join(self.directory, "uncertain_*.jpg")))
        # Pending questions belong to the owner; a count limit never deletes them.
        # Orphan sweep: filing an answer removes its frame (feedback
        # removes the source), which can leave a sidecar behind. A
        # sidecar whose frame is gone is dead weight — remove it.
        live = {os.path.splitext(os.path.basename(p))[0] for p in files}
        for sidecar in glob.glob(
                os.path.join(self.directory, "uncertain_*.json")):
            if os.path.splitext(os.path.basename(sidecar))[0] not in live:
                _remove_quietly(sidecar)
