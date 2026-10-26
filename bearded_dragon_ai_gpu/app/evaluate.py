"""ONNX evaluation on a held-out test split (Learn on its own).

Two layers, deliberately separated:

- ``compute_metrics`` is pure: predictions + ground truth in,
  the fixed metric spec out. No model, no files, no network —
  so the kernel script (``kaggle_train.py``, which cannot
  import anything from ``app/``) carries an intentional copy
  of exactly this algorithm, and the golden test in
  ``tests/test_kaggle_cycle.py`` fails if the two copies drift.
- ``evaluate_onnx`` is the HA-side runner: it loads an ONNX
  model through the add-on's own detector (same preprocessing,
  same NMS, same confidence threshold as production) and
  feeds its detections into ``compute_metrics``.

Metric spec (shared with the kernel, part of the gate's
contract — changing it changes what PASS means):
- Boxes are normalized (x1, y1, x2, y2). A prediction matches
  a ground-truth box of the same class iff IoU >= threshold,
  greedy by confidence, one prediction per ground-truth box.
- Per class: precision, recall, AP50, AP50-95 (101-point
  interpolation, mean over IoU 0.50..0.95 step 0.05).
- Overall mAP50 / mAP50-95 are means over classes that have
  at least one ground-truth instance in the split. A class
  with zero instances reports precision/recall None (never
  omitted) — the gate treats that as a refusal, deliberately:
  a missing class must surface as a readable gate reason,
  not a quiet pass.
- Deterministic subsample cap: if the split has more than
  ``cap`` images, every k-th sorted stem is evaluated and
  the subsample rule is recorded in the result, so the
  kernel (which evaluates the same packaged split) applies
  the identical subsample.
"""

from __future__ import annotations

import math
import os

DEFAULT_CONFIDENCE = 0.45
DEFAULT_IMGSZ = 640
DEFAULT_CAP = 200


def iou(a: tuple[float, float, float, float],
        b: tuple[float, float, float, float]) -> float:
    """Intersection over union of two normalized boxes."""
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _ap_at_threshold(preds: list[tuple[float, tuple[float, float, float, float]]],
                     gts: list[tuple[float, float, float, float]],
                     iou_threshold: float) -> tuple[float, float, float]:
    """(AP, precision, recall) for one class at one IoU threshold."""
    total_gt = len(gts)
    if total_gt == 0:
        return 0.0, None, None
    matched = [False] * total_gt
    tp = fp = 0
    precisions: list[float] = []
    recalls: list[float] = []
    for _conf, box in sorted(preds, key=lambda p: -p[0]):
        best, best_iou = -1, 0.0
        for i, gt in enumerate(gts):
            if matched[i]:
                continue
            v = iou(box, gt)
            if v >= iou_threshold and v > best_iou:
                best, best_iou = i, v
        if best >= 0:
            matched[best] = True
            tp += 1
        else:
            fp += 1
        precisions.append(tp / (tp + fp))
        recalls.append(tp / total_gt)
    # 101-point interpolation.
    ap = 0.0
    for r in range(0, 101):
        level = r / 100.0
        p = max([precisions[i] for i, rec in enumerate(recalls)
                 if rec >= level], default=0.0)
        ap += p / 101.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / total_gt
    return ap, precision, recall


def compute_metrics(predictions: dict, ground_truths: dict,
                    class_names: list[str],
                    confidence_threshold: float = DEFAULT_CONFIDENCE,
                    imgsz: int = DEFAULT_IMGSZ) -> dict:
    """Fixed-spec metrics from per-image predictions + ground truth.

    predictions: {image_id: [(cls, conf, (x1, y1, x2, y2)), ...]}
    ground_truths: {image_id: [(cls, (x1, y1, x2, y2)), ...]}
    Predictions below the confidence threshold are ignored —
    exactly as production detection ignores them.
    """
    per_class: dict = {}
    map50s: list[float] = []
    map50_95s: list[float] = []
    for cls in class_names:
        gts: list[tuple[float, float, float, float]] = []
        preds: list[tuple[float, tuple[float, float, float, float]]] = []
        images_with_cls = 0
        for image_id, boxes in ground_truths.items():
            cls_boxes = [b for c, b in boxes if c == cls]
            if cls_boxes:
                images_with_cls += 1
            gts.extend(cls_boxes)
        for image_id, boxes in predictions.items():
            for c, conf, box in boxes:
                if c == cls and conf >= confidence_threshold:
                    preds.append((conf, box))
        ap50, precision, recall = _ap_at_threshold(preds, gts, 0.5)
        ap50_95 = 0.0
        for step in range(0, 10):
            thr = 0.5 + step * 0.05
            ap, _, _ = _ap_at_threshold(preds, gts, thr)
            ap50_95 += ap / 10.0
        if gts:
            map50s.append(ap50)
            map50_95s.append(ap50_95)
        per_class[cls] = {
            "precision": precision,
            "recall": recall,
            "map50": ap50 if gts else None,
            "map50_95": ap50_95 if gts else None,
            "images": images_with_cls,
            "instances": len(gts),
        }
    return {
        "test_map50": (sum(map50s) / len(map50s)) if map50s else 0.0,
        "test_map50_95": (sum(map50_95s) / len(map50_95s)) if map50_95s else 0.0,
        "per_class": per_class,
        "confidence_threshold": confidence_threshold,
        "imgsz": imgsz,
        "test_images": len(ground_truths),
    }


def _read_yolo_labels(path: str) -> list[tuple[str, tuple[float, float, float, float]]]:
    """YOLO label file -> [(class_index_as_str, box), ...].

    Class indices are resolved by the caller against class_names;
    this helper only parses numbers and clips to [0, 1].
    """
    out = []
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return out
    for line in lines:
        parts = line.split()
        if len(parts) != 5:
            continue
        try:
            cls_i = int(parts[0])
            cx, cy, w, h = (float(p) for p in parts[1:])
        except ValueError:
            continue
        x1 = min(max(cx - w / 2.0, 0.0), 1.0)
        y1 = min(max(cy - h / 2.0, 0.0), 1.0)
        x2 = min(max(cx + w / 2.0, 0.0), 1.0)
        y2 = min(max(cy + h / 2.0, 0.0), 1.0)
        out.append((cls_i, (x1, y1, x2, y2)))
    return out


def _subsample_stems(stems: list[str], cap: int) -> tuple[list[str], bool]:
    """Deterministic subsample: sorted stems, every k-th."""
    if cap <= 0 or len(stems) <= cap:
        return stems, False
    k = math.ceil(len(stems) / cap)
    return stems[::k], True


def evaluate_onnx(model_path: str, images_dir: str, labels_dir: str,
                  class_names: list[str],
                  confidence_threshold: float = DEFAULT_CONFIDENCE,
                  imgsz: int = DEFAULT_IMGSZ, cap: int = DEFAULT_CAP,
                  detector=None) -> dict:
    """Evaluate an ONNX model over a YOLO test split.

    ``detector`` is injectable (an object with ``detect(frame)``
    returning objects with ``label``/``confidence``/``x1``/``y1``/
    ``x2``/``y2``) so tests run without onnxruntime; None builds
    the add-on's real OnnxDetector (which raises
    DetectorUnavailable without onnxruntime — that is a load
    failure, never a silent fallback).
    """
    if detector is None:
        from detector import OnnxDetector
        detector = OnnxDetector(
            model_path, confidence_threshold=confidence_threshold,
            class_names=tuple(class_names))
    import numpy as _np
    from PIL import Image

    stems: list[str] = []
    for name in sorted(os.listdir(images_dir)):
        if name.lower().endswith((".jpg", ".jpeg", ".png")):
            stems.append(os.path.splitext(name)[0])
    stems, subsampled = _subsample_stems(stems, cap)
    predictions: dict = {}
    ground_truths: dict = {}
    for stem in stems:
        img_path = None
        for ext in (".jpg", ".jpeg", ".png"):
            candidate = os.path.join(images_dir, stem + ext)
            if os.path.isfile(candidate):
                img_path = candidate
                break
        if img_path is None:
            continue
        with Image.open(img_path) as img:
            frame = _np.asarray(img.convert("RGB"))
        dets = detector.detect(frame)
        preds = []
        for d in dets:
            label = getattr(d, "label", None)
            if label is None and isinstance(d, dict):
                label = d.get("label")
            conf = getattr(d, "confidence", None)
            if conf is None and isinstance(d, dict):
                conf = d.get("confidence")
            box = tuple(float(getattr(d, k)) for k in ("x1", "y1", "x2", "y2")) \
                if not isinstance(d, dict) else tuple(
                    float(d[k]) for k in ("x1", "y1", "x2", "y2"))
            preds.append((label, float(conf), box))
        predictions[stem] = preds
        gts = []
        for cls_i, box in _read_yolo_labels(
                os.path.join(labels_dir, stem + ".txt")):
            if 0 <= cls_i < len(class_names):
                gts.append((class_names[cls_i], box))
        ground_truths[stem] = gts
    result = compute_metrics(predictions, ground_truths, class_names,
                             confidence_threshold=confidence_threshold,
                             imgsz=imgsz)
    result["evaluated_images"] = len(predictions)
    result["subsampled"] = subsampled
    return result
