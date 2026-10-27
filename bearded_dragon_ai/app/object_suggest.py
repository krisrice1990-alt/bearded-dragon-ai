"""On-demand object suggester for Zones cage objects (YOLOX-Nano, COCO).

Strict contract — read this before touching the caller:
- ON-DEMAND ONLY. The model runs only when the owner taps
  "Check objects" in Zones. It is NEVER run per frame, NEVER run
  from PanelState.update() / status(), and NEVER run on a timer
  inside the panel. PanelState.object_suggest() also refuses a
  second run within 30 seconds and returns the cached result.
- SUGGESTION ONLY. It never renames, moves, deletes, or
  re-baselines a user-drawn object. It only adds a suggestion
  record next to an object the owner already drew and named.
  The owner's drawn name stays authoritative, always.
- BOWL ONLY. COCO has 80 classes, but only ``bowl`` (index 45)
  is suggested, and only as "dishes". Rocks, basket, branch and
  cinder blocks have NO COCO class — they are never suggested,
  they stay drawn-baseline only. Any other COCO class found in
  the picture is ignored, not shown.
- UNPROVEN ON A REAL CAGE FRAME. Bowl detection was tested on a
  museum-bowl studio photo and did NOT detect at >=0.30, and on
  a dog demo photo where it worked for other classes. Until the
  owner tests it on a real cage frame, every suggestion is
  labelled "Suggestion only — not confirmed" in the panel.
- DRAGON UNTOUCHED. This module never touches dragon detection,
  presence, MQTT, Learn, Teach, zones_json, activity, or the
  cage baseline file. It reads the latest panel frame and the
  owner's drawn objects, and returns suggestions. Nothing else.
- INPUT SCALE TRAP. This YOLOX ONNX export expects raw 0-255
  float input, NOT 0-1. Feeding /255 silently kills it (objectness
  max 0.0002 vs 0.9032 on the same photo at 0-255, verified
  2026-10-26). preprocess() therefore NEVER divides by 255.
  Any future change to preprocessing must re-test this.

Model: YOLOX-Nano, COCO-pretrained, Apache-2.0 (Megvii),
416x416 input, 0.91M params, 1.08 GFLOPs, shipped as
app/yolox_nano.onnx in both builds. Expected SHA-256:
c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d
Source: https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_nano.onnx
Legacy load verified on VM under onnxruntime 1.17.3 + numpy
1.26.4 (the app's legacy pins); real legacy-PC hardware test is
still owed, and on armv7 (no onnxruntime wheel) the suggester
simply reports "not available" instead of breaking the panel.
"""

from __future__ import annotations

import hashlib
import math
import os

MODEL_SHA256 = (
    "c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d"
)
MODEL_FILENAME = "yolox_nano.onnx"
INPUT_SIZE = 416
# YOLOX decode: stride -> grid size for a 416 input.
STRIDES = ((8, 52), (16, 26), (32, 13))
SCORE_THRESHOLD = 0.30
NMS_IOU = 0.45
# Only this COCO class is ever suggested, and only as dishes.
BOWL_CLASS = 45
SUGGESTED_NAME = "dishes"
# At most one suggester run per this many seconds (PanelState).
MIN_RUN_INTERVAL_S = 30.0

COCO = [
    "person", "bicycle", "car", "motorcycle", "airplane", "bus",
    "train", "truck", "boat", "traffic light", "fire hydrant",
    "stop sign", "parking meter", "bench", "bird", "cat", "dog",
    "horse", "sheep", "cow", "elephant", "bear", "zebra",
    "giraffe", "backpack", "umbrella", "handbag", "tie",
    "suitcase", "frisbee", "skis", "snowboard", "sports ball",
    "kite", "baseball bat", "baseball glove", "skateboard",
    "surfboard", "tennis racket", "bottle", "wine glass", "cup",
    "fork", "knife", "spoon", "bowl", "banana", "apple",
    "sandwich", "orange", "broccoli", "carrot", "hot dog",
    "pizza", "donut", "cake", "chair", "couch", "potted plant",
    "bed", "dining table", "toilet", "tv", "laptop", "mouse",
    "remote", "keyboard", "cell phone", "microwave", "oven",
    "toaster", "sink", "refrigerator", "book", "clock", "vase",
    "scissors", "teddy bear", "hair drier", "toothbrush",
]


def resolve_model_path(explicit: str = "") -> str:
    """First existing model path, or "" when none is installed."""
    candidates = []
    if explicit:
        candidates.append(explicit)
    here = os.path.dirname(os.path.abspath(__file__))
    candidates.append(os.path.join(here, MODEL_FILENAME))
    candidates.append(os.path.join("/share/animal_detector", MODEL_FILENAME))
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return ""


def model_sha_ok(path: str) -> bool:
    """True when the file at ``path`` matches the expected SHA."""
    try:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                h.update(chunk)
        return h.hexdigest() == MODEL_SHA256
    except OSError:
        return False


def load_session(path: str = ""):
    """Load the YOLOX session, or raise RuntimeError with a plain reason.

    onnxruntime is imported lazily, so a panel without it (armv7)
    does not break at import time — the caller reports
    "not available" instead.
    """
    resolved = resolve_model_path(path)
    if not resolved:
        raise RuntimeError(
            "Object model not installed yet — yolox_nano.onnx was not found.")
    if not model_sha_ok(resolved):
        raise RuntimeError(
            "Object model file does not match its expected SHA — not used.")
    try:
        import onnxruntime as ort
    except ImportError as exc:
        raise RuntimeError(
            "Object model is not available in this build "
            "(onnxruntime is not installed).") from exc
    return ort.InferenceSession(
        resolved, providers=["CPUExecutionProvider"])


def preprocess(frame):
    """Numpy RGB uint8 frame -> (1,3,416,416) float32, RAW 0-255.

    Never divides by 255. See the module docstring trap: /255
    input silently kills this export with no error.
    """
    import io

    import numpy as np
    from PIL import Image

    with Image.fromarray(frame.astype("uint8")) as img:
        small = img.convert("RGB").resize((INPUT_SIZE, INPUT_SIZE))
        arr = np.asarray(small, dtype=np.float32)
    # arr is 0-255 by construction (uint8 -> float32, no scaling).
    return arr.transpose(2, 0, 1)[None]


def _sigmoid(x: float) -> float:
    return 1.0 / (1.0 + math.exp(-x)) if x > -30 else 0.0


def decode(pred, threshold: float = SCORE_THRESHOLD) -> list:
    """YOLOX raw output -> [{class, score, box}] with box 0-1 normalised.

    ``pred`` is (3549, 85) or (1, 3549, 85): [cx, cy, w, h, obj,
    80 class logits], in 416-pixel coordinates, per stride grid.
    """
    import numpy as np

    arr = np.asarray(pred)
    if arr.ndim == 3:
        arr = arr[0]
    boxes, scores, classes = [], [], []
    idx = 0
    for stride, grid in STRIDES:
        for gy in range(grid):
            for gx in range(grid):
                if idx >= len(arr):
                    break
                p = arr[idx]
                idx += 1
                obj = _sigmoid(float(p[4]))
                cls_logits = p[5:]
                cls = int(np.argmax(cls_logits))
                score = obj * _sigmoid(float(cls_logits[cls]))
                if score < threshold:
                    continue
                cx = (float(p[0]) + gx) * stride
                cy = (float(p[1]) + gy) * stride
                w = math.exp(float(p[2])) * stride
                h = math.exp(float(p[3])) * stride
                x1 = max(0.0, (cx - w / 2.0) / INPUT_SIZE)
                y1 = max(0.0, (cy - h / 2.0) / INPUT_SIZE)
                x2 = min(1.0, (cx + w / 2.0) / INPUT_SIZE)
                y2 = min(1.0, (cy + h / 2.0) / INPUT_SIZE)
                if x2 <= x1 or y2 <= y1:
                    continue
                boxes.append([x1, y1, x2, y2])
                scores.append(float(score))
                classes.append(cls)
    keep = _nms(boxes, scores, classes)
    return [{"class": classes[i], "class_name": COCO[classes[i]],
             "score": scores[i], "box": boxes[i]} for i in keep]


def _nms(boxes, scores, classes) -> list:
    order = sorted(range(len(boxes)), key=lambda i: -scores[i])
    keep = []
    for i in order:
        x1, y1, x2, y2 = boxes[i]
        ok = True
        for j in keep:
            if classes[j] != classes[i]:
                continue
            a1, b1, a2, b2 = boxes[j]
            inter = (max(0.0, min(x2, a2) - max(x1, a1))
                     * max(0.0, min(y2, b2) - max(y1, b1)))
            union = ((x2 - x1) * (y2 - y1) + (a2 - a1) * (b2 - b1)
                     - inter)
            if union > 0 and inter / union > NMS_IOU:
                ok = False
                break
        if ok:
            keep.append(i)
    return keep


def _centre_inside(box: list, obj_box: list) -> bool:
    cx = (box[0] + box[2]) / 2.0
    cy = (box[1] + box[3]) / 2.0
    return obj_box[0] <= cx <= obj_box[2] and obj_box[1] <= cy <= obj_box[3]


def suggest_for_objects(detections: list, objects: list) -> list:
    """Bowl suggestions for user-drawn objects. Never mutates ``objects``.

    One suggestion per drawn object at most: the highest-scoring
    bowl detection whose centre falls inside that object's box.
    No bowl inside -> no suggestion for that object, and no
    suggestion is ever made for rocks, basket, branch or cinder
    blocks, because COCO has no class for them.
    """
    bowls = [d for d in detections if d.get("class") == BOWL_CLASS]
    out = []
    for obj in objects:
        try:
            box = [float(v) for v in obj.get("box", [])]
            if len(box) != 4:
                continue
        except (TypeError, ValueError):
            continue
        inside = [d for d in bowls if _centre_inside(d["box"], box)]
        if not inside:
            continue
        best = max(inside, key=lambda d: d["score"])
        out.append({
            "object_id": obj.get("id", ""),
            "object_name": obj.get("name", ""),
            "suggested_label": "bowl",
            "suggested_name": SUGGESTED_NAME,
            "score": round(float(best["score"]), 3),
            "detection_box": [float(v) for v in best["box"]],
            "message": ("Suggestion only — not confirmed. The AI "
                        "thinks this may be dishes (bowl). It did "
                        "not rename or move your object, and bowl "
                        "detection is unproven on a real cage frame "
                        "until you test it here."),
        })
    return out


def run_session(session, frame) -> list:
    """Run a loaded session on ``frame`` -> decoded detections."""
    import numpy as np

    inp = preprocess(frame)
    try:
        inputs = session.get_inputs()
        name = inputs[0].name if inputs else "images"
    except Exception:
        name = "images"
    out = session.run(None, {name: inp})
    pred = out[0]
    if isinstance(pred, np.ndarray) and pred.ndim == 3:
        pred = pred[0]
    return decode(pred)
