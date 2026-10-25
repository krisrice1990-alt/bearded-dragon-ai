"""Kaggle kernel script for Learn on its own (in-app retrain).

Ships INSIDE the add-on image (``bearded_dragon_ai/app/``) and
is copied verbatim into the temp kernel dir at push time —
``training/`` is never in the image, so this file imports
NOTHING from ``app/``. In particular the metric code below
is an intentional copy of ``app/evaluate.py``'s
``compute_metrics``; the golden test in
``tests/test_kaggle_cycle.py`` imports both and fails if
they drift, because the gate compares the kernel's ONNX
numbers against the add-on's ONNX numbers on the same split.

Config comes from env vars (same names as the PC notebook's
CFG): EPOCHS (100), IMGSZ (640), BATCH (16), RUN_NAME,
DATASET_ROOT (default: auto-find under /kaggle/input),
WORKING_DIR (default: cwd, which on Kaggle is
/kaggle/working). Outputs in the working dir: ``best.onnx``
+ ``best.pt`` + extended ``run_summary.json`` (v2 — the
gate's contract: per-class precision/recall + onnx_eval).

Behaviour that matters, stated plainly:
- Trains from base weights (``yolov8n.pt``, bundled in the
  dataset if present, else downloaded) — never from the
  previous best. Cumulative data makes that the simple
  correct choice for v1.
- Fails fast if no CUDA is available on a Kaggle run —
  burning hours on CPU is not a fallback, it is a failure.
- Records the dataset's data.yaml hash + image counts in
  the summary, so the cycle can prove the kernel trained
  on the intended staged data (kernel metadata has no
  dataset-version field, and kernels push takes no env vars,
  so no version number can be passed in from outside).
- Importing this module runs NOTHING (``main()`` only under
  ``__main__``) so tests can import its metric code locally.
"""

from __future__ import annotations

import glob
import hashlib
import json
import math
import os
import sys


def iou(a, b):
    x1 = max(a[0], b[0])
    y1 = max(a[1], b[1])
    x2 = min(a[2], b[2])
    y2 = min(a[3], b[3])
    inter = max(0.0, x2 - x1) * max(0.0, y2 - y1)
    area_a = max(0.0, a[2] - a[0]) * max(0.0, a[3] - a[1])
    area_b = max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])
    union = area_a + area_b - inter
    return inter / union if union > 0 else 0.0


def _ap_at_threshold(preds, gts, iou_threshold):
    total_gt = len(gts)
    if total_gt == 0:
        return 0.0, None, None
    matched = [False] * total_gt
    tp = fp = 0
    precisions = []
    recalls = []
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
    ap = 0.0
    for r in range(0, 101):
        level = r / 100.0
        p = max([precisions[i] for i, rec in enumerate(recalls)
                 if rec >= level], default=0.0)
        ap += p / 101.0
    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / total_gt
    return ap, precision, recall


def compute_metrics(predictions, ground_truths, class_names,
                    confidence_threshold=0.45, imgsz=640):
    """Identical spec to app/evaluate.py:compute_metrics."""
    per_class = {}
    map50s = []
    map50_95s = []
    for cls in class_names:
        gts = []
        preds = []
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


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def find_dataset(root=None):
    """Locate data.yaml: explicit DATASET_ROOT, else the single
    /kaggle/input/**/data.yaml hit (shortest path wins)."""
    if root:
        candidate = os.path.join(root, "data.yaml")
        if os.path.isfile(candidate):
            return os.path.dirname(candidate)
        raise FileNotFoundError(f"data.yaml not found under {root}")
    hits = sorted(glob.glob("/kaggle/input/**/data.yaml", recursive=True))
    if len(hits) != 1:
        raise FileNotFoundError(
            f"expected exactly one attached dataset, found {len(hits)}")
    return os.path.dirname(hits[0])


def _count_images(split_dir):
    if not os.path.isdir(split_dir):
        return 0
    return sum(1 for n in os.listdir(split_dir)
               if n.lower().endswith((".jpg", ".jpeg", ".png")))


def main() -> int:
    epochs = int(os.environ.get("EPOCHS", "100"))
    imgsz = int(os.environ.get("IMGSZ", "640"))
    batch = int(os.environ.get("BATCH", "16"))
    run_name = os.environ.get("RUN_NAME", "animal-detector-train")
    dataset_dir = find_dataset(os.environ.get("DATASET_ROOT") or None)
    working = os.environ.get("WORKING_DIR", os.getcwd())
    os.makedirs(working, exist_ok=True)

    import torch
    if os.environ.get("KAGGLE_KERNEL_RUN_TYPE") and not torch.cuda.is_available():
        print("no CUDA on this Kaggle run — failing fast, not "
              "burning hours on CPU", file=sys.stderr)
        return 2

    from ultralytics import YOLO

    data_yaml = os.path.join(dataset_dir, "data.yaml")
    with open(data_yaml, encoding="utf-8") as fh:
        yaml_text = fh.read()
    names = []
    in_names = False
    for line in yaml_text.splitlines():
        if line.startswith("names:"):
            in_names = True
            continue
        if in_names:
            stripped = line.strip()
            if stripped and ":" in stripped:
                names.append(stripped.split(":", 1)[1].strip())
            elif stripped == "":
                continue
            else:
                break
    if not names:
        print("no class names parsed from data.yaml", file=sys.stderr)
        return 2

    bundled = glob.glob(os.path.join(dataset_dir, "**", "yolov8n.pt"),
                        recursive=True)
    base = bundled[0] if bundled else "yolov8n.pt"
    base_source = "bundled" if bundled else "downloaded"

    model = YOLO(base)
    model.train(data=data_yaml, epochs=epochs, imgsz=imgsz, batch=batch,
                project=working, name=run_name, exist_ok=True, seed=0,
                deterministic=True, device=0 if torch.cuda.is_available() else "cpu")
    run_dir = os.path.join(working, run_name)
    best_pt = os.path.join(run_dir, "weights", "best.pt")
    if not os.path.isfile(best_pt):
        print("training produced no best.pt", file=sys.stderr)
        return 2

    # Cross-check: ultralytics val on the .pt (same as the PC path).
    val_model = YOLO(best_pt)
    val = val_model.val(data=data_yaml, split="test", imgsz=imgsz)
    per_class_pt = {}
    try:
        summary = val.summary()
        for cls_name, metrics in summary.items():
            per_class_pt[cls_name] = {
                "precision": metrics.get("Box-P"),
                "recall": metrics.get("Box-R"),
                "map50": metrics.get("mAP50"),
                "map50_95": metrics.get("mAP50-95"),
            }
    except Exception:
        per_class_pt = {}

    exported = val_model.export(format="onnx", imgsz=imgsz, simplify=True)
    best_onnx = os.path.join(working, "best.onnx")
    import shutil
    shutil.copyfile(exported, best_onnx)
    import shutil as _shutil
    _shutil.copyfile(best_pt, os.path.join(working, "best.pt"))

    # ONNX evaluation on the test split (the gate's numbers).
    import onnxruntime as ort
    from PIL import Image
    import numpy as np

    session = ort.InferenceSession(best_onnx,
                                   providers=["CUDAExecutionProvider",
                                              "CPUExecutionProvider"])
    meta = session.get_modelmeta().custom_metadata_map or {}
    if not meta.get("names"):
        print("exported ONNX carries no class-names metadata",
              file=sys.stderr)
        return 2
    inp = session.get_inputs()[0]
    in_h = int(inp.shape[2]) if isinstance(inp.shape[2], int) else imgsz
    in_w = int(inp.shape[3]) if isinstance(inp.shape[3], int) else imgsz

    test_images_dir = os.path.join(dataset_dir, "test", "images")
    test_labels_dir = os.path.join(dataset_dir, "test", "labels")
    predictions = {}
    ground_truths = {}
    test_stems = sorted(
        os.path.splitext(n)[0] for n in os.listdir(test_images_dir)
        if n.lower().endswith((".jpg", ".jpeg", ".png")))
    # Same deterministic subsample cap as app/evaluate.py
    # (sorted stems, every k-th over 200) — the gate compares
    # these numbers against the add-on's, so both sides must
    # evaluate the same stems.
    if len(test_stems) > 200:
        k = math.ceil(len(test_stems) / 200)
        test_stems = test_stems[::k]
    for stem in test_stems:
        name = None
        for ext in (".jpg", ".jpeg", ".png"):
            candidate = os.path.join(test_images_dir, stem + ext)
            if os.path.isfile(candidate):
                name = candidate
                break
        if name is None:
            continue
        with Image.open(name) as img:
            arr = np.asarray(img.convert("RGB"))
        h0, w0 = arr.shape[:2]
        scale = min(in_w / w0, in_h / h0)
        nw, nh = int(w0 * scale), int(h0 * scale)
        pad_x, pad_y = (in_w - nw) // 2, (in_h - nh) // 2
        resized = np.asarray(Image.fromarray(arr).resize((nw, nh)))
        canvas = np.zeros((in_h, in_w, 3), dtype=np.uint8)
        canvas[pad_y:pad_y + nh, pad_x:pad_x + nw] = resized
        blob = canvas.transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        out = session.run(None, {inp.name: blob})[0]
        preds = np.squeeze(out).T
        dets = []
        for row in preds:
            scores = row[4:]
            cls_i = int(np.argmax(scores))
            conf = float(scores[cls_i])
            if conf < 0.45:
                continue
            cx, cy, w, h = (float(v) for v in row[:4])
            x1 = (cx - w / 2.0 - pad_x) / scale / w0
            y1 = (cy - h / 2.0 - pad_y) / scale / h0
            x2 = (cx + w / 2.0 - pad_x) / scale / w0
            y2 = (cy + h / 2.0 - pad_y) / scale / h0
            dets.append((names[cls_i] if cls_i < len(names) else f"class_{cls_i}",
                         conf, (x1, y1, x2, y2)))
        predictions[stem] = dets
        gts = []
        label_path = os.path.join(test_labels_dir, stem + ".txt")
        if os.path.isfile(label_path):
            with open(label_path, encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) != 5:
                        continue
                    ci = int(parts[0])
                    cx, cy, w, h = (float(p) for p in parts[1:])
                    gts.append((names[ci] if ci < len(names) else f"class_{ci}",
                                (cx - w / 2.0, cy - h / 2.0,
                                 cx + w / 2.0, cy + h / 2.0)))
        ground_truths[stem] = gts
    onnx_eval = compute_metrics(predictions, ground_truths, names,
                                confidence_threshold=0.45, imgsz=imgsz)

    summary = {
        "classes": names,
        "test_map50": onnx_eval["test_map50"],
        "test_map50_95": onnx_eval["test_map50_95"],
        "onnx_file": "best.onnx",
        "onnx_sha256": _sha256(best_onnx),
        "onnx_bytes": os.path.getsize(best_onnx),
        "epochs": epochs,
        "imgsz": imgsz,
        "batch": batch,
        "per_class": per_class_pt,
        "onnx_eval": onnx_eval,
        "dataset": {
            "data_yaml_sha256": _sha256(data_yaml),
            "train_images": _count_images(os.path.join(dataset_dir, "train", "images")),
            "valid_images": _count_images(os.path.join(dataset_dir, "valid", "images")),
            "test_images": _count_images(test_images_dir),
        },
        "kernel": {"run_name": run_name},
        "base_weights": base_source,
    }
    with open(os.path.join(working, "run_summary.json"), "w",
              encoding="utf-8") as fh:
        json.dump(summary, fh, indent=2)
    print(f"kernel done: {run_name} -> best.onnx + run_summary.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
