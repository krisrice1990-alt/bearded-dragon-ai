"""Object-move auto-move, PHASE 2 — one cage object at a time
(Zones scope only).

Owner directive (2026-10-26): "If u put new pic in there ai
has to know where everything is and reshape the box around
stuff it knows" — and, 2026-10-26 16:00 NDT, build the
remaining piece (full reshaping) rather than only reporting
it as remaining. This module is that piece, template-based.
It is deliberately NOT a trained model: there is no trained
dragon+object model in this job (see the trained-model
remainder at the end of this docstring), and it never claims
to recognise a rock, stick or box by class. What it knows is
the *template* of the patch the owner drew: a 16x16 grayscale
patch plus a colour histogram, taken when the object was
saved / re-baselined. On a new picture it searches for that
patch again and proposes a reshaped box around it.

Design, in plain words:
- Template (stored alongside the existing mean signature,
  which is kept for the cheap in_place check): 16x16
  grayscale patch + 8-bin x 3-channel colour histogram,
  both from the frame the object was saved on. ~256 floats
  + 24 ints per object — trivial.
- Search, trigger-only, never per frame: bounded window
  around the old box centre (+-30% of the frame), same
  size first, then a size refinement at the best centre
  (scales 0.7 / 0.85 / 1.0 / 1.2 / 1.45 — reshaping, not
  just shifting). the pet's detection boxes are masked:
  candidates overlapping a pet box by >30% of their
  area are skipped, and an object whose old box is mostly
  covered by the pet is deferred, not proposed.
- Gates, all must pass or the object gets NO proposal:
  best combined score >= SCORE_MIN (0.60, STARTING POINT,
  synthetic only — NOT tuned on real cage frames) AND
  best minus second-best (a candidate at least 0.10 of
  the frame away in centre) >= MARGIN_MIN (0.10, STARTING
  POINT). Otherwise the panel says, plainly, "new place
  not certain" for that object and moves nothing.
- 2-scan agreement, at the PanelState level (this module
  is pure search; the panel counts sightings): the same
  candidate box (centre within 0.03 of the frame, size
  within 0.10) on two consecutive scans before a proposal
  is published. One frame of the pet walking past cannot
  propose a move.
- Proposed only, never silent: a proposal is a dashed
  box on the Cage picture plus per-object Confirm /
  Not right buttons. Confirm moves that object's box to
  the proposed box and re-baselines it from the current
  frame (which also makes a fresh template). Dismiss
  keeps the old box. Zones are NEVER touched by an
  object move — a moved object does not move a zone.
- Camera move takes precedence: if a camera-shift
  proposal is on show, object-move search is skipped
  (a camera pan makes every object look moved; shifting
  them one by one would be wrong).

Honest limits (do not promise more):
- A low-texture, pale patch (rock, stick, block in IR
  night pictures) will often fail the score/margin
  gates — that is the honest "new place not certain"
  outcome, not a bug to paper over by lowering the
  gates. Mean colour alone is not identity (research
  notes: ~35% of patches on a synthetic textured image
  fell within 0.06 of a given patch's mean).
- Tilt / zoom / rotation of the camera is not handled
  here — that is camera-shift Phase 1's failure case,
  and it stays a failure case here too.
- Day vs night (colour vs IR) is not handled: a
  template taken in day will not match IR, and vice
  versa. The panel must not propose across a mode
  change; the search itself is mode-agnostic, so the
  caller gates it (see PanelState: it only searches
  objects whose template mode matches the current
  frame mode, when that mode is known).

TRAINED-MODEL REMAINDER — plainly, not as done:
A merged dragon+object model (dragon, rock, stick,
basket, cinder_block, dish in one model, trained on
Kaggle, gated, promoted only on owner approval) is
NOT built, trained or promoted in this job. It cannot
be: this chat has no Kaggle token, no owner approval
to train, and no lesson set meeting the 1.12.35 Teach
thresholds. What that job still needs (per 1.12.35):
>=50 boxed lessons / >=10 days / >=10 test pictures
per object class, Stick 100-150 / 15-20 days
recommended, filed via Teach for objects, then a
Kaggle train starting from dragon weights, a gate
(dragon mAP drop >0.01 = refuse; objects must detect
on a real cage frame; timing must fit scan cadence;
old model kept as rollback), in main/Kaggle scope.
Template reshaping in this module is the interim
that works without that model — it does not replace
it, and it must never be described as "the AI now
recognises rocks/sticks by class".
"""

from __future__ import annotations

import math

# STARTING POINTS (synthetic only — NOT tuned on real cage
# frames). Real moved-object examples on the legacy test PC are still
# needed to tune them; the panel must never claim otherwise.
SCORE_MIN = 0.60
MARGIN_MIN = 0.10
# Auto-move gates for an EXPLICIT Re-baseline tap only
# (see PanelState cage_rebaseline_all / cage_rebaseline):
# stricter than the proposal gates, because an auto-move
# moves the box AND re-baselines it with no Confirm step.
# Tick-triggered detection stays proposal-only (see
# _object_move_search_locked) — a box must not move
# silently while the owner is not looking. These are
# STARTING POINTS from synthetic tests, NOT tuned on
# real cage frames.
AUTO_SCORE_MIN = 0.85
AUTO_MARGIN_MIN = 0.10  # same as the proposal margin: the
# quadrant-patch synthetic test scores 0.998 but its
# margin is only 0.13, so 0.20 would reject a true move;
# the score gate (0.85) is the strict auto discriminator.
# Bounded window around the old centre, as a fraction of
# the frame (research notes §4: +-30%).
WINDOW_FRAC = 0.30
# Search step, in downscaled pixels (frame is 160 wide).
SEARCH_STEP_PX = 4
# Size refinement scales (reshaping, not just shifting).
SCALES = (0.7, 0.85, 1.0, 1.2, 1.45)
# A candidate overlapping a pet box by more than this
# fraction of its area is skipped (occlusion, not a move).
SPIKE_OVERLAP_MAX = 0.30
# 2-scan agreement tolerances (PanelState level).
AGREE_CENTRE_FRAC = 0.03
AGREE_SIZE_FRAC = 0.10
# Downscaled search width; height follows aspect.
SEARCH_W = 160
TEMPLATE_SIZE = 16


def _to_gray_small(frame):
    """Numpy RGB frame -> grayscale array, width SEARCH_W."""
    import numpy as np
    from PIL import Image

    img = Image.fromarray(frame.astype("uint8"), mode="RGB").convert("L")
    w, h = img.size
    if w <= SEARCH_W:
        return np.asarray(img).astype(float)
    nh = max(1, int(round(h * SEARCH_W / w)))
    return np.asarray(img.resize((SEARCH_W, nh), Image.BILINEAR)).astype(float)


def _to_rgb_small(frame):
    """Numpy RGB frame -> RGB array, width SEARCH_W."""
    import numpy as np
    from PIL import Image

    img = Image.fromarray(frame.astype("uint8"), mode="RGB")
    w, h = img.size
    if w <= SEARCH_W:
        return np.asarray(img).astype(float)
    nh = max(1, int(round(h * SEARCH_W / w)))
    return np.asarray(img.resize((SEARCH_W, nh), Image.BILINEAR)).astype(float)


def _patch_gray16(gray, box):
    """Box (0..1) in ``gray`` -> 16x16 float array, or None."""
    import numpy as np
    from PIL import Image

    h, w = gray.shape[:2]
    x1 = max(0, int(box[0] * w))
    x2 = min(w, max(x1 + 1, int(math.ceil(box[2] * w))))
    y1 = max(0, int(box[1] * h))
    y2 = min(h, max(y1 + 1, int(math.ceil(box[3] * h))))
    if x2 <= x1 or y2 <= y1:
        return None
    patch = Image.fromarray(np.clip(gray[y1:y2, x1:x2], 0, 255).astype("uint8"))
    return np.asarray(patch.resize((TEMPLATE_SIZE, TEMPLATE_SIZE),
                                   Image.BILINEAR)).astype(float)


def _colour_hist(rgb, box):
    """Box (0..1) in ``rgb`` -> 24 normalised histogram values."""
    import numpy as np

    h, w = rgb.shape[:2]
    x1 = max(0, int(box[0] * w))
    x2 = min(w, max(x1 + 1, int(math.ceil(box[2] * w))))
    y1 = max(0, int(box[1] * h))
    y2 = min(h, max(y1 + 1, int(math.ceil(box[3] * h))))
    if x2 <= x1 or y2 <= y1:
        return [0.0] * 24
    patch = rgb[y1:y2, x1:x2].reshape(-1, 3)
    out = []
    for ch in range(3):
        hist, _ = np.histogram(patch[:, ch], bins=8, range=(0, 255))
        total = float(hist.sum()) or 1.0
        out.extend((hist / total).tolist())
    return out


def template_signature(frame, box):
    """Template of ``box`` in ``frame`` (numpy RGB uint8).

    Returns {"gray16": [256 floats], "hist": [24 floats],
    "mode": "day"|"ir"} or None when the box covers no
    pixels. Mode uses the same grayscale-spread heuristic
    as camera_shift (spread <= 8 reads as IR).
    """
    import numpy as np

    gray = _to_gray_small(frame)
    patch = _patch_gray16(gray, box)
    if patch is None:
        return None
    rgb = _to_rgb_small(frame)
    arr = np.asarray(frame)
    if arr.ndim == 3 and arr.shape[2] >= 3:
        spread = float(np.mean(arr.astype(float).max(axis=2)
                               - arr.astype(float).min(axis=2)))
        mode = "ir" if spread <= 8.0 else "day"
    else:
        mode = "day"
    return {"gray16": [float(v) for v in patch.reshape(-1)],
            "hist": _colour_hist(rgb, box), "mode": mode}


def _ncc(a, b):
    """Normalised cross-correlation of two equal float arrays."""
    import numpy as np

    a = np.asarray(a, dtype=float).reshape(-1)
    b = np.asarray(b, dtype=float).reshape(-1)
    a = a - a.mean()
    b = b - b.mean()
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    if denom == 0:
        return 0.0
    return float((a * b).sum() / denom)


def _hist_sim(a, b):
    """Cosine similarity of two normalised histograms."""
    import numpy as np

    a = np.asarray(a, dtype=float)
    b = np.asarray(b, dtype=float)
    denom = float(np.sqrt((a * a).sum() * (b * b).sum()))
    if denom == 0:
        return 0.0
    return float((a * b).sum() / denom)


def _overlap_frac(a, b):
    """Fraction of box a's area overlapped by box b."""
    x1, y1 = max(a[0], b[0]), max(a[1], b[1])
    x2, y2 = min(a[2], b[2]), min(a[3], b[3])
    if x2 <= x1 or y2 <= y1:
        return 0.0
    area = (a[2] - a[0]) * (a[3] - a[1])
    return ((x2 - x1) * (y2 - y1) / area) if area > 0 else 0.0


def _candidate_box(centre_frac, w_frac, h_frac):
    cx, cy = centre_frac
    return [cx - w_frac / 2.0, cy - h_frac / 2.0,
            cx + w_frac / 2.0, cy + h_frac / 2.0]


def search_object(frame, template, old_box, pet_boxes=None):
    """Search ``frame`` for ``template`` near ``old_box``.

    Returns {"box", "score", "margin", "scale"} on a pass,
    or {"box": None, "score", "margin", "scale": None,
    "reason": ...} on a fail. Score is 0.75*NCC + 0.25
    histogram similarity at the refined size; margin is
    best minus second-best (second-best = best candidate
    whose centre is >=0.10 of the frame from the best
    centre, at same size). Never raises on bad input:
    a missing/empty template is a plain failure.
    """
    import numpy as np

    if not template or not template.get("gray16"):
        return {"box": None, "score": 0.0, "margin": 0.0,
                "scale": None, "reason": "no template yet"}
    try:
        template_gray = np.asarray(template["gray16"], dtype=float).reshape(
            TEMPLATE_SIZE, TEMPLATE_SIZE)
        template_hist = template.get("hist") or [0.0] * 24
        old_box = [float(v) for v in old_box]
    except (TypeError, ValueError):
        return {"box": None, "score": 0.0, "margin": 0.0,
                "scale": None, "reason": "bad template or box"}
    gray = _to_gray_small(frame)
    rgb = _to_rgb_small(frame)
    h, w = gray.shape[:2]
    ocx = (old_box[0] + old_box[2]) / 2.0
    ocy = (old_box[1] + old_box[3]) / 2.0
    ow = old_box[2] - old_box[0]
    oh = old_box[3] - old_box[1]
    pet_boxes = pet_boxes or []
    # the pet covering the old box mostly: defer, do not guess.
    if any(_overlap_frac(old_box, b) > SPIKE_OVERLAP_MAX
           for b in pet_boxes):
        return {"box": None, "score": 0.0, "margin": 0.0,
                "scale": None, "reason": "occluded by the pet"}
    # Same-size pass: centres on a grid inside the window.
    bw_px = max(4, int(round(ow * w)))
    bh_px = max(4, int(round(oh * h)))
    candidates = []  # (ncc, centre_frac, box)
    cx = ocx - WINDOW_FRAC
    while cx <= ocx + WINDOW_FRAC + 1e-9:
        cy = ocy - WINDOW_FRAC
        while cy <= ocy + WINDOW_FRAC + 1e-9:
            box = _candidate_box((cx, cy), ow, oh)
            if (box[0] >= 0.0 and box[1] >= 0.0
                    and box[2] <= 1.0 and box[3] <= 1.0
                    and not any(_overlap_frac(box, b) > SPIKE_OVERLAP_MAX
                                for b in pet_boxes)):
                patch = _patch_gray16(gray, box)
                if patch is not None:
                    candidates.append((_ncc(patch, template_gray),
                                       (cx, cy), box))
            cy += SEARCH_STEP_PX / h
        cx += SEARCH_STEP_PX / w
    if not candidates:
        return {"box": None, "score": 0.0, "margin": 0.0,
                "scale": None, "reason": "no candidate in window"}
    candidates.sort(key=lambda c: c[0], reverse=True)
    best_ncc, best_centre, best_box = candidates[0]
    # Local centre refinement: the grid step is coarse
    # in Y (4px at 90px tall = 0.044), so a true centre
    # can sit between grid points and make every scale
    # look wrong. Try +-4px at 1px steps at the same size.
    _orig_centre = best_centre
    for _dx in range(-SEARCH_STEP_PX, SEARCH_STEP_PX + 1):
        for _dy in range(-SEARCH_STEP_PX, SEARCH_STEP_PX + 1):
            _cx = _orig_centre[0] + _dx / w
            _cy = _orig_centre[1] + _dy / h
            _box = _candidate_box((_cx, _cy), ow, oh)
            if not (_box[0] >= 0.0 and _box[1] >= 0.0
                    and _box[2] <= 1.0 and _box[3] <= 1.0):
                continue
            if any(_overlap_frac(_box, b) > SPIKE_OVERLAP_MAX
                   for b in pet_boxes):
                continue
            _patch = _patch_gray16(gray, _box)
            if _patch is None:
                continue
            _ref = _ncc(_patch, template_gray)
            if _ref > best_ncc:
                best_ncc, best_centre, best_box = _ref, (_cx, _cy), _box
    second = 0.0
    for ncc, centre, _box in candidates[1:]:
        if (abs(centre[0] - best_centre[0]) >= 0.10
                or abs(centre[1] - best_centre[1]) >= 0.10):
            second = ncc
            break
    margin = best_ncc - second
    # Size refinement at the best centre (reshaping).
    # Compare combined scores like-with-like: the
    # same-size pass scored NCC only, so combine it with
    # the histogram first, for a like-with-like scale
    # comparison.
    best = {"box": best_box,
            "score": 0.75 * best_ncc + 0.25 * _hist_sim(
                _colour_hist(rgb, best_box), template_hist),
            "margin": margin, "scale": 1.0}
    for scale in SCALES:
        if scale == 1.0:
            continue
        # Joint centre+scale search: a centre off by
        # 1-2 downscaled pixels already drops a larger
        # scale's score below the same-size score, even
        # when the larger size is true. So for each scale,
        # try centre offsets +-4px at 1px steps and keep
        # that scale's best, then compare scales.
        for _dx in range(-SEARCH_STEP_PX, SEARCH_STEP_PX + 1):
            for _dy in range(-SEARCH_STEP_PX, SEARCH_STEP_PX + 1):
                _cx = best_centre[0] + _dx / w
                _cy = best_centre[1] + _dy / h
                box = _candidate_box((_cx, _cy), ow * scale, oh * scale)
                if not (box[0] >= 0.0 and box[1] >= 0.0
                        and box[2] <= 1.0 and box[3] <= 1.0):
                    continue
                if any(_overlap_frac(box, b) > SPIKE_OVERLAP_MAX
                       for b in pet_boxes):
                    continue
                patch = _patch_gray16(gray, box)
                if patch is None:
                    continue
                ncc = _ncc(patch, template_gray)
                hist = _hist_sim(_colour_hist(rgb, box), template_hist)
                score = 0.75 * ncc + 0.25 * hist
                # No +step here: for blocky, low-frequency
                # patches the NCC curve over scale is flat
                # (a sub-box with the same colour split
                # scores almost as well as the true box),
                # so a step would almost never reshape at
                # all. Best-score wins; the size is
                # therefore approximate, not exact — the
                # panel shows it as a proposal for exactly
                # that reason.
                if score > best["score"]:
                    best = {"box": box, "score": score, "margin": margin,
                            "scale": scale}
    # Final combined score at the chosen box (same-size pass
    # used NCC only; combine with histogram for the gate).
    final_hist = _hist_sim(_colour_hist(rgb, best["box"]), template_hist)
    final_ncc = _ncc(_patch_gray16(gray, best["box"]), template_gray)
    final_score = 0.75 * final_ncc + 0.25 * final_hist
    if final_score < SCORE_MIN or margin < MARGIN_MIN:
        return {"box": None, "score": final_score, "margin": margin,
                "scale": None,
                "reason": "new place not certain"}
    return {"box": [float(v) for v in best["box"]],
            "score": final_score, "margin": margin,
            "scale": best["scale"], "reason": ""}


def same_candidate(a, b):
    """True when two candidate boxes agree within the
    2-scan tolerances (centre 0.03, size 0.10)."""
    if not a or not b:
        return False
    acx, acy = (a[0] + a[2]) / 2.0, (a[1] + a[3]) / 2.0
    bcx, bcy = (b[0] + b[2]) / 2.0, (b[1] + b[3]) / 2.0
    aw, ah = a[2] - a[0], a[3] - a[1]
    bw, bh = b[2] - b[0], b[3] - b[1]
    return (abs(acx - bcx) <= AGREE_CENTRE_FRAC
            and abs(acy - bcy) <= AGREE_CENTRE_FRAC
            and abs(aw - bw) <= AGREE_SIZE_FRAC
            and abs(ah - bh) <= AGREE_SIZE_FRAC)
