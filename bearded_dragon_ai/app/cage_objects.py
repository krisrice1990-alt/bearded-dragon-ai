"""Cage-object memory for the Bearded Dragon Detector add-on.

The Zones tab already draws basking / hide / feed rectangles and
tracks how long the animal spends in them (app/activity.py). This
module is the NEW thing on top of that, and it is deliberately
different from zones:

- A *cage object* is something the owner marks and names on a
  picture of the cage — e.g. "Water bowl", "Hide", "Branch",
  The name is the owner's, free text, not a model
  class. It cannot AI-identify a water bowl or a branch,
  and this module never claims it can.
- What the app remembers is the object's *box* (a rectangle on the
  picture) plus a small *baseline signature* of what that rectangle
  looked like when it was saved: the rectangle's mean colour,
  corrected for the whole frame's mean colour, so a uniform
  brightness change (light on/off, day/night) does not by itself
  read as "moved".
- On later scans the app compares the same rectangle with the new
  frame. Statuses, in plain words:
  - ``in_place`` — the rectangle still looks like its baseline.
  - ``moved`` — the rectangle no longer matches, AND a similar
    patch was found somewhere else in the frame (coarse grid
    search at the same box size). The new box is reported.
  - ``not_seen`` — the rectangle no longer matches, and no
    similar patch was found anywhere. Honest limit: this also
    happens when the animal is standing in front of the object,
    when it is covered, or when the light changed a lot — the
    panel hint says so, and the owner should check the picture.
  - ``no_baseline`` — saved with no picture available, or the
    baseline could not be computed; nothing is checked until it
    is re-baselined from a real frame.

  A status only flips after ``CONFIRM_SCANS`` consecutive scans
  agree on the new status, so one frame of the animal walking
  past does not cry "moved".

This module is pure logic + a small JSON file; it knows nothing
about the panel, MQTT, or Home Assistant. The panel (webui.py)
owns the file path, decodes JPEG frames, calls
:meth:`check_all` from its frame update, and renders the public
view. Nothing here touches zones_json, activity tracking, or
detection — those are untouched by design.

Storage: one JSON file, default
``/share/animal_detector/cage_objects.json`` (the panel passes
its own path in tests). The file holds boxes, baselines, and
statuses only — never a picture, never a credential.
"""

from __future__ import annotations

import json
import math
import os
import re

DEFAULT_PATH = "/share/animal_detector/cage_objects.json"

# Mean signature difference (0-255 scale) below this still counts
# as "the same patch". Above it, the patch has changed.
MOVED_THRESHOLD = 20.0
# A patch found elsewhere only counts as "the object moved there"
# if it matches the baseline at least this well.
FOUND_THRESHOLD = 16.0
# Consecutive scans that must agree before a status flips.
CONFIRM_SCANS = 2
# Coarse search grid for "moved to where": fraction of frame.
SEARCH_STEP = 0.05

_STATUSES = ("in_place", "moved", "not_seen", "no_baseline")


def slugify_name(name: str) -> str:
    """Owner name -> stable id slug (``Water bowl`` -> ``water_bowl``)."""
    slug = re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")
    return slug or "object"


def validate_box(box) -> list[float]:
    """A normalised [x1, y1, x2, y2] box, or raise ValueError."""
    if not isinstance(box, (list, tuple)) or len(box) != 4:
        raise ValueError("box must be [x1, y1, x2, y2]")
    vals = [float(v) for v in box]
    if any(math.isnan(v) or math.isinf(v) for v in vals):
        raise ValueError("box values must be finite numbers")
    x1, y1, x2, y2 = vals
    if not (0.0 <= x1 < x2 <= 1.0 and 0.0 <= y1 < y2 <= 1.0):
        raise ValueError("box must be inside the picture (0..1, x2>x1, y2>y1)")
    if (x2 - x1) < 0.01 or (y2 - y1) < 0.01:
        raise ValueError("box is too small — draw a bigger rectangle")
    return vals


def validate_name(name) -> str:
    """Owner object name: 1-60 characters of free text, or ValueError."""
    text = str(name or "").strip()
    if not text:
        raise ValueError("give the object a name first")
    if len(text) > 60:
        raise ValueError("object name must be 60 characters or fewer")
    return text


def _unique_id(objects: list, base: str) -> str:
    taken = {o.get("id") for o in objects}
    if base not in taken:
        return base
    n = 2
    while f"{base}_{n}" in taken:
        n += 1
    return f"{base}_{n}"


def _downscale(frame, target_w: int = 160):
    """Numpy frame -> smaller numpy frame (block-mean, no PIL needed).

    Frames arrive as HxWx3 uint8 arrays. Downscaling keeps the
    per-scan comparison cheap on a 2-core box, and patch means
    are stable at this size.
    """
    import numpy as np

    h, w = frame.shape[:2]
    if w <= target_w:
        return frame
    step = max(1, w // target_w)
    small = frame[::step, ::step]
    return small


def patch_signature(frame, box: list[float]) -> dict:
    """Baseline signature of ``box`` in ``frame`` (numpy HxWx3 uint8).

    Returns mean RGB of the patch, mean RGB of the whole frame,
    and the patch signature = patch mean minus frame mean (so a
    uniform brightness shift cancels out), all on a 0-255 scale.
    """
    import numpy as np

    small = _downscale(frame)
    h, w = small.shape[:2]
    x1, y1, x2, y2 = box
    px1, px2 = max(0, int(x1 * w)), min(w, int(math.ceil(x2 * w)))
    py1, py2 = max(0, int(y1 * h)), min(h, max(0, int(math.ceil(y2 * h))))
    if px2 <= px1 or py2 <= py1:
        raise ValueError("box covers no pixels in this frame")
    patch = small[py1:py2, px1:px2].astype(float)
    patch_mean = [float(v) for v in patch.reshape(-1, 3).mean(axis=0)]
    frame_mean = [float(v) for v in small.reshape(-1, 3).mean(axis=0)]
    signature = [p - f for p, f in zip(patch_mean, frame_mean)]
    return {"patch_mean": patch_mean, "frame_mean": frame_mean,
            "signature": signature}


def _signature_diff(sig_a: list[float], sig_b: list[float]) -> float:
    """Mean absolute difference between two signatures (0-255)."""
    return sum(abs(a - b) for a, b in zip(sig_a, sig_b)) / 3.0


def _patch_at(frame, box: list[float]) -> list[float]:
    small = _downscale(frame)
    h, w = small.shape[:2]
    x1, y1, x2, y2 = box
    px1 = max(0, int(x1 * w))
    px2 = min(w, max(px1 + 1, int(math.ceil(x2 * w))))
    py1 = max(0, int(y1 * h))
    py2 = min(h, max(py1 + 1, int(math.ceil(y2 * h))))
    patch = small[py1:py2, px1:px2].astype(float)
    frame_mean = [float(v) for v in small.reshape(-1, 3).mean(axis=0)]
    patch_mean = [float(v) for v in patch.reshape(-1, 3).mean(axis=0)]
    return [p - f for p, f in zip(patch_mean, frame_mean)]


def _overlaps(a: list[float], b: list[float]) -> bool:
    """True when boxes a and b overlap by more than half of a's area."""
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    if x2 <= x1 or y2 <= y1:
        return False
    inter = (x2 - x1) * (y2 - y1)
    area = (a[2] - a[0]) * (a[3] - a[1])
    return area > 0 and inter / area > 0.5


def search_elsewhere(frame, box: list[float], baseline_sig: list[float]):
    """Coarse search for a patch matching ``baseline_sig`` elsewhere.

    Same box size, stepped across the frame in SEARCH_STEP
    increments, skipping positions that mostly overlap the
    original box. Returns (best_box, best_diff) or (None, None)
    when nothing matches within FOUND_THRESHOLD.
    """
    bw = box[2] - box[0]
    bh = box[3] - box[1]
    best_box = None
    best_diff = None
    y = 0.0
    while y + bh <= 1.0 + 1e-9:
        x = 0.0
        while x + bw <= 1.0 + 1e-9:
            cand = [x, y, x + bw, y + bh]
            if not _overlaps(cand, box):
                diff = _signature_diff(_patch_at(frame, cand), baseline_sig)
                if best_diff is None or diff < best_diff:
                    best_diff = diff
                    best_box = cand
            x += SEARCH_STEP
        y += SEARCH_STEP
    if best_box is not None and best_diff is not None and best_diff <= FOUND_THRESHOLD:
        return best_box, best_diff
    return None, None


def classify(frame, obj: dict) -> tuple[str, list[float] | None]:
    """Status of one object in ``frame``: (status, moved_to_box).

    ``moved_to_box`` is set only for ``moved``. Objects with no
    baseline are ``no_baseline`` and are never checked.
    """
    baseline = obj.get("baseline") or {}
    sig = baseline.get("signature")
    if not sig:
        return "no_baseline", None
    box = validate_box(obj["box"])
    current = _patch_at(frame, box)
    if _signature_diff(current, sig) <= MOVED_THRESHOLD:
        return "in_place", None
    found_box, _diff = search_elsewhere(frame, box, sig)
    if found_box is not None:
        return "moved", found_box
    return "not_seen", None


def public_view(obj: dict) -> dict:
    """What the panel shows for one object: no baseline internals."""
    return {
        "id": obj.get("id", ""),
        "name": obj.get("name", ""),
        "box": [float(v) for v in obj.get("box", [0, 0, 0, 0])],
        "status": obj.get("status", "no_baseline"),
        "status_at": obj.get("status_at"),
        "last_checked": obj.get("last_checked"),
        "moved_to": obj.get("moved_to"),
        "has_baseline": bool((obj.get("baseline") or {}).get("signature")),
    }


def load(path: str) -> list:
    """Objects from ``path``; missing or malformed file -> []."""
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or not isinstance(data.get("objects"), list):
        return []
    out = []
    for raw in data["objects"]:
        if not isinstance(raw, dict):
            continue
        try:
            name = validate_name(raw.get("name", ""))
            box = validate_box(raw.get("box"))
        except (ValueError, TypeError):
            continue
        status = raw.get("status") if raw.get("status") in _STATUSES else "no_baseline"
        out.append({
            "id": str(raw.get("id") or slugify_name(name)),
            "name": name,
            "box": box,
            "baseline": raw.get("baseline") if isinstance(raw.get("baseline"), dict) else None,
            "template": raw.get("template") if isinstance(raw.get("template"), dict) else None,
            "status": status,
            "status_at": raw.get("status_at"),
            "last_checked": raw.get("last_checked"),
            "moved_to": raw.get("moved_to"),
        })
    return out


def save(path: str, objects: list) -> None:
    """Write objects to ``path`` (parent dir created if needed)."""
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    payload = {"version": 1, "objects": objects}
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2)
    os.replace(tmp, path)


def add_object(objects: list, name, box, frame=None) -> tuple[list, dict]:
    """Append a named object; baseline from ``frame`` when given.

    ``frame`` is a numpy HxWx3 array, or None (object saved with
    no baseline — it is not checked until re-baselined).
    Returns (new_objects, the_object). Raises ValueError on bad
    name/box.
    """
    name = validate_name(name)
    box = validate_box(box)
    baseline = None
    template = None
    status = "no_baseline"
    if frame is not None:
        try:
            baseline = patch_signature(frame, box)
            status = "in_place"
        except (ValueError, IndexError):
            baseline = None
            status = "no_baseline"
        # Object-move phase 2 template (see app/object_move.py):
        # taken from the same frame as the baseline, so a
        # later search compares like with like. Failure
        # here never blocks saving the object.
        try:
            import object_move as _om
            template = _om.template_signature(frame, box)
        except Exception:
            template = None
    obj = {
        "id": _unique_id(objects, slugify_name(name)),
        "name": name,
        "box": box,
        "baseline": baseline,
        "template": template,
        "status": status,
        "status_at": None,
        "last_checked": None,
        "moved_to": None,
    }
    return objects + [obj], obj


def rebaseline(objects: list, obj_id: str, frame,
               box=None) -> tuple[list, dict]:
    """Re-take the baseline of one object from ``frame``.

    This is the "this is where it is now" button after a
    deliberate move. When ``box`` is given (the owner dragged a
    new rectangle around where the object is now), the object's
    box moves to it and the baseline is taken from the new box —
    that is the normal deliberate-move flow, and the AI learns
    the new place as where the object is now. When ``box`` is None the baseline is retaken
    from the existing box (useful after a light change, not
    after a move: the old box would then baseline whatever is
    there now). Raises KeyError (unknown id) or ValueError
    (no usable frame/baseline/box).
    """
    new_box = validate_box(box) if box is not None else None
    out = []
    found = None
    for obj in objects:
        if obj.get("id") == obj_id:
            if frame is None:
                raise ValueError("no picture yet — re-baseline when a frame is showing")
            use_box = new_box if new_box is not None else obj["box"]
            baseline = patch_signature(frame, use_box)
            try:
                import object_move as _om
                template = _om.template_signature(frame, use_box)
            except Exception:
                template = obj.get("template")
            obj = dict(obj, box=use_box, baseline=baseline, template=template,
                       status="in_place",
                       status_at=None, last_checked=None, moved_to=None)
            found = obj
        out.append(obj)
    if found is None:
        raise KeyError(f"unknown cage object {obj_id!r}")
    return out, found


def remove_object(objects: list, obj_id: str) -> list:
    """Objects without ``obj_id``; unknown id leaves the list unchanged."""
    return [o for o in objects if o.get("id") != obj_id]


def check_all(objects: list, frame, now_iso: str | None,
              pending: dict | None = None) -> tuple[list, list]:
    """Check every baselined object against ``frame``.

    ``pending`` maps object id -> (candidate_status, count) for
    the CONFIRM_SCANS rule; it is mutated in place and is kept
    in memory only (a restart re-confirms from scratch — safe).
    Returns (new_objects, changed) where changed is a list of
    {id, name, status, moved_to} for objects whose published
    status just flipped.
    """
    if pending is None:
        pending = {}
    out = []
    changed = []
    for obj in objects:
        if not (obj.get("baseline") or {}).get("signature"):
            out.append(dict(obj, last_checked=now_iso) if now_iso else obj)
            continue
        try:
            status, moved_to = classify(frame, obj)
        except (ValueError, IndexError):
            out.append(obj)
            continue
        if status == obj.get("status"):
            pending.pop(obj.get("id"), None)
            out.append(dict(obj, last_checked=now_iso,
                            moved_to=moved_to if status == "moved" else None))
            continue
        prev = pending.get(obj.get("id"))
        if prev and prev[0] == status:
            count = prev[1] + 1
        else:
            count = 1
        if count >= CONFIRM_SCANS:
            pending.pop(obj.get("id"), None)
            new = dict(obj, status=status, status_at=now_iso,
                       last_checked=now_iso,
                       moved_to=moved_to if status == "moved" else None)
            out.append(new)
            changed.append({"id": new["id"], "name": new["name"],
                            "status": status, "moved_to": new["moved_to"]})
        else:
            pending[obj.get("id")] = (status, count)
            out.append(dict(obj, last_checked=now_iso))
    return out, changed


def jpeg_to_frame(jpeg_bytes: bytes):
    """JPEG bytes -> numpy RGB array, or None when undecodable."""
    if not jpeg_bytes:
        return None
    try:
        import io

        from PIL import Image
        import numpy as np

        with Image.open(io.BytesIO(jpeg_bytes)) as img:
            return np.asarray(img.convert("RGB"))
    except Exception:
        return None
