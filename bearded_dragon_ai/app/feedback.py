"""Owner verdicts on uncertain frames — the "ask spot" lessons.

When the detector is not sure it saw the animal, the worker saves the
near-miss frame via app/uncertain.py (band [uncertainty_low,
confidence_threshold), default dir /data/uncertain). This module is
the other half of that loop: it lists those unanswered frames for the
sidebar panel, and files the owner's Yes/No answer — "Is this
Spike?" — together with its picture as a LESSON for the next
training run, under /share/animal_detector/feedback/ by default:

    feedback/
        yes/            frames the owner confirmed ARE the animal
        no/             frames the owner confirmed are NOT
        verdicts.jsonl  one JSON line per answer:
                        {ts, source_frame, verdict, stored_as}

HARD BOUNDARY: verdicts are TRAINING DATA ONLY. Nothing in this
module touches detection, presence, or the running model, and it
never will. An answer filed here changes no live behaviour at all;
it only becomes useful when a future model is trained on the
collected lessons. This module imports nothing from the detector,
the worker, MQTT, or Home Assistant, and it never will.

Standard library only.

What the collector actually stores (read from app/uncertain.py, not
assumed): plain JPEG files in one directory, named

    uncertain_<YYYYMMDD>-<HHMMSS>_<confidence>.jpg

with a "_<n>" collision suffix before ".jpg" when two frames land in
the same second (e.g. uncertain_20261024-113000_0.30_1.jpg). There
are no sidecar/metadata files. So the only metadata a frame carries
is what its filename encodes — the capture timestamp and the
confidence that put it in the uncertain band — plus the file's own
mtime. list_unanswered() surfaces exactly that, parsing the filename
where it matches and reporting None where it does not; it never
invents a field.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import shutil
from datetime import datetime

log = logging.getLogger("animal_detector.feedback")

DEFAULT_FEEDBACK_ROOT = "/share/animal_detector/feedback"
DEFAULT_UNCERTAIN_DIR = "/data/uncertain"

VERDICTS = ("yes", "no")
_INDEX_NAME = "verdicts.jsonl"

# uncertain_20261024-113000_0.30.jpg / uncertain_20261024-113000_0.30_1.jpg
_FRAME_RE = re.compile(
    r"^uncertain_(?P<date>\d{8})-(?P<time>\d{6})"
    r"_(?P<confidence>\d+(?:\.\d+)?)(?:_\d+)?\.jpg$"
)


def _parse_filename(filename: str) -> tuple[str | None, float | None]:
    """(timestamp_iso, confidence) encoded in a collector filename.

    The collector writes local time as YYYYMMDD-HHMMSS; that is
    surfaced as an ISO-style "YYYY-MM-DDTHH:MM:SS" string (no
    timezone is claimed — the filename carries none). Anything that
    does not match the collector's naming yields (None, None).
    """
    match = _FRAME_RE.match(filename)
    if not match:
        return None, None
    date, time_ = match.group("date"), match.group("time")
    timestamp = (
        f"{date[0:4]}-{date[4:6]}-{date[6:8]}"
        f"T{time_[0:2]}:{time_[2:4]}:{time_[4:6]}"
    )
    try:
        confidence = float(match.group("confidence"))
    except ValueError:
        confidence = None
    return timestamp, confidence


def list_unanswered(uncertain_dir: str) -> list[dict]:
    """The saved uncertain frames, newest first.

    Each entry is a dict with exactly the metadata that exists:

        path        full path to the frame file
        filename    its basename
        timestamp   capture time parsed from the filename
                    ("YYYY-MM-DDTHH:MM:SS"), or None if the name
                    does not match the collector's pattern
        confidence  the near-miss confidence parsed from the
                    filename, or None if not present/parseable
        mtime       the file's modification time (epoch seconds)

    Only regular files matching the collector's uncertain_*.jpg
    pattern are listed — anything else in the directory (other
    files, subdirectories) is not an unanswered frame. A missing or
    unreadable directory yields an empty list, never an error:
    "nothing to ask about" is a normal state.
    """
    if not uncertain_dir:
        return []
    entries = []
    for path in glob.glob(os.path.join(str(uncertain_dir), "uncertain_*.jpg")):
        if not os.path.isfile(path):
            continue
        filename = os.path.basename(path)
        timestamp, confidence = _parse_filename(filename)
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            continue  # vanished between glob and stat — not askable
        entries.append({
            "path": path,
            "filename": filename,
            "timestamp": timestamp,
            "confidence": confidence,
            "mtime": mtime,
        })
    # Newest first: filename timestamps have only second resolution,
    # so mtime is the honest order, with the name as a stable
    # tie-break for frames written in the same instant.
    entries.sort(key=lambda e: (e["mtime"], e["filename"]), reverse=True)
    return entries


def _collision_safe_path(dest_dir: str, filename: str) -> str:
    """dest_dir/filename, suffixed _1, _2, ... if it already exists.

    Never overwrites a lesson that is already filed.
    """
    candidate = os.path.join(dest_dir, filename)
    if not os.path.exists(candidate):
        return candidate
    stem, ext = os.path.splitext(filename)
    n = 1
    while True:
        candidate = os.path.join(dest_dir, f"{stem}_{n}{ext}")
        if not os.path.exists(candidate):
            return candidate
        n += 1


def record_verdict(frame_path: str, verdict: str,
                   feedback_root: str = DEFAULT_FEEDBACK_ROOT) -> str:
    """File one owner answer and its picture as a training lesson.

    Copies frame_path into feedback_root/<verdict>/ (keeping the
    collector's timestamped filename, collision-suffixed so an
    earlier lesson is never overwritten), then appends one JSON
    line to feedback_root/verdicts.jsonl:

        {ts, source_frame, verdict, stored_as}

    ONLY after both the copy and the index line have succeeded is
    the original removed from the uncertain directory, so a frame
    is never asked about twice — and a failure never loses it:

    - an unknown verdict raises ValueError before anything moves;
    - a missing source frame raises FileNotFoundError;
    - a failed copy raises, leaves the original in place, writes
      no index line, and removes any partial copy;
    - a failed index append raises, leaves the original in place,
      and removes the just-copied file so no unindexed lesson
      lingers to be duplicated by a retry.

    If the final removal of the original itself fails, the lesson
    is already safely filed and indexed, so the stored path is
    still returned (the failure is logged, not hidden) rather than
    reporting a filed lesson as lost.

    Returns the path the frame was stored as.
    """
    verdict = str(verdict).strip().lower()
    if verdict not in VERDICTS:
        raise ValueError(
            f"verdict must be one of {VERDICTS}, got {verdict!r}")
    source = str(frame_path)
    if not os.path.isfile(source):
        raise FileNotFoundError(f"uncertain frame not found: {source}")

    feedback_root = str(feedback_root)
    dest_dir = os.path.join(feedback_root, verdict)
    os.makedirs(dest_dir, exist_ok=True)
    stored_as = _collision_safe_path(dest_dir, os.path.basename(source))

    # 1. Copy. A partial copy is not a lesson — clean it up and let
    #    the error surface with the original untouched.
    try:
        shutil.copyfile(source, stored_as)
    except OSError:
        try:
            if os.path.exists(stored_as):
                os.remove(stored_as)
        except OSError:
            pass
        raise

    # 2. Index. Same rule: on failure, roll the copy back so the
    #    feedback folder never holds a lesson the index disowns,
    #    and the original stays put for a retry.
    record = {
        "ts": datetime.now().astimezone().isoformat(),
        "source_frame": source,
        "verdict": verdict,
        "stored_as": stored_as,
    }
    try:
        index_path = os.path.join(feedback_root, _INDEX_NAME)
        with open(index_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record) + "\n")
    except OSError:
        try:
            os.remove(stored_as)
        except OSError:
            pass
        raise

    # 3. Only now — copy + index both safe — remove the original so
    #    it is never asked twice.
    try:
        os.remove(source)
    except OSError:
        log.warning(
            "verdict filed as %s but original %s could not be removed",
            stored_as, source)
    log.debug("verdict %s filed: %s -> %s", verdict, source, stored_as)
    return stored_as


def _count_jpgs(directory: str) -> int:
    if not directory:
        return 0
    return sum(
        1 for path in glob.glob(os.path.join(str(directory), "*.jpg"))
        if os.path.isfile(path)
    )


def summary(feedback_root: str = DEFAULT_FEEDBACK_ROOT,
            uncertain_dir: str = DEFAULT_UNCERTAIN_DIR) -> dict:
    """Counts for the panel: {awaiting, yes, no}.

    awaiting is the number of unanswered frames still sitting in
    uncertain_dir (the collector's pattern, counted exactly as
    list_unanswered() sees them); yes/no are the numbers of lessons
    already filed under feedback_root. Missing directories count
    as zero — an app that has never been asked anything reports
    all zeros, never an error.
    """
    feedback_root = str(feedback_root)
    return {
        "awaiting": len(list_unanswered(uncertain_dir)),
        "yes": _count_jpgs(os.path.join(feedback_root, "yes")),
        "no": _count_jpgs(os.path.join(feedback_root, "no")),
    }
