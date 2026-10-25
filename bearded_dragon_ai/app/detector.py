"""Detection backends for the generic animal-detector add-on.

Two backends, one interface (``detect(frame) -> list[Detection]``):

- :class:`MotionDetector` — the fallback. Pure-numpy frame differencing.
  Finds moving blobs and reports them as generic ``motion``. It does NOT
  know what any animal looks like and never claims to.

- :class:`OnnxDetector` — the trained-model backend. Runs a user-supplied
  YOLO ONNX model (trained on labeled photos from the owner's own camera)
  and reports real class detections over the FULL frame on every scan —
  no motion gate, so a motionless animal is still seen. Class names come
  from the class-names file, falling back to the ONNX metadata. Needs
  onnxruntime and a model file; if either is missing it raises
  :class:`DetectorUnavailable` so the caller can fall back to motion and
  label the status honestly ("motion-only mode").

- :class:`ncnn_detector.NcnnDetector` — the same trained model converted
  to NCNN format, for 32-bit ARM (armv7) machines where onnxruntime
  publishes no wheel at all. Same interface, same letterbox/decode/NMS;
  :func:`make_detector` selects it by machine architecture — the user
  never picks an engine.

Frames are numpy arrays (H, W, 3) uint8 RGB, already downscaled by the
caller to the configured analysis width.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np

log = logging.getLogger(__name__)


class DetectorUnavailable(Exception):
    """The model backend cannot run (missing runtime or model file)."""


@dataclass
class Detection:
    """One detection. Box coordinates are normalized 0..1 (x1, y1, x2, y2)."""

    label: str
    confidence: float
    x1: float
    y1: float
    x2: float
    y2: float

    @property
    def center(self) -> tuple[float, float]:
        return ((self.x1 + self.x2) / 2.0, (self.y1 + self.y2) / 2.0)

    @property
    def area(self) -> float:
        return max(0.0, self.x2 - self.x1) * max(0.0, self.y2 - self.y1)


# --------------------------------------------------------------------------
# Motion backend (v1 default)
# --------------------------------------------------------------------------

class MotionDetector:
    """Largest-blob motion detection via frame differencing.

    Honest by construction: the only label it ever emits is ``"motion"``.
    Confidence is the blob's share of the frame's motion pixels (a rough
    salience score, not a species probability).
    """

    #: mode string shown in the UI / MQTT so status is labelled accurately
    mode = "motion"

    def __init__(self, threshold: int = 25, min_blob_area: int = 120):
        self.threshold = threshold
        self.min_blob_area = min_blob_area
        self._prev_gray: np.ndarray | None = None

    def detect(self, frame: np.ndarray) -> list[Detection]:
        gray = frame.mean(axis=2)
        if self._prev_gray is None or self._prev_gray.shape != gray.shape:
            self._prev_gray = gray
            return []
        diff = np.abs(gray - self._prev_gray)
        self._prev_gray = gray
        mask = diff > self.threshold
        if mask.sum() < self.min_blob_area:
            return []
        box = _largest_blob_box(mask)
        if box is None:
            return []
        x1, y1, x2, y2, blob_px = box
        h, w = mask.shape
        if blob_px < self.min_blob_area:
            return []
        conf = float(blob_px / max(1, int(mask.sum())))
        return [Detection("motion", conf, x1 / w, y1 / h, x2 / w, y2 / h)]


def _largest_blob_box(mask: np.ndarray):
    """Bounding box (x1, y1, x2, y2, pixel_count) of the largest 4-connected
    blob in a boolean mask, via two-pass union-find labelling."""
    h, w = mask.shape
    labels = np.zeros((h, w), dtype=np.int32)
    parent: list[int] = [0]

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    nxt = 0
    for y in range(h):
        row = mask[y]
        lab_row = labels[y]
        up = labels[y - 1] if y else None
        for x in range(w):
            if not row[x]:
                continue
            neigh = []
            if x and lab_row[x - 1]:
                neigh.append(int(lab_row[x - 1]))
            if y and up[x]:
                neigh.append(int(up[x]))
            if not neigh:
                nxt += 1
                parent.append(nxt)
                lab_row[x] = nxt
            else:
                m = min(neigh)
                lab_row[x] = m
                for n in neigh:
                    ra, rb = find(m), find(n)
                    if ra != rb:
                        parent[max(ra, rb)] = min(ra, rb)
    if nxt == 0:
        return None
    stats: dict[int, list[int]] = {}
    for y in range(h):
        for x in range(w):
            v = labels[y, x]
            if v:
                r = find(int(v))
                s = stats.setdefault(r, [w, h, 0, 0, 0])
                s[0] = min(s[0], x)
                s[1] = min(s[1], y)
                s[2] = max(s[2], x)
                s[3] = max(s[3], y)
                s[4] += 1
    if not stats:
        return None
    best = max(stats.values(), key=lambda s: s[4])
    return best[0], best[1], best[2] + 1, best[3] + 1, best[4]


# --------------------------------------------------------------------------
# Trained-model backend (ONNX)
# --------------------------------------------------------------------------

class OnnxDetector:
    """YOLO ONNX inference over the full frame.

    The model is exported from training with ``yolo export format=onnx``.
    Input is letterboxed to the model's input size; outputs are decoded
    with NMS and mapped back to normalized coords. Fully generic: the
    animal it finds is whatever the model was trained on.
    """

    mode = "model"

    def __init__(
        self,
        model_path: str,
        confidence_threshold: float = 0.45,
        class_names: tuple[str, ...] = (),
        iou_threshold: float = 0.45,
    ):
        import os

        if not os.path.isfile(model_path):
            raise DetectorUnavailable(f"model file not found: {model_path}")
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise DetectorUnavailable(
                "onnxruntime is not installed in this build"
            ) from exc
        self._session = ort.InferenceSession(
            model_path, providers=["CPUExecutionProvider"]
        )
        inp = self._session.get_inputs()[0]
        # NCHW; height/width are dims 2/3 (may be dynamic -> default 640)
        self._in_h = int(inp.shape[2]) if isinstance(inp.shape[2], int) else 640
        self._in_w = int(inp.shape[3]) if isinstance(inp.shape[3], int) else 640
        self._input_name = inp.name
        self.confidence_threshold = confidence_threshold
        self.class_names = self._resolve_class_names(class_names)
        self.iou_threshold = iou_threshold
        # v1.10.0: this is the expensive inference (ONNX on CPU).
        # The worker may reuse its last result on a byte-identical
        # frame instead of re-running the model on the same picture
        # — a still bearded dragon is the same detection, and the
        # time crediting still happens every cycle. Motion/fake
        # detectors do not set this flag and are always re-run.
        self.reuse_on_identical_frame = True

    def _resolve_class_names(self, explicit: tuple[str, ...]) -> tuple[str, ...]:
        """Resolve class names, most-explicit first:

        1. explicit names passed by the caller (from the class-names file);
        2. names embedded in the ONNX metadata by Ultralytics at export;
        3. generic ``class_N`` placeholders handled at detection time.
        """
        if explicit:
            return tuple(explicit)
        try:
            meta = self._session.get_modelmeta().custom_metadata_map or {}
            raw = meta.get("names")
            if raw:
                import ast

                parsed = ast.literal_eval(raw)
                names = tuple(parsed[i] for i in sorted(parsed))
                if names:
                    log.info("class names from model metadata: %s", names)
                    return names
        except Exception as exc:  # metadata is best-effort
            log.debug("could not read class names from model: %s", exc)
        return ()

    def detect(self, frame: np.ndarray) -> list[Detection]:
        h0, w0 = frame.shape[:2]
        blob, scale, pad_x, pad_y = _letterbox(frame, self._in_w, self._in_h)
        out = self._session.run(None, {self._input_name: blob})[0]
        # YOLOv8 ONNX output: (1, 4 + nc, N)
        preds = np.squeeze(out).T  # (N, 4 + nc)
        if preds.ndim != 2 or preds.shape[1] < 5:
            return []
        boxes_xywh = preds[:, :4]
        scores_all = preds[:, 4:]
        class_ids = scores_all.argmax(axis=1)
        scores = scores_all.max(axis=1)
        keep = scores >= self.confidence_threshold
        if not keep.any():
            return []
        boxes_xywh, scores, class_ids = (
            boxes_xywh[keep],
            scores[keep],
            class_ids[keep],
        )
        # center xywh (model space) -> corner xyxy
        xyxy = np.empty_like(boxes_xywh)
        xyxy[:, 0] = boxes_xywh[:, 0] - boxes_xywh[:, 2] / 2
        xyxy[:, 1] = boxes_xywh[:, 1] - boxes_xywh[:, 3] / 2
        xyxy[:, 2] = boxes_xywh[:, 0] + boxes_xywh[:, 2] / 2
        xyxy[:, 3] = boxes_xywh[:, 1] + boxes_xywh[:, 3] / 2
        picked = _nms(xyxy, scores, self.iou_threshold)
        results: list[Detection] = []
        for i in picked:
            x1 = (xyxy[i, 0] - pad_x) / scale
            y1 = (xyxy[i, 1] - pad_y) / scale
            x2 = (xyxy[i, 2] - pad_x) / scale
            y2 = (xyxy[i, 3] - pad_y) / scale
            cid = int(class_ids[i])
            label = (
                self.class_names[cid]
                if cid < len(self.class_names)
                else f"class_{cid}"
            )
            results.append(
                Detection(
                    label,
                    float(scores[i]),
                    _clip01(x1 / w0),
                    _clip01(y1 / h0),
                    _clip01(x2 / w0),
                    _clip01(y2 / h0),
                )
            )
        return results


def _letterbox(frame: np.ndarray, target_w: int, target_h: int):
    """Resize with aspect preserved + gray padding (YOLO convention).
    Returns (blob NCHW float32 0..1, scale, pad_x, pad_y)."""
    from PIL import Image

    h, w = frame.shape[:2]
    scale = min(target_w / w, target_h / h)
    new_w, new_h = int(round(w * scale)), int(round(h * scale))
    img = Image.fromarray(frame).resize((new_w, new_h), Image.BILINEAR)
    canvas = Image.new("RGB", (target_w, target_h), (114, 114, 114))
    pad_x = (target_w - new_w) // 2
    pad_y = (target_h - new_h) // 2
    canvas.paste(img, (pad_x, pad_y))
    arr = np.asarray(canvas, dtype=np.float32) / 255.0
    blob = arr.transpose(2, 0, 1)[None, :, :, :]
    return blob, scale, pad_x, pad_y


def _nms(boxes: np.ndarray, scores: np.ndarray, iou_threshold: float):
    order = scores.argsort()[::-1]
    picked: list[int] = []
    while order.size:
        i = int(order[0])
        picked.append(i)
        if order.size == 1:
            break
        rest = order[1:]
        xx1 = np.maximum(boxes[i, 0], boxes[rest, 0])
        yy1 = np.maximum(boxes[i, 1], boxes[rest, 1])
        xx2 = np.minimum(boxes[i, 2], boxes[rest, 2])
        yy2 = np.minimum(boxes[i, 3], boxes[rest, 3])
        inter = np.maximum(0, xx2 - xx1) * np.maximum(0, yy2 - yy1)
        area_i = (boxes[i, 2] - boxes[i, 0]) * (boxes[i, 3] - boxes[i, 1])
        area_r = (boxes[rest, 2] - boxes[rest, 0]) * (
            boxes[rest, 3] - boxes[rest, 1]
        )
        iou = inter / np.maximum(1e-9, area_i + area_r - inter)
        order = rest[iou <= iou_threshold]
    return picked


def _clip01(v: float) -> float:
    return min(1.0, max(0.0, float(v)))


def _verify_model_sha256(model_path: str, expected: str) -> None:
    """Integrity check: if the user recorded a SHA-256 at export time, make
    sure the file on disk is the one that came out of training. Cheap,
    offline, and run before every model load."""
    if not expected:
        return
    import hashlib

    digest = hashlib.sha256()
    with open(model_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    if digest.hexdigest() != expected.lower():
        raise DetectorUnavailable(
            f"model SHA-256 mismatch for {model_path}: "
            "file does not match the recorded export hash"
        )


def load_labelmap(path: str) -> tuple[str, ...]:
    """Read a class-names file: ``0 name`` indexed lines, or plain
    one-name-per-line. Raises DetectorUnavailable on a bad file."""
    import os

    if not os.path.isfile(path):
        raise DetectorUnavailable(f"class-names file not found: {path}")
    indexed: dict[int, str] = {}
    plain: list[str] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s or s.startswith("#"):
                continue
            parts = s.split(None, 1)
            if parts[0].isdigit() and len(parts) == 2:
                indexed[int(parts[0])] = parts[1].strip()
            else:
                plain.append(s)
    if indexed and plain:
        raise DetectorUnavailable(f"{path}: mixes indexed and plain lines")
    if indexed:
        if sorted(indexed) != list(range(len(indexed))):
            raise DetectorUnavailable(f"{path}: indices must be 0..N-1")
        return tuple(indexed[i] for i in range(len(indexed)))
    if plain:
        return tuple(plain)
    raise DetectorUnavailable(f"{path}: no class names found")


#: Backwards-compat alias (original dragon-only name).
OnnxDragonDetector = OnnxDetector


# --------------------------------------------------------------------------
# 32-bit ARM (armv7) engine selection
# --------------------------------------------------------------------------

def _machine_is_armv7() -> bool:
    """True on 32-bit ARM. onnxruntime publishes no armv7l wheel, so
    these machines run the NCNN engine (app/ncnn_detector.py); every
    other architecture uses ONNX. Decided by the machine itself at
    runtime — the user never selects an engine."""
    import platform

    return platform.machine().lower() in (
        "armv7l", "armv7", "armv7hl", "armhf",
    )


def _ncnn_model_paths(config: dict, model_path: str) -> tuple[str, str]:
    """(param_path, bin_path) for the NCNN model. Explicit config wins;
    otherwise derived from model_path: same folder, same stem —
    ``bearded_dragon.onnx`` -> ``bearded_dragon.ncnn.param`` /
    ``bearded_dragon.ncnn.bin`` (the release-asset names)."""
    param = (config.get("ncnn_model_param") or "").strip()
    bin_ = (config.get("ncnn_model_bin") or "").strip()
    if param and bin_:
        return param, bin_
    stem = model_path[:-5] if model_path.lower().endswith(".onnx") else model_path
    return param or stem + ".ncnn.param", bin_ or stem + ".ncnn.bin"


def _make_ncnn_detector(config: dict, class_names: tuple[str, ...]):
    """Build the NCNN detector for an armv7 machine. Raises
    DetectorUnavailable (missing files, hash mismatch, ncnn not
    installed) so make_detector falls back to motion with the same
    loud, honest mode label as a broken ONNX setup — never a silent
    run on an unverified or wrong model."""
    from ncnn_detector import NcnnDetector

    model_path = (config.get("model_path") or "").strip()
    param_path, bin_path = _ncnn_model_paths(config, model_path)
    return NcnnDetector(
        param_path,
        bin_path,
        confidence_threshold=min(
            float(config.get("uncertainty_low", 0.20)),
            float(config.get("confidence_threshold", 0.45)),
        ),
        class_names=class_names,
        param_sha256=(config.get("ncnn_param_sha256") or "").strip(),
        bin_sha256=(config.get("ncnn_bin_sha256") or "").strip(),
    )


# --------------------------------------------------------------------------
# Factory
# --------------------------------------------------------------------------

def make_detector(config: dict):
    """Build the best available detector for this config.

    Returns ``(detector, mode_description)``. If a model path is configured
    but the model cannot run, falls back to motion and says so in the mode
    description — the UI must never claim model detection it isn't doing.

    The model runs with a low internal floor (``uncertainty_low``) so the
    caller can see near-miss candidates; presence decisions use
    ``confidence_threshold`` in the worker, not here.
    """
    model_path = (config.get("model_path") or "").strip()
    if model_path:
        try:
            if _machine_is_armv7():
                # 32-bit ARM: onnxruntime has no armv7l wheel, so this
                # machine runs the NCNN conversion of the same model.
                # The .onnx file itself is never touched on this path.
                class_names = ()
                labelmap_path = (config.get("labelmap_path") or "").strip()
                if labelmap_path:
                    class_names = load_labelmap(labelmap_path)
                return _make_ncnn_detector(config, class_names), "model"
            _verify_model_sha256(
                model_path, (config.get("model_sha256") or "").strip()
            )
            class_names: tuple[str, ...] = ()
            labelmap_path = (config.get("labelmap_path") or "").strip()
            if labelmap_path:
                class_names = load_labelmap(labelmap_path)
            det = OnnxDetector(
                model_path,
                confidence_threshold=min(
                    float(config.get("uncertainty_low", 0.20)),
                    float(config.get("confidence_threshold", 0.45)),
                ),
                class_names=class_names,
            )
            return det, "model"
        except DetectorUnavailable as exc:
            log.warning("model detector unavailable (%s); using motion", exc)
    motion = MotionDetector(
        threshold=int(config.get("motion_threshold", 25)),
        min_blob_area=int(config.get("min_blob_area", 120)),
    )
    mode = "motion (model unavailable)" if model_path else "motion"
    return motion, mode
