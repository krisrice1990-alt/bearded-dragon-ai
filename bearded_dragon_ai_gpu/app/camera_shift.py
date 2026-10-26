"""Camera-shift auto-move, PHASE 1 — camera pan only (Zones scope).

Owner directive (2026-10-26): after the camera moves, the app
should know ITSELF that stuff moved and move zones / cage boxes
to match the new view, instead of the owner redrawing every zone
and dragging every box. This module is phase 1 only: a pure
camera pan/translation. It deliberately does NOT do object-move
(phase 2), tilt/zoom/rotation following, model training, or
anything outside Zones + Cage objects.

Design source: ~/workspace/auto-move-research/NOTES.md (research,
2026-10-26). Thresholds below marked STARTING POINT are the
notes' synthetic starting points, NOT values tuned on real cage
frames — real moved-camera examples are still needed to tune
them, and the panel must never claim otherwise.

Method (numpy + Pillow only — no OpenCV, no scipy, per the
add-on's dependency set):
- A scene reference: one downscaled grayscale frame, 320x180,
  stored in the add-on's share dir (see files below), plus
  reference_at and reference_mode (day/IR). It is updated ONLY
  on owner Save zones, owner Save / re-baseline of a cage
  object, or owner Confirm of an auto-move — never silently on
  a tick, or the reference would drift onto the moved view and
  the shift would become unmeasurable.
- Shift estimate: FFT phase correlation between the reference
  and the current frame (both 320x180 grayscale). The dragon's
  detection box is masked out (filled with reference pixels
  there) so Spike himself cannot drive the estimate.
- Gates, all must pass before anything is PROPOSED (never
  silently adopted): same day/IR mode; Spike covering at most
  ~30% of the frame; phase-correlation peak >= PEAK_MIN
  (0.5, STARTING POINT); shift at least ~2% of frame width on
  an axis (below that is jitter, not a move); shifted residual
  clearly beating unshifted residual (ratio < 0.8, STARTING
  POINT). Anything else is a plain failure: tilt/zoom/
  rotation, low peak, day/night change, or too much of the old
  view leaving the frame shift NOTHING and say why.
- Zones and cage boxes shift TOGETHER by the same (dx, dy) in
  fractions, clipped to 0..1. Any zone/box that would lose
  more than 50% of its area off-frame is flagged in the
  proposal (not silently clipped to a sliver); if EVERY zone
  and box would lose that much, the move is refused as
  "too much left the frame".

Files (all under one dir — in production the cage objects
file's dir, i.e. /share/animal_detector/):
- scene_reference.png — 320x180 grayscale reference frame.
- scene_reference.json — {reference_at, reference_mode}.
- scene_reference_prev.png + camera_shift_undo.json — the
  pre-Confirm snapshot (old zones_json, old cage objects,
  old reference) that makes one-tap Undo possible even across
  the deferred restart that a zones save schedules.
"""

from __future__ import annotations

import copy
import io
import json
import math
import os
import shutil

REF_W = 320
REF_H = 180
# STARTING POINT (research notes §4, synthetic only — not tuned
# on real cage frames): accept a shift estimate only at/above
# this phase-correlation peak.
PEAK_MIN = 0.5
# A shift smaller than this fraction of the frame on either
# axis is jitter, not a move (research notes §4: ~2% width).
MIN_SHIFT_FRAC = 0.02
# Shifted residual must beat unshifted residual by this ratio
# to count as "clearly beats" (STARTING POINT, synthetic only).
RESIDUAL_RATIO_MAX = 0.8
# A zone/box losing more than this fraction of its area
# off-frame is flagged, not silently clipped (notes §4).
OFF_FRAME_FLAG = 0.5
# Spike masking gate (notes §4): defer when the dragon's
# detection box covers more than this fraction of the frame.
MAX_SPIKE_COVER = 0.30
# Reshape gates (v1.12.42, STARTING POINTS, synthetic only —
# not tuned on real cage frames): a per-object template re-fit
# is only proposed when its normalised cross-correlation is
# this high AND beats its second-best candidate by this margin.
# Below either, the global shifted/scaled box stands — a
# low-texture rock/stick in IR honestly cannot be re-fitted
# from a mean-colour patch, and a false re-fit is worse than
# no re-fit (wrong box + wrong baseline = object lost silently).
REFIT_MIN_SCORE = 0.65
REFIT_MIN_MARGIN = 0.10
# Global scale candidates for a camera that moved closer /
# further (not just sideways): content size relative to the
# reference. 1.0 is the pure-pan path, tried first.
SCALE_CANDIDATES = (0.8, 0.9, 1.1, 1.25)
# Day vs IR heuristic (STARTING POINT, not tuned): mean
# per-pixel channel spread below this reads as grayscale/IR.
# A colour day cage (brown wood, pale rock) spreads far wider.
GRAY_SPREAD_MAX = 8.0

REF_PNG = "scene_reference.png"
REF_JSON = "scene_reference.json"
REF_PREV_PNG = "scene_reference_prev.png"
UNDO_JSON = "camera_shift_undo.json"


def _paths(base_dir: str) -> dict:
    return {
        "png": os.path.join(base_dir, REF_PNG),
        "json": os.path.join(base_dir, REF_JSON),
        "prev_png": os.path.join(base_dir, REF_PREV_PNG),
        "undo": os.path.join(base_dir, UNDO_JSON),
    }


def frame_mode(frame) -> str:
    """'ir' for a near-grayscale frame, else 'day'.

    ``frame`` is a numpy HxWx3 uint8 array. IR night pictures
    are grayscale; day pictures carry colour. This is a
    heuristic starting point, not a sensor reading.
    """
    import numpy as np

    arr = np.asarray(frame)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return "day"
    spread = float(np.mean(arr.astype(float).max(axis=2)
                           - arr.astype(float).min(axis=2)))
    return "ir" if spread <= GRAY_SPREAD_MAX else "day"


def to_gray(frame):
    """Numpy RGB frame -> 320x180 float grayscale array."""
    import io as _io

    import numpy as np
    from PIL import Image

    img = Image.fromarray(np.asarray(frame).astype("uint8"), mode="RGB")
    img = img.convert("L").resize((REF_W, REF_H), Image.BILINEAR)
    return np.asarray(img).astype(float)


def gray_to_png_bytes(gray) -> bytes:
    """Float grayscale array -> grayscale PNG bytes (320x180)."""
    import numpy as np
    from PIL import Image

    buf = io.BytesIO()
    Image.fromarray(np.clip(gray, 0, 255).astype("uint8"),
                    mode="L").save(buf, format="PNG")
    return buf.getvalue()


def png_bytes_to_gray(data: bytes):
    """Grayscale PNG bytes -> float array, or None."""
    import io as _io

    import numpy as np
    from PIL import Image

    try:
        with Image.open(_io.BytesIO(data)) as img:
            img = img.convert("L").resize((REF_W, REF_H),
                                          Image.BILINEAR)
            return np.asarray(img).astype(float)
    except Exception:
        return None


def save_reference(base_dir: str, frame, reference_at,
                   reference_mode: str | None = None) -> bool:
    """Store the reference frame + metadata. False on failure."""
    try:
        os.makedirs(base_dir, exist_ok=True)
        gray = to_gray(frame)
        mode = reference_mode or frame_mode(frame)
        paths = _paths(base_dir)
        tmp = paths["png"] + ".tmp"
        with open(tmp, "wb") as fh:
            fh.write(gray_to_png_bytes(gray))
        os.replace(tmp, paths["png"])
        meta = {"reference_at": reference_at,
                "reference_mode": mode}
        tmp = paths["json"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2)
        os.replace(tmp, paths["json"])
        return True
    except (OSError, ValueError):
        return False


def load_reference(base_dir: str):
    """(gray_array, meta_dict) or (None, None) when absent/bad."""
    paths = _paths(base_dir)
    try:
        with open(paths["png"], "rb") as fh:
            gray = png_bytes_to_gray(fh.read())
        with open(paths["json"], encoding="utf-8") as fh:
            meta = json.load(fh)
    except (OSError, ValueError):
        return None, None
    if gray is None or not isinstance(meta, dict):
        return None, None
    return gray, meta


def reference_info(base_dir: str) -> dict:
    """Status-safe reference summary for the panel."""
    _gray, meta = load_reference(base_dir)
    if meta is None:
        return {"has_reference": False, "reference_at": None,
                "reference_mode": None}
    return {"has_reference": True,
            "reference_at": meta.get("reference_at"),
            "reference_mode": meta.get("reference_mode")}


def save_undo(base_dir: str, zones_json: str, objects: list,
              reference_at, reference_mode) -> bool:
    """Snapshot pre-Confirm state for one-tap Undo."""
    try:
        os.makedirs(base_dir, exist_ok=True)
        paths = _paths(base_dir)
        if os.path.isfile(paths["png"]):
            shutil.copyfile(paths["png"], paths["prev_png"])
        payload = {"zones_json": zones_json,
                   "objects": copy.deepcopy(objects),
                   "reference_at": reference_at,
                   "reference_mode": reference_mode,
                   "has_previous_reference": os.path.isfile(
                       paths["prev_png"])}
        tmp = paths["undo"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh, indent=2)
        os.replace(tmp, paths["undo"])
        return True
    except OSError:
        return False


def load_undo(base_dir: str):
    """Undo payload dict, or None."""
    try:
        with open(_paths(base_dir)["undo"], encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def clear_undo(base_dir: str) -> None:
    """Consume the undo snapshot (one-tap, single use)."""
    for key in ("undo", "prev_png"):
        try:
            os.remove(_paths(base_dir)[key])
        except OSError:
            pass


def has_undo(base_dir: str) -> bool:
    return load_undo(base_dir) is not None


def restore_reference_from_undo(base_dir: str) -> bool:
    """Put the pre-Confirm reference frame + metadata back."""
    paths = _paths(base_dir)
    undo = load_undo(base_dir)
    if undo is None or not undo.get("has_previous_reference"):
        return False
    try:
        if not os.path.isfile(paths["prev_png"]):
            return False
        shutil.copyfile(paths["prev_png"], paths["png"])
        meta = {"reference_at": undo.get("reference_at"),
                "reference_mode": undo.get("reference_mode")}
        tmp = paths["json"] + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(meta, fh, indent=2)
        os.replace(tmp, paths["json"])
        return True
    except OSError:
        return False


def _mask_fill(gray, ref_gray, spike_boxes):
    """Fill Spike's detection boxes in ``gray`` with ref pixels.

    Returns (filled_array, masked_fraction). Boxes are 0..1
    fractions; a box list may be empty.
    """
    import numpy as np

    out = np.array(gray, dtype=float, copy=True)
    h, w = gray.shape[:2]
    masked = 0
    for box in spike_boxes or []:
        try:
            x1, y1, x2, y2 = (float(v) for v in box)
        except (TypeError, ValueError):
            continue
        px1, px2 = max(0, int(x1 * w)), min(w, int(math.ceil(x2 * w)))
        py1, py2 = max(0, int(y1 * h)), min(h, int(math.ceil(y2 * h)))
        if px2 <= px1 or py2 <= py1:
            continue
        out[py1:py2, px1:px2] = ref_gray[py1:py2, px1:px2]
        masked += (px2 - px1) * (py2 - py1)
    return out, masked / float(h * w) if h * w else 0.0


def estimate_shift(ref_gray, cur_gray, spike_boxes=None):
    """FFT phase correlation: (dx_px, dy_px, peak).

    Positive dx means the scene content moved right by dx
    pixels in the current frame vs the reference (i.e. the
    camera panned left); the caller shifts zones/boxes by the
    SAME (dx, dy) to follow the content. Peak is the
    correlation-surface maximum in [0, 1] for the normalised
    cross-power spectrum.
    """
    import numpy as np

    ref = np.asarray(ref_gray, dtype=float)
    cur, _masked = _mask_fill(np.asarray(cur_gray, dtype=float),
                              ref, spike_boxes)
    ref_c = ref - ref.mean()
    cur_c = cur - cur.mean()
    f_ref = np.fft.fft2(ref_c)
    f_cur = np.fft.fft2(cur_c)
    cross = np.conj(f_ref) * f_cur
    denom = np.abs(cross)
    denom[denom == 0] = 1.0
    corr = np.fft.ifft2(cross / denom).real
    idx = int(np.argmax(corr))
    peak = float(corr.flat[idx])
    h, w = ref.shape[:2]
    dy, dx = divmod(idx, w)
    if dx > w // 2:
        dx -= w
    if dy > h // 2:
        dy -= h
    return dx, dy, peak


def _overlap_residual(ref_gray, cur_gray, dx: int, dy: int,
                      spike_boxes=None):
    """Mean abs difference on the overlap of ref shifted by
    (dx, dy) onto cur, Spike boxes excluded. None if the
    overlap is empty or fully masked."""
    import numpy as np

    ref = np.asarray(ref_gray, dtype=float)
    cur = np.asarray(cur_gray, dtype=float)
    h, w = ref.shape[:2]
    x0, x1 = max(0, dx), min(w, w + dx)
    y0, y1 = max(0, dy), min(h, h + dy)
    if x1 <= x0 or y1 <= y0:
        return None
    # cur[x0:x1, y0:y1] corresponds to ref[x0-dx:x1-dx, ...].
    ref_patch = ref[y0 - dy:y1 - dy, x0 - dx:x1 - dx]
    cur_patch = cur[y0:y1, x0:x1]
    diff = np.abs(ref_patch - cur_patch)
    mask = np.ones(diff.shape, dtype=bool)
    for box in spike_boxes or []:
        try:
            bx1, by1, bx2, by2 = (float(v) for v in box)
        except (TypeError, ValueError):
            continue
        px1 = max(x0, int(bx1 * w))
        px2 = min(x1, int(math.ceil(bx2 * w)))
        py1 = max(y0, int(by1 * h))
        py2 = min(y1, int(math.ceil(by2 * h)))
        if px2 > px1 and py2 > py1:
            mask[py1 - y0:py2 - y0, px1 - x0:px2 - x0] = False
    if not mask.any():
        return None
    return float(diff[mask].mean())


def check_shift(ref_gray, cur_gray, cur_mode: str, ref_mode: str,
                spike_boxes=None):
    """Gate + estimate a camera shift.

    Returns a dict: {ok, dx, dy, dx_frac, dy_frac, peak,
    residual_shifted, residual_unshifted, reason}. ``ok``
    False always carries a plain ``reason`` and shifts
    nothing; the caller must surface the reason, not invent
    a shift. Reasons distinguish: no reference is handled by
    the caller (this function assumes a reference exists);
    mode mismatch, Spike covering too much, no shift found
    (peak high at ~0), and cannot-follow (low peak or
    residual not clearly better — tilt/zoom/rotation shaped).
    """
    if cur_mode != ref_mode:
        return {"ok": False, "dx": 0, "dy": 0, "dx_frac": 0.0,
                "dy_frac": 0.0, "peak": 0.0,
                "residual_shifted": None,
                "residual_unshifted": None,
                "reason": ("Light changed since the reference "
                           "(day vs night) — cannot tell if the "
                           "camera moved yet.")}
    _filled, masked_frac = _mask_fill(cur_gray, ref_gray,
                                      spike_boxes)
    if masked_frac > MAX_SPIKE_COVER:
        return {"ok": False, "dx": 0, "dy": 0, "dx_frac": 0.0,
                "dy_frac": 0.0, "peak": 0.0,
                "residual_shifted": None,
                "residual_unshifted": None,
                "reason": ("Spike is covering too much of the "
                           "picture right now — try again when "
                           "he moves.")}
    dx, dy, peak = estimate_shift(ref_gray, cur_gray, spike_boxes)
    dx_frac, dy_frac = dx / REF_W, dy / REF_H
    if peak < PEAK_MIN:
        return {"ok": False, "dx": dx, "dy": dy,
                "dx_frac": dx_frac, "dy_frac": dy_frac,
                "peak": peak, "residual_shifted": None,
                "residual_unshifted": None,
                "reason": ("Could not follow the camera move — "
                           "it looks like a tilt, zoom or turn, "
                           "not just a sideways / up-down shift. "
                           "Please redraw.")}
    if max(abs(dx_frac), abs(dy_frac)) < MIN_SHIFT_FRAC:
        return {"ok": False, "dx": dx, "dy": dy,
                "dx_frac": dx_frac, "dy_frac": dy_frac,
                "peak": peak, "residual_shifted": None,
                "residual_unshifted": None,
                "reason": ("No camera shift found — the view "
                           "still lines up with the reference.")}
    res_shift = _overlap_residual(ref_gray, cur_gray, dx, dy,
                                  spike_boxes)
    res_plain = _overlap_residual(ref_gray, cur_gray, 0, 0,
                                  spike_boxes)
    if (res_shift is None or res_plain is None
            or res_shift >= RESIDUAL_RATIO_MAX * res_plain):
        return {"ok": False, "dx": dx, "dy": dy,
                "dx_frac": dx_frac, "dy_frac": dy_frac,
                "peak": peak, "residual_shifted": res_shift,
                "residual_unshifted": res_plain,
                "reason": ("The picture changed in a way a "
                           "simple shift cannot explain — "
                           "please redraw.")}
    return {"ok": True, "dx": dx, "dy": dy, "dx_frac": dx_frac,
            "dy_frac": dy_frac, "peak": peak,
            "residual_shifted": res_shift,
            "residual_unshifted": res_plain, "reason": ""}


def _clip_point(p, dx_frac, dy_frac):
    return [min(1.0, max(0.0, p[0] + dx_frac)),
            min(1.0, max(0.0, p[1] + dy_frac))]


def _area_lost_box(box, new_box) -> float:
    """Fraction of the original box's area lost off-frame."""
    old_area = max(0.0, (box[2] - box[0]) * (box[3] - box[1]))
    if old_area <= 0:
        return 0.0
    new_area = max(0.0, (new_box[2] - new_box[0])
                   * (new_box[3] - new_box[1]))
    return max(0.0, 1.0 - new_area / old_area)


def _poly_area(points) -> float:
    """Shoelace area of a polygon (0 for <3 points)."""
    if len(points) < 3:
        return 0.0
    total = 0.0
    for i, p in enumerate(points):
        q = points[(i + 1) % len(points)]
        total += p[0] * q[1] - q[0] * p[1]
    return abs(total) / 2.0


def shift_box(box, dx_frac, dy_frac):
    """Shifted box (clipped 0..1) + area-lost fraction."""
    x1 = box[0] + dx_frac
    y1 = box[1] + dy_frac
    x2 = box[2] + dx_frac
    y2 = box[3] + dy_frac
    new = [min(1.0, max(0.0, x1)), min(1.0, max(0.0, y1)),
           min(1.0, max(0.0, x2)), min(1.0, max(0.0, y2))]
    if new[2] <= new[0] or new[3] <= new[1]:
        return new, 1.0
    return new, _area_lost_box(box, new)


def shift_zone(zone, dx_frac, dy_frac):
    """Shifted zone dict (same id/name/classic/shape) +
    area-lost fraction. Rect zones keep 2 corner points;
    poly zones shift every vertex (area loss is the
    bounding-shape approximation from clipped vertices)."""
    points = zone.get("points") or []
    new_points = [_clip_point(p, dx_frac, dy_frac)
                  for p in points]
    if zone.get("shape") == "rect" and len(points) == 2:
        old_box = [points[0][0], points[0][1],
                   points[1][0], points[1][1]]
        new_box = [new_points[0][0], new_points[0][1],
                   new_points[1][0], new_points[1][1]]
        lost = _area_lost_box(old_box, new_box)
    else:
        old_area = _poly_area(points)
        new_area = _poly_area(new_points)
        lost = (max(0.0, 1.0 - new_area / old_area)
                if old_area > 0 else 0.0)
    new_zone = dict(zone)
    new_zone["points"] = new_points
    return new_zone, lost


def _resize_around_centre(gray, factor):
    """Resize ``gray`` by ``factor`` about its centre, back to
    REF_W x REF_H (crop if larger, mean-pad if smaller). Used
    for scale estimation: a camera that moved closer makes
    content larger, so shrinking the current frame by 1/scale
    about the centre should re-align it with the reference.
    """
    import numpy as np
    from PIL import Image

    arr = np.asarray(gray, dtype=float)
    img = Image.fromarray(np.clip(arr, 0, 255).astype("uint8"), mode="L")
    nw, nh = max(1, int(round(REF_W * factor))), max(1, int(round(REF_H * factor)))
    resized = img.resize((nw, nh), Image.BILINEAR)
    out = np.full((REF_H, REF_W), float(arr.mean()), dtype=float)
    x0 = max(0, (REF_W - nw) // 2)
    y0 = max(0, (REF_H - nh) // 2)
    sx0 = max(0, (nw - REF_W) // 2)
    sy0 = max(0, (nh - REF_H) // 2)
    w = min(nw, REF_W)
    h = min(nh, REF_H)
    out[y0:y0 + h, x0:x0 + w] = np.asarray(resized)[sy0:sy0 + h, sx0:sx0 + w]
    return out


def check_shift_with_scale(ref_gray, cur_gray, cur_mode, ref_mode,
                           spike_boxes=None):
    """Pan first (check_shift, unchanged), then scale.

    Returns the pan result plus ``scale`` (1.0 for a pure pan).
    If pan fails for a cannot-follow reason (low peak or
    residual), each scale candidate is tried: shrink the
    current frame by 1/scale about the centre, phase-correlate
    against the reference, and accept only with peak >=
    PEAK_MIN and residual ratio < RESIDUAL_RATIO_MAX. A scale
    move is still a move even with a small translation, so
    MIN_SHIFT_FRAC does not gate it. Tilt/rotation still
    fails plainly: no scale candidate will pass both gates
    for a rotated frame (synthetic 5-degree rotation: peak
    0.016 in the research notes).
    """
    pan = check_shift(ref_gray, cur_gray, cur_mode, ref_mode, spike_boxes)
    if pan["ok"]:
        pan["scale"] = 1.0
        return pan
    if cur_mode != ref_mode:
        pan["scale"] = 1.0
        return pan
    best = None
    for scale in SCALE_CANDIDATES:
        shrunk = _resize_around_centre(cur_gray, 1.0 / scale)
        dx, dy, peak = estimate_shift(ref_gray, shrunk, spike_boxes)
        if peak < PEAK_MIN:
            continue
        res_shift = _overlap_residual(ref_gray, shrunk, dx, dy, spike_boxes)
        # Plain residual is against the ORIGINAL current frame,
        # not the shrunk one: for a pure scale move the shrunk
        # shift is 0, so shrunk-vs-shrunk would always be 1.0.
        res_plain = _overlap_residual(ref_gray, cur_gray, 0, 0, spike_boxes)
        if (res_shift is None or res_plain is None
                or res_shift >= RESIDUAL_RATIO_MAX * res_plain):
            continue
        if best is None or peak > best["peak"]:
            best = {"ok": True, "dx": dx, "dy": dy,
                    "dx_frac": dx / REF_W, "dy_frac": dy / REF_H,
                    "peak": peak, "residual_shifted": res_shift,
                    "residual_unshifted": res_plain, "reason": "",
                    "scale": scale}
    if best is not None:
        return best
    pan["scale"] = 1.0
    return pan


def transform_point(p, dx_frac, dy_frac, scale=1.0):
    """Ref point -> current point: scale about the centre,
    then the (scaled) shift. scale=1.0 is exactly the old
    shift: p + (dx_frac, dy_frac)."""
    return [min(1.0, max(0.0, 0.5 + (p[0] - 0.5) * scale + dx_frac * scale)),
            min(1.0, max(0.0, 0.5 + (p[1] - 0.5) * scale + dy_frac * scale))]


def transform_box(box, dx_frac, dy_frac, scale=1.0):
    """Reshaped box (clipped 0..1) + off-frame area lost.

    Off-frame loss is measured against the box's SCALED area
    (not its old area): a camera moving closer legitimately
    makes every box bigger, and that growth must not read as
    "area lost". Only clipping at the frame edge counts.
    """
    x1 = 0.5 + (box[0] - 0.5) * scale + dx_frac * scale
    y1 = 0.5 + (box[1] - 0.5) * scale + dy_frac * scale
    x2 = 0.5 + (box[2] - 0.5) * scale + dx_frac * scale
    y2 = 0.5 + (box[3] - 0.5) * scale + dy_frac * scale
    scaled_area = max(0.0, (x2 - x1) * (y2 - y1))
    new = [min(1.0, max(0.0, x1)), min(1.0, max(0.0, y1)),
           min(1.0, max(0.0, x2)), min(1.0, max(0.0, y2))]
    if new[2] <= new[0] or new[3] <= new[1] or scaled_area <= 0:
        return new, 1.0
    clipped_area = (new[2] - new[0]) * (new[3] - new[1])
    return new, max(0.0, 1.0 - clipped_area / scaled_area)


def transform_zone(zone, dx_frac, dy_frac, scale=1.0):
    """Zone with every vertex transformed + off-frame loss.

    Rect zones keep the old shift_zone special case (2 corner
    points have no polygon area): loss is clipped area over
    SCALED area, so a zoom-in growing a zone is not read as
    loss, while clipping at the frame edge is.
    """
    points = zone.get("points") or []
    new_points = [transform_point(p, dx_frac, dy_frac, scale)
                  for p in points]
    if zone.get("shape") == "rect" and len(points) == 2:
        old_box = [points[0][0], points[0][1],
                   points[1][0], points[1][1]]
        new_box = [new_points[0][0], new_points[0][1],
                   new_points[1][0], new_points[1][1]]
        scaled_area = max(0.0, (old_box[2] - old_box[0]) * scale
                          * (old_box[3] - old_box[1]) * scale)
        clipped_area = max(0.0, (new_box[2] - new_box[0])
                           * (new_box[3] - new_box[1]))
        lost = (max(0.0, 1.0 - clipped_area / scaled_area)
                if scaled_area > 0 else 0.0)
    else:
        old_area = _poly_area(points)
        scaled_area = old_area * scale * scale
        new_area = _poly_area(new_points)
        lost = (max(0.0, 1.0 - new_area / scaled_area)
                if scaled_area > 0 else 0.0)
    new_zone = dict(zone)
    new_zone["points"] = new_points
    return new_zone, lost


def refit_box(ref_gray, cur_gray, old_box, proposed_box,
              spike_boxes=None):
    """Re-fit ONE cage object's box in the new picture.

    Template = the reference patch at the object's OLD box
    (the thing as it looked when it was drawn). Search a
    bounded window around the proposed (shifted/scaled) box
    (+/-20% of the frame, step 4 px) at three relative sizes
    (1.0, 0.85, 1.18), by normalised cross-correlation.
    Returns (box, score, margin, reshaped). If the template
    is flat (std < 1 — e.g. a solid-colour patch, which is
    exactly what a low-texture rock/stick looks like in IR),
    or no candidate clears score + margin + centre gates,
    the proposed box stands unchanged with score 0 — a
    failed re-fit must never invent a box. Spike boxes are
    NOT masked here: a candidate overlapping a Spike box is
    simply not trusted, because the patch there is Spike,
    not the object (handled by the caller: it is still
    offered only if it clears the gates, and always only
    as a dashed proposal for owner Confirm).
    """
    import numpy as np
    from PIL import Image

    ref = np.asarray(ref_gray, dtype=float)
    cur = np.asarray(cur_gray, dtype=float)
    h, w = ref.shape[:2]
    try:
        ox1, oy1, ox2, oy2 = (float(v) for v in old_box)
        px1, py1, px2, py2 = (float(v) for v in proposed_box)
    except (TypeError, ValueError):
        return list(proposed_box), 0.0, 0.0, False
    rx1, rx2 = max(0, int(ox1 * w)), min(w, int(math.ceil(ox2 * w)))
    ry1, ry2 = max(0, int(oy1 * h)), min(h, int(math.ceil(oy2 * h)))
    if rx2 - rx1 < 8 or ry2 - ry1 < 8:
        return list(proposed_box), 0.0, 0.0, False
    template = ref[ry1:ry2, rx1:rx2]
    if float(template.std()) < 1.0:
        return list(proposed_box), 0.0, 0.0, False
    pcx, pcy = (px1 + px2) / 2.0, (py1 + py2) / 2.0
    pw, ph = px2 - px1, py2 - py1
    best = None  # (score, box)
    second = 0.0
    for rel in (1.0, 0.85, 1.18, 1.25, 0.8):
        tw = max(8, int(round(pw * w * rel)))
        th = max(8, int(round(ph * h * rel)))
        if tw >= w or th >= h:
            continue
        img = Image.fromarray(np.clip(template, 0, 255).astype("uint8"), mode="L")
        tres = np.asarray(img.resize((tw, th), Image.BILINEAR)).astype(float)
        tmean, tstd = float(tres.mean()), float(tres.std())
        if tstd < 1.0:
            continue
        tcent = tres - tmean
        cx0 = max(0, int((pcx - 0.20) * w))
        cx1 = min(w - tw, int((pcx + 0.20) * w))
        cy0 = max(0, int((pcy - 0.20) * h))
        cy1 = min(h - th, int((pcy + 0.20) * h))
        for y in range(cy0, cy1 + 1, 4):
            for x in range(cx0, cx1 + 1, 4):
                patch = cur[y:y + th, x:x + tw]
                pstd = float(patch.std())
                if pstd < 1.0:
                    continue
                score = float(((tcent) * (patch - patch.mean())).mean()
                              / (tstd * pstd))
                if score < -1.0:
                    score = -1.0
                elif score > 1.0:
                    score = 1.0
                cand_cx, cand_cy = (x + tw / 2.0) / w, (y + th / 2.0) / h
                if best is None or score > best[0]:
                    if best is not None:
                        bx, by = best[2], best[3]
                        if abs(cand_cx - bx) > tw / (2.0 * w) or abs(cand_cy - by) > th / (2.0 * h):
                            second = max(second, best[0])
                        # Neighbouring peak: keep old second, do not count it.
                    best = (score, [x / w, y / h, (x + tw) / w, (y + th) / h],
                            cand_cx, cand_cy)
                else:
                    if abs(cand_cx - best[2]) > tw / (2.0 * w) or abs(cand_cy - best[3]) > th / (2.0 * h):
                        second = max(second, score)
    if best is None:
        return list(proposed_box), 0.0, 0.0, False
    score, box, bcx, bcy = best
    margin = score - second
    centre_far = max(abs(bcx - pcx), abs(bcy - pcy)) > 0.25
    if score < REFIT_MIN_SCORE or margin < REFIT_MIN_MARGIN or centre_far:
        return list(proposed_box), score, margin, False
    reshaped = any(abs(a - b) > 0.02 for a, b in zip(box, proposed_box))
    return box, score, margin, reshaped


def build_proposal(zones, objects, dx_frac, dy_frac, peak,
                   residual_shifted, residual_unshifted,
                   frame_at, scale=1.0, ref_gray=None,
                   cur_gray=None, spike_boxes=None):
    """Proposed shifted/scaled zones/boxes, or None when
    everything would lose >50% off-frame (refuse, don't
    propose a sliver). ``objects`` are full cage-object
    dicts; only id/name/box are carried into the proposal.
    Zones follow the global transform only (zones are
    places, not things). Cage boxes additionally get a
    bounded template re-fit when ref/cur frames are given:
    a re-fit box is marked "reshaped" and is still only a
    dashed proposal for owner Confirm — never silent.
    """
    new_zones, flagged, reshaped_names = [], [], []
    for zone in zones:
        shifted, lost = transform_zone(zone, dx_frac, dy_frac, scale)
        new_zones.append(shifted)
        if lost > OFF_FRAME_FLAG:
            flagged.append(str(zone.get("name", "")))
    new_boxes = []
    for obj in objects:
        try:
            box = [float(v) for v in obj["box"]]
        except (KeyError, TypeError, ValueError):
            continue
        shifted, lost = transform_box(box, dx_frac, dy_frac, scale)
        reshaped = False
        refit_score = 0.0
        if ref_gray is not None and cur_gray is not None:
            fitted, score, _margin, reshaped = refit_box(
                ref_gray, cur_gray, box, shifted, spike_boxes)
            if reshaped:
                shifted = fitted
                refit_score = score
                reshaped_names.append(str(obj.get("name", "")))
        new_boxes.append({"id": str(obj.get("id", "")),
                          "name": str(obj.get("name", "")),
                          "box": shifted,
                          "flagged": lost > OFF_FRAME_FLAG,
                          "reshaped": reshaped,
                          "refit_score": refit_score})
        if lost > OFF_FRAME_FLAG:
            flagged.append(str(obj.get("name", "")))
    total = len(new_zones) + len(new_boxes)
    if total and len(flagged) >= total:
        return None
    return {"dx_frac": dx_frac, "dy_frac": dy_frac,
            "peak": peak, "residual_shifted": residual_shifted,
            "residual_unshifted": residual_unshifted,
            "frame_at": frame_at, "zones": new_zones,
            "boxes": new_boxes, "flagged": flagged,
            "scale": scale, "reshaped": reshaped_names}
