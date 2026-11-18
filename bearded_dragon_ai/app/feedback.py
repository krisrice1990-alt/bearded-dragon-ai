"""Owner verdicts on uncertain frames — the "ask spot" lessons.

When the detector is not sure it saw the animal, the worker saves the
near-miss frame via app/uncertain.py (band [uncertainty_low,
confidence_threshold), default dir /data/uncertain). This module is
the other half of that loop: it lists those unanswered frames for the
sidebar panel, and files the owner's Yes/No answer — "Is this
the pet?" — together with its picture as a LESSON for the next
training run, under /share/animal_detector/feedback/ by default:

    feedback/
        yes/            frames the owner confirmed ARE the animal
        no/             frames the owner confirmed are NOT — each
                        with an EMPTY .txt label file beside it, so
                        the pair is a training-ready negative
                        example (image + empty label)
        boxed/          frames the owner marked with a drawn box
                        (v1.6.0), each with a YOLO .txt label file
                        beside it holding the box (see
                        record_boxed: one line, class 0, centre +
                        size as frame fractions)
        verdicts.jsonl  one JSON line per answer:
                        {ts, source_frame, verdict, stored_as};
                        boxed lines gain "box": [x1, y1, x2, y2]
                        (normalised frame fractions) and
                        "label_file"

HARD BOUNDARY: verdicts are TRAINING DATA ONLY. Nothing in this
module touches detection, presence, or the running model, and it
never will. An answer filed here changes no live behaviour at all;
it only becomes useful when a future model is trained on the
collected lessons. This module imports nothing from the detector,
the worker, MQTT, or Home Assistant, and it never will.

list_lessons() (v1.9.0) is the read-only other side: it lists the
lessons already filed (verdicts.jsonl + the filed pictures) for
the panel's "Lessons you've given" list. It writes nothing and
there is no undo — removing a lesson is not a thing this module
does.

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
from feedback_cache import cached_feedback_view
import json
import logging
import os
import re
import shutil
from datetime import datetime

from training_export import create_training_export

log = logging.getLogger("animal_detector.feedback")

DEFAULT_FEEDBACK_ROOT = "/share/animal_detector/feedback"
DEFAULT_UNCERTAIN_DIR = "/data/uncertain"
DEFAULT_LOCAL_TRAINING_RECEIPT_PATH = (
    "/share/animal_detector/learn/kris_local_training.json")
DEFAULT_LOCAL_TRAINING_ACTIVE_RECEIPT_PATH = (
    "/share/animal_detector/learn/kris_local_training_active.json")

VERDICTS = ("yes", "no")
#: The third answer (v1.6.0): "he's there — draw the box". Filed
#: by record_boxed / record_boxed_bytes into boxed/, not yes/.
BOXED_VERDICT = "boxed"
#: A drawn box smaller than this (in either dimension, as a frame
#: fraction) is not a usable training example and is refused.
MIN_BOX_FRACTION = 0.01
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
        # The collector saves the model's candidate rectangle alongside the
        # JPEG.  Carry it into the Ask payload so an existing automatic box
        # is shown and can be accepted as-is instead of being discarded.
        box = None
        try:
            with open(os.path.splitext(path)[0] + ".json",
                      encoding="utf-8") as fh:
                sidecar = json.load(fh)
            clean = sidecar.get("box") if isinstance(sidecar, dict) else None
            if isinstance(clean, dict):
                x, y, w, h = (float(clean[k]) for k in ("x", "y", "w", "h"))
                if w > 0 and h > 0:
                    box = [max(0.0, min(1.0, x)), max(0.0, min(1.0, y)),
                           max(0.0, min(1.0, x + w)), max(0.0, min(1.0, y + h))]
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            pass
        entries.append({
            "path": path,
            "filename": filename,
            "timestamp": timestamp,
            "confidence": confidence,
            "box": box,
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


def _collision_safe_lesson_path(dest_dir: str, filename: str) -> str:
    """Like _collision_safe_path, but the label file beside the
    image (same stem, .txt) must be free too — a lesson pair is
    never split across two different suffixes."""
    candidate = _collision_safe_path(dest_dir, filename)
    if not os.path.exists(_label_path_for(candidate)):
        return candidate
    stem, ext = os.path.splitext(filename)
    n = 1
    while True:
        candidate = os.path.join(dest_dir, f"{stem}_{n}{ext}")
        if not os.path.exists(candidate) \
                and not os.path.exists(_label_path_for(candidate)):
            return candidate
        n += 1


def _label_path_for(image_path: str) -> str:
    """The YOLO label file that belongs beside a lesson image."""
    return os.path.splitext(image_path)[0] + ".txt"


def _normalize_box(box) -> list:
    """A drawn rectangle as [x1, y1, x2, y2] frame fractions,
    normalised: every value clamped to 0..1 and the corners
    ordered (x1 < x2, y1 < y2), so a drag in any direction files
    the same box. Raises ValueError for anything that is not
    four numbers, and for a box smaller than MIN_BOX_FRACTION in
    either dimension — a speck is not a training example."""
    try:
        values = [float(v) for v in box]
    except (TypeError, ValueError):
        raise ValueError(f"box must be 4 numbers, got {box!r}")
    if len(values) != 4:
        raise ValueError(f"box must be 4 numbers, got {box!r}")
    x1, y1, x2, y2 = (min(1.0, max(0.0, v)) for v in values)
    x1, x2 = min(x1, x2), max(x1, x2)
    y1, y2 = min(y1, y2), max(y1, y2)
    if x2 - x1 < MIN_BOX_FRACTION or y2 - y1 < MIN_BOX_FRACTION:
        raise ValueError(
            "box is too small to be a training example "
            f"(min {MIN_BOX_FRACTION} of the frame per side)")
    return [x1, y1, x2, y2]


#: Frozen Teach class registry (v1.12.34, merged model). Order is
#: the contract: reordering after any label exists silently
#: re-labels every old box. 0 stays bearded_dragon so old
#: dragon-only labels (one line, class 0) still merge unchanged.
#: heating_lamp is DROPPED from this registry (owner: lamp stuff
#: out, this is the bearded dragon's app); the running v1/v3
#: models still output lamp and are still filtered at detection
#: time, but no new lesson is ever filed or trained as lamp.
TEACH_CLASSES = ["bearded_dragon", "rock", "stick", "basket",
                 "cinder_block", "dish"]
TEACH_OBJECT_CLASSES = TEACH_CLASSES[1:]
TEACH_CLASS_INDEX = {name: i for i, name in enumerate(TEACH_CLASSES)}


def yolo_label_line(box, class_index: int = 0) -> str:
    """One YOLO label line for a drawn box: class index, then
    x_center y_center width height as frame fractions, computed
    from the normalised box. Class 0 is the labelmap's primary
    class (the animal)."""
    x1, y1, x2, y2 = _normalize_box(box)
    return (
        f"{int(class_index)} {(x1 + x2) / 2.0:.6f} {(y1 + y2) / 2.0:.6f} "
        f"{x2 - x1:.6f} {y2 - y1:.6f}")


def _append_index(feedback_root: str, record: dict) -> None:
    index_path = os.path.join(feedback_root, _INDEX_NAME)
    with open(index_path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


def undo_last_lesson(feedback_root: str = DEFAULT_FEEDBACK_ROOT,
                     uncertain_dir: str = DEFAULT_UNCERTAIN_DIR) -> dict:
    """Undo exactly the newest indexed owner lesson.

    A queued uncertain-frame answer is restored to the front of Teach. A
    snapshot lesson keeps its source snapshot, while a live-frame lesson has
    no queued source to restore. This removes data from future training only;
    it never alters a model that is already installed.
    """
    feedback_root = os.path.abspath(str(feedback_root))
    uncertain_dir = os.path.abspath(str(uncertain_dir))
    index_path = os.path.join(feedback_root, _INDEX_NAME)
    try:
        with open(index_path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return {"ok": False, "message": "There is no submitted lesson to undo."}

    record_index = None
    record = None
    for i in range(len(lines) - 1, -1, -1):
        try:
            candidate = json.loads(lines[i])
        except ValueError:
            continue
        if (isinstance(candidate, dict)
                and candidate.get("verdict") in (*VERDICTS, BOXED_VERDICT)
                and isinstance(candidate.get("stored_as"), str)):
            record_index, record = i, candidate
            break
    if record is None:
        return {"ok": False, "message": "There is no submitted lesson to undo."}

    def within(path: str, root: str) -> bool:
        try:
            return os.path.commonpath([os.path.abspath(path), root]) == root
        except ValueError:
            return False

    stored_as = os.path.abspath(str(record["stored_as"]))
    if not within(stored_as, feedback_root) or not os.path.isfile(stored_as):
        return {"ok": False, "message": "The newest lesson file is unavailable; it was not changed."}

    source = str(record.get("source_frame") or "")
    source_path = os.path.abspath(source) if source.startswith("/") else ""
    restores_queue = bool(source_path and within(source_path, uncertain_dir))
    if restores_queue and os.path.exists(source_path):
        return {"ok": False, "message": "That review image is already back in the queue; it was not changed."}

    if restores_queue:
        os.makedirs(uncertain_dir, exist_ok=True)
        temporary = source_path + ".undo-tmp"
        try:
            shutil.copyfile(stored_as, temporary)
            os.replace(temporary, source_path)
            os.utime(source_path, None)
        except OSError:
            _remove_quietly(temporary)
            return {"ok": False, "message": "Could not restore that picture to Teach; it was not changed."}

    remaining = lines[:record_index] + lines[record_index + 1:]
    temporary_index = index_path + ".undo-tmp"
    try:
        with open(temporary_index, "w", encoding="utf-8") as fh:
            fh.write("\n".join(remaining) + ("\n" if remaining else ""))
        os.replace(temporary_index, index_path)
    except OSError:
        _remove_quietly(temporary_index)
        if restores_queue:
            _remove_quietly(source_path)
        return {"ok": False, "message": "Could not update the lesson index; it was not changed."}

    for field in ("stored_as", "label_file", "training_stored_as",
                  "training_label_file"):
        value = record.get(field)
        if isinstance(value, str) and within(value, feedback_root):
            _remove_quietly(value)
    detail = "The picture is back at the front of Teach." if restores_queue else (
        "The lesson was removed. A live frame cannot be put back in Teach."
        if not source_path else "The lesson was removed.")
    log.info("last lesson undone: verdict=%s source=%s", record.get("verdict"), source)
    return {"ok": True, "message": "Last submission undone. " + detail,
            "restored_to_queue": restores_queue}


def _remove_quietly(path: str) -> None:
    try:
        if os.path.exists(path):
            os.remove(path)
    except OSError:
        pass


def record_verdict(frame_path: str, verdict: str,
                   feedback_root: str = DEFAULT_FEEDBACK_ROOT,
                   *, remove_source: bool = True) -> str:
    """File one owner answer and its picture as a training lesson.

    Copies frame_path into feedback_root/<verdict>/ (keeping the
    collector's timestamped filename, collision-suffixed so an
    earlier lesson is never overwritten) — for a "no" verdict,
    an empty .txt label file lands beside the copy (v1.6.0), so
    the pair is a training-ready negative — then appends one
    JSON line to feedback_root/verdicts.jsonl:

        {ts, source_frame, verdict, stored_as}

    remove_source=False files the lesson as a copy and leaves
    the original where it is (the snapshot-ask path: the
    snapshot file stays on disk (the Teach gallery
    queue excludes it once taught, v1.12.19)).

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
    # A "no" lesson is an image + label pair (empty label), so its
    # stored name must leave the label name free too.
    if verdict == "no":
        stored_as = _collision_safe_lesson_path(
            dest_dir, os.path.basename(source))
    else:
        stored_as = _collision_safe_path(dest_dir, os.path.basename(source))
    written = [stored_as]

    # 1. Copy. A partial copy is not a lesson — clean it up and let
    #    the error surface with the original untouched.
    try:
        shutil.copyfile(source, stored_as)
    except OSError:
        _remove_quietly(stored_as)
        raise

    # 1b. Negative label (v1.6.0): beside a "no" copy, an EMPTY
    #     .txt — the YOLO convention for "no object in this
    #     image" — so the filed pair is a training-ready negative
    #     example with no further work. A failed label write
    #     rolls the copy back, exactly like a failed copy.
    if verdict == "no":
        label_path = _label_path_for(stored_as)
        written.append(label_path)
        try:
            with open(label_path, "wb"):
                pass
        except OSError:
            for path in written:
                _remove_quietly(path)
            raise

    # 1c. Keep the full-resolution lesson for Learn, but make the compact
    # training-only export on the detector before Kris ever stages this lesson.
    # Normalized YOLO labels are resolution-independent, so the copied label
    # remains exactly correct for the export.
    try:
        training_stored_as, training_label_file = create_training_export(
            lesson_image=stored_as,
            lesson_label=label_path if verdict == "no" else None,
            feedback_root=feedback_root,
            verdict=verdict)
        written.append(training_stored_as)
        if training_label_file:
            written.append(training_label_file)
    except Exception:
        for path in written:
            _remove_quietly(path)
        raise

    # 2. Index. Same rule: on failure, roll the copy back so the
    #    feedback folder never holds a lesson the index disowns,
    #    and the original stays put for a retry.
    record = {
        "ts": datetime.now().astimezone().isoformat(),
        "source_frame": source,
        "verdict": verdict,
        "stored_as": stored_as,
        "training_stored_as": training_stored_as,
    }
    try:
        _append_index(feedback_root, record)
    except OSError:
        for path in written:
            _remove_quietly(path)
        raise

    # 3. Only now — copy + index both safe — remove the original so
    #    it is never asked twice. Callers filing a picture that
    #    lives somewhere else (a snapshot the gallery still
    #    shows) pass remove_source=False: the lesson is a copy,
    #    and the original stays where it was.
    if remove_source:
        try:
            os.remove(source)
        except OSError:
            log.warning(
                "verdict filed as %s but original %s could not be removed",
                stored_as, source)
    log.debug("verdict %s filed: %s -> %s", verdict, source, stored_as)
    return stored_as


def record_boxed(frame_path: str, box,
                 feedback_root: str = DEFAULT_FEEDBACK_ROOT,
                 *, remove_source: bool = True,
                 class_index: int = 0) -> str:
    """File one "he's there — draw the box" lesson (v1.6.0).

    Copies frame_path into feedback_root/boxed/ and writes the
    YOLO label file beside it (same stem, .txt) holding one line
    from yolo_label_line(box) — class 0 (the labelmap's primary
    class) plus the box as centre/size frame fractions — then
    appends one verdicts.jsonl line that gains the box:

        {ts, source_frame, verdict: "boxed", stored_as,
         box: [x1, y1, x2, y2], label_file}

    The box is normalised first (clamped to the frame, corners
    ordered, minimum size enforced — see _normalize_box); an
    unusable box raises ValueError before anything moves. The
    copy/label/index failure rules are record_verdict's: a
    failure at any step files nothing and keeps the original;
    the original is removed only after everything is safe, and
    only when remove_source is true.

    Returns the path the frame was stored as.
    """
    normalized = _normalize_box(box)
    label_line = yolo_label_line(normalized, class_index)
    source = str(frame_path)
    if not os.path.isfile(source):
        raise FileNotFoundError(f"frame not found: {source}")

    feedback_root = str(feedback_root)
    dest_dir = os.path.join(feedback_root, BOXED_VERDICT)
    os.makedirs(dest_dir, exist_ok=True)
    stored_as = _collision_safe_lesson_path(
        dest_dir, os.path.basename(source))
    label_path = _label_path_for(stored_as)
    written = [stored_as, label_path]
    try:
        shutil.copyfile(source, stored_as)
        with open(label_path, "w", encoding="utf-8") as fh:
            fh.write(label_line + "\n")
    except OSError:
        for path in written:
            _remove_quietly(path)
        raise
    try:
        training_stored_as, training_label_file = create_training_export(
            lesson_image=stored_as,
            lesson_label=label_path,
            feedback_root=feedback_root,
            verdict=BOXED_VERDICT)
        written.append(training_stored_as)
        if training_label_file:
            written.append(training_label_file)
    except Exception:
        for path in written:
            _remove_quietly(path)
        raise
    record = {
        "ts": datetime.now().astimezone().isoformat(),
        "source_frame": source,
        "verdict": BOXED_VERDICT,
        "stored_as": stored_as,
        "training_stored_as": training_stored_as,
        "training_label_file": training_label_file,
        "box": normalized,
        "label_file": label_path,
    }
    try:
        _append_index(feedback_root, record)
    except OSError:
        for path in written:
            _remove_quietly(path)
        raise
    if remove_source:
        try:
            os.remove(source)
        except OSError:
            log.warning(
                "boxed lesson filed as %s but original %s could not "
                "be removed", stored_as, source)
    log.debug("boxed lesson filed: %s -> %s", source, stored_as)
    return stored_as


def _record_bytes(data, filename: str, subdir: str,
                    feedback_root: str, label_text,
                    box: list | None = None) -> str:
    """File a lesson whose picture arrives as bytes, not a file.

    This is the live-view path: the panel froze one live frame
    and the owner answered about that moment. There is no source
    file to remove — the bytes ARE the picture. ``label_text``
    is None for no label file, "" for an empty (negative) label,
    or the YOLO line for a boxed lesson; ``box`` is the already
    normalised box for the index line, or None. The filename
    must be a plain basename — it becomes the stored name.
    Failure rules match the file paths: a failed write or index
    append files nothing.
    """
    filename = str(filename)
    if not filename or filename != os.path.basename(filename) \
            or filename in (".", ".."):
        raise ValueError(f"bad lesson filename: {filename!r}")
    if not data:
        raise ValueError("no frame bytes to file")
    feedback_root = str(feedback_root)
    dest_dir = os.path.join(feedback_root, subdir)
    os.makedirs(dest_dir, exist_ok=True)
    if label_text is None:
        stored_as = _collision_safe_path(dest_dir, filename)
    else:
        stored_as = _collision_safe_lesson_path(dest_dir, filename)
    label_path = _label_path_for(stored_as)
    written = [stored_as]
    try:
        with open(stored_as, "wb") as fh:
            fh.write(bytes(data))
        if label_text is not None:
            written.append(label_path)
            with open(label_path, "w", encoding="utf-8") as fh:
                fh.write(label_text)
    except OSError:
        for path in written:
            _remove_quietly(path)
        raise
    try:
        training_stored_as, training_label_file = create_training_export(
            lesson_image=stored_as,
            lesson_label=label_path if label_text is not None else None,
            feedback_root=feedback_root,
            verdict=subdir)
        written.append(training_stored_as)
        if training_label_file:
            written.append(training_label_file)
    except Exception:
        for path in written:
            _remove_quietly(path)
        raise
    record = {
        "ts": datetime.now().astimezone().isoformat(),
        "source_frame": filename,
        "verdict": subdir,
        "stored_as": stored_as,
        "training_stored_as": training_stored_as,
    }
    if box is not None:
        record["box"] = box
        record["label_file"] = label_path
        record["training_label_file"] = training_label_file
    try:
        _append_index(feedback_root, record)
    except OSError:
        for path in written:
            _remove_quietly(path)
        raise
    log.debug("lesson filed from bytes: %s -> %s", filename, stored_as)
    return stored_as


def record_verdict_bytes(data, filename: str, verdict: str,
                         feedback_root: str = DEFAULT_FEEDBACK_ROOT) -> str:
    """record_verdict for a picture held as bytes (a frozen live
    frame): files it under yes/ or no/ — a "no" with its empty
    label file, exactly like a filed uncertain still."""
    verdict = str(verdict).strip().lower()
    if verdict not in VERDICTS:
        raise ValueError(
            f"verdict must be one of {VERDICTS}, got {verdict!r}")
    return _record_bytes(
        data, filename, verdict, feedback_root,
        label_text="" if verdict == "no" else None)


def record_boxed_bytes(data, filename: str, box,
                       feedback_root: str = DEFAULT_FEEDBACK_ROOT,
                       *, class_index: int = 0) -> str:
    """record_boxed for a picture held as bytes (a frozen live
    frame): files it under boxed/ with its YOLO label file."""
    normalized = _normalize_box(box)
    return _record_bytes(
        data, filename, BOXED_VERDICT, feedback_root,
        label_text=yolo_label_line(normalized, class_index) + "\n",
        box=normalized)


def _normalise_object_boxes(boxes):
    """Validate a multi-box lesson: a list of (class_id, box)
    tuples or {class_id|class, box} dicts. Returns a list of
    (class_id, normalised_box) in the order given. At least one
    box and at least one cage-object class (id > 0) are required;
    a dragon-only multi-box is just the old single-box path and
    must not be filed as an object lesson."""
    if not isinstance(boxes, (list, tuple)) or not boxes:
        raise ValueError("object lesson needs at least one box")
    out = []
    for item in boxes:
        if isinstance(item, dict):
            cid = item.get("class_id")
            if cid is None and item.get("class") is not None:
                name = str(item["class"]).strip()
                if name not in TEACH_CLASS_INDEX:
                    raise ValueError(f"unknown object class: {name!r}")
                cid = TEACH_CLASS_INDEX[name]
            box = item.get("box")
        else:
            cid, box = item
        try:
            cid = int(cid)
        except (TypeError, ValueError):
            raise ValueError("object box needs a class id")
        if not 0 <= cid < len(TEACH_CLASSES):
            raise ValueError(f"class id out of range: {cid}")
        out.append((cid, _normalize_box(box)))
    if not any(cid > 0 for cid, _b in out):
        raise ValueError(
            "object lesson must include at least one cage object")
    return out


def _multi_box_record_fields(boxes_norm):
    return {
        "boxes": [{"class_id": cid, "class": TEACH_CLASSES[cid],
                   "box": box} for cid, box in boxes_norm],
        "classes": [TEACH_CLASSES[cid] for cid, _b in boxes_norm],
        "object_lesson": True,
    }


def record_multi_boxed(frame_path: str, boxes,
                       feedback_root: str = DEFAULT_FEEDBACK_ROOT,
                       *, remove_source: bool = True) -> str:
    """File one multi-box lesson (v1.12.34, Teach objects).

    One frozen frame, N label lines, one verdict line. The
    label file holds one YOLO line per box, each with its own
    class id from TEACH_CLASSES; the verdict line records the
    same class ids, so per-class counts never need to re-open
    the label file. Copy/label/index failure rules are
    record_boxed's: a failure files nothing and keeps the
    original."""
    boxes_norm = _normalise_object_boxes(boxes)
    label_text = "".join(
        yolo_label_line(box, cid) + "\n" for cid, box in boxes_norm)
    source = str(frame_path)
    if not os.path.isfile(source):
        raise FileNotFoundError(f"frame not found: {source}")
    feedback_root = str(feedback_root)
    dest_dir = os.path.join(feedback_root, BOXED_VERDICT)
    os.makedirs(dest_dir, exist_ok=True)
    stored_as = _collision_safe_lesson_path(
        dest_dir, os.path.basename(source))
    label_path = _label_path_for(stored_as)
    written = [stored_as, label_path]
    try:
        shutil.copyfile(source, stored_as)
        with open(label_path, "w", encoding="utf-8") as fh:
            fh.write(label_text)
    except OSError:
        for path in written:
            _remove_quietly(path)
        raise
    try:
        training_stored_as, training_label_file = create_training_export(
            lesson_image=stored_as,
            lesson_label=label_path,
            feedback_root=feedback_root,
            verdict=BOXED_VERDICT)
        written.append(training_stored_as)
        if training_label_file:
            written.append(training_label_file)
    except Exception:
        for path in written:
            _remove_quietly(path)
        raise
    record = {
        "ts": datetime.now().astimezone().isoformat(),
        "source_frame": source,
        "verdict": BOXED_VERDICT,
        "stored_as": stored_as,
        "training_stored_as": training_stored_as,
        "training_label_file": training_label_file,
        "box": boxes_norm[0][1],
        "label_file": label_path,
    }
    record.update(_multi_box_record_fields(boxes_norm))
    try:
        _append_index(feedback_root, record)
    except OSError:
        for path in written:
            _remove_quietly(path)
        raise
    if remove_source:
        try:
            os.remove(source)
        except OSError:
            log.warning(
                "boxed lesson filed as %s but original %s could not "
                "be removed", stored_as, source)
    return stored_as


def record_multi_boxed_bytes(data, filename: str, boxes,
                             feedback_root: str = DEFAULT_FEEDBACK_ROOT) -> str:
    """record_multi_boxed for a picture held as bytes (a frozen
    live frame). The verdict line records the class ids, and the
    first box is kept as ``box`` for backward-compatible
    readers; the full list is in ``boxes``."""
    boxes_norm = _normalise_object_boxes(boxes)
    label_text = "".join(
        yolo_label_line(box, cid) + "\n" for cid, box in boxes_norm)
    stored_as = _record_bytes(
        data, filename, BOXED_VERDICT, feedback_root,
        label_text=label_text, box=boxes_norm[0][1])
    # _record_bytes wrote the index line without the class ids;
    # append the class fields by rewriting that line in place.
    # The index is append-only in normal use, so this rewrite is
    # confined to the line this call just wrote, identified by
    # its stored_as.
    index_path = os.path.join(str(feedback_root), _INDEX_NAME)
    try:
        with open(index_path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
        for i in range(len(lines) - 1, -1, -1):
            try:
                rec = json.loads(lines[i])
            except ValueError:
                continue
            if isinstance(rec, dict) and rec.get("stored_as") == stored_as:
                rec.update(_multi_box_record_fields(boxes_norm))
                lines[i] = json.dumps(rec)
                break
        with open(index_path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + ("\n" if lines else ""))
    except OSError:
        pass
    return stored_as


#: Lessons list cap (v1.9.0): the panel shows the newest this
#: many lessons and says how many there are in total.
LESSONS_CAP = 20


@cached_feedback_view
def list_lessons(feedback_root: str = DEFAULT_FEEDBACK_ROOT,
                 limit: int = LESSONS_CAP) -> tuple[list[dict], int]:
    """Lessons already given, newest first (v1.9.0).

    Sourced from the feedback store itself: verdicts.jsonl
    (one line per answer, in the order answers were filed) plus
    the filed pictures it points at. Returns (lessons, total)
    where lessons is capped at ``limit`` newest entries and
    total is the number of usable lessons in the store, so the
    panel can say "showing latest N of X" honestly.

    Each lesson is a dict with exactly what the index recorded:

        ts           when the answer was filed (ISO string)
        verdict      "yes" / "no" / "boxed"
        stored_name  basename of the filed picture
        stored_as    the stored path, as recorded
        box          the drawn box for a boxed lesson, else None
        source_frame the picture the lesson came from, as
                     recorded (an uncertain-frame path, a
                     snapshot path, or a live-frame name) — the
                     source is marked by that recorded value

    Display only: this function reads and never writes. A line
    that does not parse, a verdict that is not one of the
    three, or a lesson whose picture is no longer in its
    verdict folder is skipped — the list shows filed lessons
    that actually exist, never an invented one. A missing or
    unreadable index yields ([], 0), never an error.
    """
    feedback_root = str(feedback_root)
    index_path = os.path.join(feedback_root, _INDEX_NAME)
    try:
        with open(index_path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return [], 0
    lessons: list[dict] = []
    for line in reversed(lines):
        line = line.strip()
        if not line:
            continue
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if not isinstance(record, dict):
            continue
        verdict = record.get("verdict")
        if verdict not in VERDICTS and verdict != BOXED_VERDICT:
            continue
        stored_as = record.get("stored_as")
        if not isinstance(stored_as, str) or not stored_as:
            continue
        stored_name = os.path.basename(stored_as)
        if not stored_name:
            continue
        # The picture must actually be filed under its verdict
        # folder — the store, not the index line alone, decides.
        filed_path = os.path.join(feedback_root, verdict, stored_name)
        if not os.path.isfile(filed_path):
            continue
        box = record.get("box") if verdict == BOXED_VERDICT else None
        if verdict == BOXED_VERDICT:
            if isinstance(record.get("boxes"), list) and record["boxes"]:
                boxes_out = record["boxes"]
                classes_out = [str(b.get("class")) for b in boxes_out
                               if isinstance(b, dict) and b.get("class")]
            elif isinstance(record.get("classes"), list) and record["classes"]:
                classes_out = [str(c) for c in record["classes"]]
                boxes_out = ([{"class_id": 0, "class": "bearded_dragon",
                               "box": box}] if box else [])
            else:
                # Old dragon-only verdict line: no class field.
                # Migration, not re-labelling: class 0.
                classes_out = ["bearded_dragon"]
                boxes_out = ([{"class_id": 0, "class": "bearded_dragon",
                               "box": box}] if box else [])
        else:
            boxes_out = []
            classes_out = []
        lessons.append({
            "ts": record.get("ts"),
            "verdict": verdict,
            "stored_name": stored_name,
            "stored_as": stored_as,
            "box": box,
            "boxes": boxes_out,
            "classes": classes_out,
            "source_frame": record.get("source_frame"),
        })
    total = len(lessons)
    if limit is not None:
        lessons = lessons[:max(0, int(limit))]
    return lessons, total


def _count_jpgs(directory: str) -> int:
    if not directory:
        return 0
    return sum(
        1 for path in glob.glob(os.path.join(str(directory), "*.jpg"))
        if os.path.isfile(path)
    )


@cached_feedback_view
def summary(feedback_root: str = DEFAULT_FEEDBACK_ROOT,
            uncertain_dir: str = DEFAULT_UNCERTAIN_DIR) -> dict:
    """Counts for the panel: {awaiting, yes, no, boxed}.

    awaiting is the number of unanswered frames still sitting in
    uncertain_dir (the collector's pattern, counted exactly as
    list_unanswered() sees them); yes/no/boxed are the numbers of
    lessons already filed under feedback_root. Missing directories
    count as zero — an app that has never been asked anything
    reports all zeros, never an error.
    """
    feedback_root = str(feedback_root)
    boxed_per_class: dict[str, int] = {}
    object_lessons = 0
    boxed_dir = os.path.join(feedback_root, BOXED_VERDICT)
    try:
        label_files = glob.glob(os.path.join(boxed_dir, "*.txt"))
    except OSError:
        label_files = []
    for label_path in label_files:
        try:
            with open(label_path, encoding="utf-8") as fh:
                lines = [ln.strip() for ln in fh if ln.strip()]
        except OSError:
            continue
        has_object = False
        for line in lines:
            parts = line.split()
            try:
                cid = int(parts[0])
            except (ValueError, IndexError):
                continue
            if not 0 <= cid < len(TEACH_CLASSES):
                continue
            name = TEACH_CLASSES[cid]
            boxed_per_class[name] = boxed_per_class.get(name, 0) + 1
            if cid > 0:
                has_object = True
        if has_object:
            object_lessons += 1
    return {
        "awaiting": len(list_unanswered(uncertain_dir)),
        "yes": _count_jpgs(os.path.join(feedback_root, "yes")),
        "no": _count_jpgs(os.path.join(feedback_root, "no")),
        "boxed": _count_jpgs(os.path.join(feedback_root, BOXED_VERDICT)),
        "boxed_per_class": boxed_per_class,
        "object_lessons": object_lessons,
    }


@cached_feedback_view
def local_training_status(
        feedback_root: str = DEFAULT_FEEDBACK_ROOT,
        receipt_path: str = DEFAULT_LOCAL_TRAINING_RECEIPT_PATH,
        active_receipt_path: str = DEFAULT_LOCAL_TRAINING_ACTIVE_RECEIPT_PATH) -> dict:
    """Return the honest hand-off state for Kris's local trainer.

    Kris records only a small receipt after it has built or completed a
    candidate.  The photos and labels remain here, so this function can
    compare the exact lesson ids in that receipt with the current lesson
    store.  A lesson is never removed merely because a candidate used it:
    keeping the old examples prevents a later training run from forgetting
    them.

    Only boxed and negative lessons are trainable by the local one-class
    runner.  ``yes`` has no owner-drawn box and is deliberately excluded.
    A missing or malformed receipt is an honest "not recorded" state, not a
    claim that anything was trained.
    """
    current: set[str] = set()
    object_lessons = 0

    # The trainer selects the latest filed verdict for each source frame.
    # Redrawing a box deliberately leaves the former image/label on disk as
    # an audit record, but it must neither be trained again nor shown as a
    # new lesson after a successful run.  Progress must use that same index
    # selection, not a raw directory listing.
    latest: dict[str, dict] | None = {}
    index_path = os.path.join(str(feedback_root), _INDEX_NAME)
    try:
        with open(index_path, encoding="utf-8") as fh:
            for line in fh:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                source = record.get("source_frame") if isinstance(record, dict) else None
                if isinstance(source, str) and source:
                    latest[source] = record
    except OSError:
        # Keep the documented compatibility path for manually assembled
        # feedback folders that predate verdicts.jsonl.
        latest = None

    if latest is None:
        candidates = []
        for verdict in (BOXED_VERDICT, "no"):
            directory = os.path.join(str(feedback_root), verdict)
            try:
                names = os.listdir(directory)
            except OSError:
                continue
            candidates.extend((verdict, name) for name in names)
    else:
        candidates = []
        for record in latest.values():
            verdict = record.get("verdict")
            stored_as = record.get("training_stored_as")
            if verdict in (BOXED_VERDICT, "no") and isinstance(stored_as, str):
                candidates.append((verdict, os.path.basename(stored_as)))

    for verdict, name in candidates:
        stem, suffix = os.path.splitext(name)
        if suffix.lower() not in (".jpg", ".jpeg", ".png"):
            continue
        directory = os.path.join(str(feedback_root), verdict)
        image_path = os.path.join(directory, name)
        label_path = os.path.join(directory, stem + ".txt")
        if not (os.path.isfile(image_path) and os.path.isfile(label_path)):
            continue
        if verdict == BOXED_VERDICT:
            try:
                with open(label_path, encoding="utf-8") as fh:
                    class_ids = [int(line.split()[0]) for line in fh
                                 if line.split()]
            except (OSError, ValueError):
                # A malformed label is not a usable lesson. Do not call
                # it an object lesson or claim it is eligible.
                continue
            if any(class_id != 0 for class_id in class_ids):
                object_lessons += 1
        current.add(f"{verdict}/{name}")

    reserved = set()
    blocked = set()
    try:
        with open(os.path.join(feedback_root, "evaluation_reserved.json"), encoding="utf-8") as fh:
            reserved = set(json.load(fh).get("lesson_ids", []))
    except (OSError, ValueError, TypeError):
        pass
    try:
        with open(os.path.join(feedback_root, "evaluation_review_required.json"), encoding="utf-8") as fh:
            blocked = {item["key"] for item in json.load(fh).get("items", [])}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    reserved_count = len(current & reserved)
    current -= reserved | blocked

    # The durable receipt is the baseline for the model actually running on
    # the detector.  A second, transient receipt represents a training/install
    # attempt.  Never let that temporary attempt make its lessons look
    # installed when the deployment fails.
    receipt: dict = {}
    try:
        with open(receipt_path, encoding="utf-8") as fh:
            candidate = json.load(fh)
        if isinstance(candidate, dict) and candidate.get("schema") == 1:
            receipt = candidate
    except (OSError, ValueError):
        pass

    active: dict = {}
    try:
        with open(active_receipt_path, encoding="utf-8") as fh:
            candidate = json.load(fh)
        if isinstance(candidate, dict) and candidate.get("schema") == 1:
            active = candidate
    except (OSError, ValueError):
        pass

    installed_status = str(receipt.get("status") or "not_recorded")
    status = str(active.get("status") or installed_status)
    ids = receipt.get("lesson_ids")
    included = ({str(item) for item in ids if isinstance(item, str)}
                if isinstance(ids, list) else set())
    completed = installed_status == "installed"
    trained = current & included if completed else set()
    period = current - trained if completed else current
    period_boxed = sum(1 for lesson_id in period
                       if lesson_id.startswith(BOXED_VERDICT + "/"))
    period_negative = sum(1 for lesson_id in period
                          if lesson_id.startswith("no/"))
    return {
        "status": status,
        "eligible_count": len(current),
        "evaluation_reserved_count": reserved_count,
        "has_completed_run": completed,
        "included_count": len(trained),
        "new_count": len(current - trained) if completed else len(current),
        # The next local learning run consumes only these lessons.  Keep
        # the all-time store intact, but expose this period separately so
        # the panel does not confuse historical examples with new work.
        "period_total_count": len(period),
        "period_boxed_count": period_boxed,
        "period_negative_count": period_negative,
        "object_lesson_count": object_lessons,
        "started_at": active.get("started_at", receipt.get("started_at")),
        "finished_at": active.get("finished_at", receipt.get("finished_at")),
        "candidate_sha256": active.get("candidate_sha256", receipt.get("candidate_sha256")),
        "message": active.get("message", receipt.get("message")),
    }
