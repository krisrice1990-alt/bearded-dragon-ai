"""Uncertain-frame collection — the relabel/retrain loop hook.

The PurrView lesson: a custom detector stays honest only if fixing it is
easy. So whenever the model produces a *near-miss* (a candidate above the
uncertainty floor but below the presence threshold), the worker saves
that frame here. The owner later labels the saved frames with the label
tool, adds them to the dataset, and retrains — the loop that keeps the
detector accurate as the enclosure, lighting, and animal change.

Deliberately simple: JPEG files in one directory, named by timestamp,
oldest pruned beyond a cap.
"""
from __future__ import annotations

import glob
import logging
import os
import time

log = logging.getLogger(__name__)


class UncertainFrameCollector:
    def __init__(self, directory: str, max_frames: int = 200):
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
    ) -> str | None:
        """Save the frame if its best candidate confidence is in the
        uncertain band [low, high). Returns the saved path, else None."""
        if not (low <= best_confidence < high):
            return None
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
        log.debug("saved uncertain frame %s (conf %.2f)", path, best_confidence)
        self._prune()
        return path

    def _prune(self) -> None:
        files = sorted(glob.glob(os.path.join(self.directory, "uncertain_*.jpg")))
        while len(files) > self.max_frames:
            victim = files.pop(0)
            try:
                os.remove(victim)
            except OSError:
                pass
