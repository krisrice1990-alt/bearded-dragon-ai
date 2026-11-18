"""Detection backends for the generic animal-detector add-on.

Two backends, one interface (``detect(frame) -> list[Detection]``):

- :class:`MotionDetector` — the fallback. Pure-numpy frame differencing.
  Finds moving blobs and reports them as generic ``motion``. It does NOT
  know what any animal looks like and never claims to.

- :class:`UnavailableDetector` — no backend at all (v1.12.58): the
  owner switched motion off and no AI model is running, so detection
  is honestly unavailable instead of falling back to motion.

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
import os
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


class UnavailableDetector:
    """No detector at all (v1.12.58): motion is switched off and
    no AI model is running, so there is honestly nothing to
    detect with.

    Exists so make_detector still returns a detector object —
    its callers rely on .mode / .class_names / .provenance —
    while the mode string says plainly that detection is
    unavailable. detect() returns [] as a backstop only: the
    Worker gates on this mode and publishes nothing, so an
    unavailable detector can never become a fake "absent".
    """

    #: mode string shown in the UI / MQTT so status is labelled accurately
    mode = "unavailable"

    def __init__(self, class_names: tuple[str, ...] = ()):
        self.class_names = tuple(class_names)
        self.model_error: str | None = None

    def detect(self, frame) -> list:
        return []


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
        expected_sha256: str = "",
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
        try:
            options = ort.SessionOptions()
            options.add_session_config_entry("session.intra_op.allow_spinning", "0")
            options.add_session_config_entry("session.inter_op.allow_spinning", "0")
            self._session = ort.InferenceSession(
                model_path, sess_options=options, providers=["CPUExecutionProvider"]
            )
        except Exception as exc:
            # A corrupt or otherwise unloadable model file must
            # degrade exactly like a missing one (v1.12.54): the
            # runtime's raw load error (InvalidProtobuf and
            # friends) becomes DetectorUnavailable, so
            # make_detector falls back to motion and records why
            # — it must never escape as an unhandled exception.
            raise DetectorUnavailable(
                f"model could not be loaded from {model_path}: {exc}"
            ) from exc
        # Inference provider, probed from the live session
        # (v1.12.0): the provider actually in use, reported in
        # diagnostics — never a claimed GPU. Only CPU is ever
        # requested (see the GPU research report: no workable
        # GPU path on the R7 240), so this is CPUExecutionProvider.
        try:
            self.inference_provider = list(self._session.get_providers())
        except Exception:
            self.inference_provider = ["CPUExecutionProvider"]
        # Model provenance (v1.12.0): the file's actual SHA and
        # whether it matches the configured one.
        self.model_path = model_path
        self.model_sha256 = _sha256_file(model_path)
        self.sha_verified = bool(
            expected_sha256
            and self.model_sha256
            and self.model_sha256.lower() == expected_sha256.lower())
        self.class_names_source = "none"
        inp = self._session.get_inputs()[0]
        # NCHW; height/width are dims 2/3 (may be dynamic -> default 640)
        self._in_h = int(inp.shape[2]) if isinstance(inp.shape[2], int) else 640
        self._in_w = int(inp.shape[3]) if isinstance(inp.shape[3], int) else 640
        self._input_name = inp.name
        # Provider probe (v1.12.0, review's GPU policy): a real
        # inference at load proves the reported provider actually
        # executes — session creation alone does not prove it.
        # One dummy frame (zeros at the model input size); the
        # result is discarded. A probe failure is a load failure
        # (DetectorUnavailable): the model is NOT silently
        # motion — make_detector falls back and records why.
        self.provider_probed = False
        try:
            import numpy as _np
            _dummy = _np.zeros(
                (1, 3, self._in_h, self._in_w), dtype=_np.float32)
            self._session.run(None, {self._input_name: _dummy})
            self.provider_probed = True
        except Exception as exc:
            raise DetectorUnavailable(
                f"model inference probe failed for {model_path}: {exc}"
            ) from exc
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

    def _model_class_count(self) -> int | None:
        """Classes the model's output layer expects.

        YOLOv8 ONNX output is (1, 4 + nc, N), so nc is the
        second dim minus 4. None when the shape is dynamic or
        unreadable — then no count check is possible and the
        label map is taken as given.
        """
        try:
            shape = self._session.get_outputs()[0].shape
        except Exception:
            return None
        if len(shape) == 3 and isinstance(shape[1], int) \
                and shape[1] > 4:
            return int(shape[1]) - 4
        return None

    def _resolve_class_names(self, explicit: tuple[str, ...]) -> tuple[str, ...]:
        """Resolve class names, most-explicit first:

        1. explicit names passed by the caller (from the class-names file);
        2. names embedded in the ONNX metadata by Ultralytics at export;
        3. generic ``class_N`` placeholders handled at detection time.

        Whichever source wins, its count is checked against the
        model's output layer (v1.12.0): a label map with the
        wrong number of classes would silently shift every
        class name, so a mismatch fails visibly at load instead.
        """
        names: tuple[str, ...] | None = None
        if explicit:
            self.class_names_source = "labelmap"
            names = tuple(explicit)
        else:
            try:
                meta = self._session.get_modelmeta().custom_metadata_map or {}
                raw = meta.get("names")
                if raw:
                    import ast

                    parsed = ast.literal_eval(raw)
                    parsed_names = tuple(parsed[i] for i in sorted(parsed))
                    if parsed_names:
                        log.info("class names from model metadata: %s", parsed_names)
                        self.class_names_source = "onnx-metadata"
                        names = parsed_names
            except Exception as exc:  # metadata is best-effort
                log.debug("could not read class names from model: %s", exc)
        if names is None:
            self.class_names_source = "none"
            return ()
        count = self._model_class_count()
        if count is not None and len(names) != count:
            raise DetectorUnavailable(
                f"label map has {len(names)} classes but the model "
                f"has {count} — the label map does not match this "
                f"model file, so class names would be wrong")
        return names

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


def _sha256_file(path: str) -> str | None:
    """SHA-256 of a file on disk, or None when it cannot be read."""
    import hashlib

    try:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def model_provenance(detector, config: dict,
                     model_error: str | None = None) -> dict:
    """Provenance of the detector actually running (v1.12.0).

    What model, which SHA, verified or not, which label map,
    which classes, which inference provider — recorded at load
    and shown in diagnostics / the panel, never guessed. The
    provider is the one actually in use: ONNX Runtime reports
    its real provider list (CPUExecutionProvider on this box —
    go2rtc using the GPU for decode is NOT inference, and is
    never reported as a GPU provider), NCNN runs on CPU,
    motion has no provider at all. ``sha_verified`` is True
    only when a SHA was configured AND the file on disk
    matches it; an empty configured SHA means "unverified",
    said plainly, not silently treated as pinned.
    """
    cfg = dict(config or {})
    mode = str(getattr(detector, "mode", "") or "")
    engine = "motion"
    if mode == "unavailable":
        # v1.12.58: no detector is running at all — the default
        # above must never mislabel that state as motion.
        engine = "unavailable"
    elif mode == "model":
        # ONNX vs NCNN is decided by machine architecture at
        # load (see make_detector); the detector's provider
        # attribute says which one actually loaded.
        provider = getattr(detector, "inference_provider", None)
        if isinstance(provider, str) and provider.startswith("NCNN"):
            engine = "ncnn"
        else:
            engine = "onnx"
    provider = getattr(detector, "inference_provider", None)
    if isinstance(provider, (list, tuple)):
        provider = provider[0] if provider else None
    model_path = str(cfg.get("model_path") or "").strip()
    labelmap_path = str(cfg.get("labelmap_path") or "").strip()
    sha_configured = str(cfg.get("model_sha256") or "").strip()
    actual_sha = getattr(detector, "model_sha256", None)
    if engine == "onnx" and model_path and not actual_sha:
        actual_sha = _sha256_file(model_path)
    sha_verified = bool(getattr(detector, "sha_verified", False))
    if engine == "onnx" and sha_configured and actual_sha:
        sha_verified = actual_sha.lower() == sha_configured.lower()
    labelmap_sha = getattr(detector, "labelmap_sha256", None)
    if labelmap_sha is None and labelmap_path:
        labelmap_sha = _sha256_file(labelmap_path)
    # Label-map version (v1.12.0): parsed from the file's
    # ``# version: N`` header (the shipped map is v1); a file
    # without one has version None — "not recorded", never
    # invented. The detector carries it when make_detector
    # loaded the map; otherwise it is re-parsed here.
    labelmap_version = getattr(detector, "labelmap_version", None)
    if labelmap_version is None and labelmap_path:
        try:
            _names, labelmap_version = load_labelmap_versioned(
                labelmap_path)
        except Exception:
            labelmap_version = None
    # Model version (v1.12.0, v3 added v1.12.3): the pinned
    # release — the file is v1.0.0 / v3.0.0 only when its SHA
    # matches that version's pinned download
    # (app/model_download.py). Anything else has no recorded
    # version; it is not guessed from the filename.
    model_version = None
    try:
        from model_download import (
            EXPECTED_SHA256 as _PINNED_SHA,
            EXPECTED_V3_SHA256 as _PINNED_V3_SHA,
            MODEL_VERSION as _PINNED_VERSION,
            MODEL_V3_VERSION as _PINNED_V3_VERSION)
        if actual_sha:
            if (_PINNED_SHA
                    and actual_sha.lower() == _PINNED_SHA.lower()):
                model_version = _PINNED_VERSION
            elif (_PINNED_V3_SHA and actual_sha.lower()
                    == _PINNED_V3_SHA.lower()):
                model_version = _PINNED_V3_VERSION
    except Exception:
        model_version = None
    classes = list(getattr(detector, "class_names", ()) or ())
    if engine == "motion" and not classes:
        classes = ["motion"]
    # Upgrade migration (v1.12.0, second review): a model
    # configured with NO recorded SHA is a legacy config, not
    # a broken one. It still runs — _verify_model_sha256 only
    # enforces a SHA that IS configured — but the run ADOPTS
    # the current file's hash as its working reference and
    # says so (sha_adopted), so the upgrade never silently
    # degrades a valid model to motion fallback. The owner
    # pins the adopted hash in the add-on options to lock it.
    sha_adopted = bool(model_path and not sha_configured
                       and actual_sha)
    # The fallback reason travels on the detector itself
    # (make_detector sets .model_error on the motion fallback),
    # so a fresh provenance call still records why the model
    # is not running — an explicit argument still wins.
    if model_error is None:
        model_error = getattr(detector, "model_error", None)
    return {
        "engine": engine,
        "provider": provider,
        # True only when a real inference ran at load (the
        # provider probe) — session creation alone does not
        # prove the provider executes.
        "provider_probed": bool(
            getattr(detector, "provider_probed", False)),
        "model_path": model_path,
        "model_version": model_version,
        "model_sha256": actual_sha,
        "sha_configured": sha_configured or None,
        "sha_verified": sha_verified,
        "sha_adopted": sha_adopted,
        "labelmap_path": labelmap_path,
        "labelmap_sha256": labelmap_sha,
        "labelmap_version": labelmap_version,
        "class_names_source": getattr(
            detector, "class_names_source",
            "labelmap" if labelmap_path else "none"),
        "classes": classes,
        # Training dataset revision and validation metrics are
        # NOT recorded anywhere in this codebase — the review
        # asked for them where they exist, and they do not, so
        # they are reported as None ("not recorded") rather
        # than invented. (The training pipeline lives outside
        # the add-on; see training/ for the export.)
        "dataset_revision": None,
        "validation_metrics": None,
        "model_error": model_error,
    }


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


def load_labelmap_versioned(path: str) -> tuple[tuple[str, ...], int | None]:
    """Read a class-names file, plus its version (v1.12.0).

    ``0 name`` indexed lines, or plain one-name-per-line.
    A ``# version: N`` header line is the label-map version
    the provenance records (the shipped map is v1 — see
    app/model_download.py); a file without one has version
    None ("not recorded"), never an invented number. Raises
    DetectorUnavailable on a bad file.
    """
    import os

    if not os.path.isfile(path):
        raise DetectorUnavailable(f"class-names file not found: {path}")
    version: int | None = None
    indexed: dict[int, str] = {}
    plain: list[str] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            s = line.strip()
            if not s:
                continue
            if s.startswith("#"):
                if s.lower().startswith("# version:"):
                    try:
                        version = int(s.split(":", 1)[1].strip())
                    except ValueError:
                        version = None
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
        return tuple(indexed[i] for i in range(len(indexed))), version
    if plain:
        return tuple(plain), version
    raise DetectorUnavailable(f"{path}: no class names found")


def load_labelmap(path: str) -> tuple[str, ...]:
    """Read a class-names file: ``0 name`` indexed lines, or plain
    one-name-per-line. Raises DetectorUnavailable on a bad file."""
    names, _version = load_labelmap_versioned(path)
    return names


def cpu_features(cpuinfo_path: str = "/proc/cpuinfo") -> dict:
    """CPU SIMD flags from /proc/cpuinfo (v1.12.0).

    the Core 2 Duo E7500 test PC has no AVX/AVX2 — the legacy-CPU
    runtime (requirements-legacy-cpu.txt, picked by the
    Dockerfile when the build host lacks AVX2) is what runs
    inference there. This only REPORTS the flags, for
    diagnostics: it never gates the import — onnxruntime is
    imported by make_detector regardless, and a missing wheel
    is the ordinary motion fallback. Unknown/unreadable
    cpuinfo reports both False, never guessed.
    """
    flags: set[str] = set()
    try:
        with open(cpuinfo_path, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if line.startswith("flags"):
                    parts = line.split(":", 1)
                    if len(parts) == 2:
                        flags.update(parts[1].split())
                    break
    except OSError:
        pass
    return {"avx": "avx" in flags, "avx2": "avx2" in flags}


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


def resolve_model_selection(config: dict, model_dir: str) -> str:
    """Pick the model file for this run (v1.12.3 AI model menu).

    Mutates ``config`` in place (like the camera resolve in
    main()): ``model_path`` / ``model_sha256`` become the
    effective file + its pinned fingerprint, and a v3 -> v1
    fallback records its reason in
    ``config["_model_fallback_reason"]`` (surfaced through the
    detector's provenance model_error, and logged by main()).

    - "v1" (default): the stored model_path, untouched.
    - "v3": the v3 file in ``model_dir`` when it exists AND its
      SHA matches the pinned v3 fingerprint; otherwise fall
      back to the v1 selection — the stored model_path, or the
      standard v1 file in ``model_dir`` when the stored path is
      blank — and record why. v1 is the default AND the
      fallback: a v3 that cannot run never leaves detection
      without a model when v1 is there.
    - armv7: v3 has no NCNN build, so v3 always falls back.
    Returns the effective model_path ("" when no model).
    """
    from model_download import (
        EXPECTED_SHA256 as _V1_SHA,
        EXPECTED_V3_SHA256 as _V3_SHA,
        MODEL_FILENAME as _V1_FILE,
        MODEL_V3_FILENAME as _V3_FILE)

    version = str(config.get("model_version", "v1") or "v1").strip().lower()
    if version not in ("v1", "v3"):
        log.warning("unknown model_version %r — using v1", version)
        version = "v1"
    config["model_version"] = version
    # A user-installed model is an explicit choice. The legacy v1/v3
    # picker must never silently replace it at start-up: doing that makes
    # the saved model path disagree with the model that is actually running.
    # Built-in filenames remain controlled by the picker; every other
    # filename is a custom model and wins regardless of the last built-in
    # menu value.
    stored = (config.get("model_path") or "").strip()
    if stored and os.path.basename(stored) not in {_V1_FILE, _V3_FILE}:
        config.pop("_model_fallback_reason", None)
        return stored
    if version == "v1":
        config.pop("_model_fallback_reason", None)
        return stored
    # v3: no NCNN build for 32-bit ARM — fall back at once.
    if _machine_is_armv7():
        reason = ("v3 has no 32-bit (NCNN) model — "
                  "using v1 instead.")
        return _fallback_to_v1(config, model_dir, reason,
                               _V1_FILE, _V1_SHA)
    v3_path = os.path.join(str(model_dir or ""), _V3_FILE) \
        if model_dir else ""
    if not v3_path or not os.path.isfile(v3_path):
        reason = ("v3 model is not downloaded yet — "
                  "using v1 instead.")
        return _fallback_to_v1(config, model_dir, reason,
                               _V1_FILE, _V1_SHA)
    actual = _sha256_file(v3_path)
    if actual is None or actual.lower() != _V3_SHA.lower():
        reason = ("v3 model on disk does not match its "
                  "fingerprint — using v1 instead.")
        return _fallback_to_v1(config, model_dir, reason,
                               _V1_FILE, _V1_SHA)
    config["model_path"] = v3_path
    config["model_sha256"] = _V3_SHA
    config.pop("_model_fallback_reason", None)
    return v3_path


def _fallback_to_v1(config: dict, model_dir: str, reason: str,
                    v1_file: str, v1_sha: str) -> str:
    """The v1 selection for a v3 fallback: the stored
    model_path when one is set, else the standard v1 file in
    the model folder when it is there, else no model (motion).
    The reason is recorded on the config; when there is no v1
    either, the reason says so (motion only)."""
    stored = (config.get("model_path") or "").strip()
    if stored:
        config["_model_fallback_reason"] = reason
        return stored
    v1_path = os.path.join(str(model_dir or ""), v1_file) \
        if model_dir else ""
    if v1_path and os.path.isfile(v1_path):
        config["model_path"] = v1_path
        config["model_sha256"] = v1_sha
        config["_model_fallback_reason"] = reason
        return v1_path
    config["model_path"] = ""
    config["_model_fallback_reason"] = (
        reason + " No v1 model is set either — motion only.")
    return ""


# --------------------------------------------------------------------------
# Factory
# --------------------------------------------------------------------------

def _default_labelmap_path(model_path: str) -> str:
    """Return the label map paired with a model, if one is present.

    A custom model is normally installed as ``my_model.onnx`` together
    with ``my_model.txt``.  Looking only for the generic bundled
    ``bearded_dragon.txt`` makes a valid one-class custom model inherit an
    unrelated label map.  The model-specific sidecar therefore wins, with
    the bundled name retained as a backward-compatible fallback.
    """
    if not model_path:
        return ""
    stem, _ext = os.path.splitext(model_path)
    for candidate in (stem + ".txt",
                      os.path.join(os.path.dirname(model_path),
                                   "bearded_dragon.txt")):
        if os.path.isfile(candidate):
            return candidate
    return ""


def _load_model_detector(config: dict, model_path: str,
                         fallback_reason=None):
    """Load ONE model detector (ONNX, or NCNN on armv7) with
    the project's full verification discipline: the SHA is
    verified when one is configured, the labelmap resolved
    (explicit path, else bearded_dragon.txt beside the
    model), and provenance attached. Raises
    DetectorUnavailable on any failure — callers decide what
    a failure means (make_detector falls back; the internet
    slot simply stays off). Extracted from make_detector in
    v1.12.76 so the second (internet) model slot loads with
    exactly the same discipline as the home slot."""
    if _machine_is_armv7():
        # 32-bit ARM: onnxruntime has no armv7l wheel, so this
        # machine runs the NCNN conversion of the same model.
        # The .onnx file itself is never touched on this path.
        class_names = ()
        labelmap_version = None
        labelmap_path = (config.get("labelmap_path") or "").strip()
        if not labelmap_path:
            labelmap_path = _default_labelmap_path(model_path)
        if labelmap_path:
            class_names, labelmap_version = (
                load_labelmap_versioned(labelmap_path))
        det = _make_ncnn_detector(config, class_names)
        det.labelmap_version = labelmap_version
        if fallback_reason:
            det.model_error = fallback_reason
        det.provenance = model_provenance(det, config)
        return det
    _verify_model_sha256(
        model_path, (config.get("model_sha256") or "").strip()
    )
    class_names: tuple[str, ...] = ()
    labelmap_version = None
    labelmap_path = (config.get("labelmap_path") or "").strip()
    if not labelmap_path:
        labelmap_path = _default_labelmap_path(model_path)
    if labelmap_path:
        class_names, labelmap_version = (
            load_labelmap_versioned(labelmap_path))
    det = OnnxDetector(
        model_path,
        confidence_threshold=min(
            float(config.get("uncertainty_low", 0.20)),
            float(config.get("confidence_threshold", 0.45)),
        ),
        class_names=class_names,
        expected_sha256=(
            config.get("model_sha256") or "").strip(),
    )
    det.labelmap_version = labelmap_version
    if fallback_reason:
        det.model_error = fallback_reason
    det.provenance = model_provenance(det, config)
    return det


def internet_model_installed(config: dict) -> bool:
    """The internet model slot holds a file: a path is set
    AND the file is there. This is what the panel's "Use
    internet photos model" switch checks before it can be
    turned on, and what the runtime checks before loading."""
    path = (config.get("internet_model_path") or "").strip()
    return bool(path) and os.path.isfile(path)


def make_internet_detector(config: dict):
    """Build the INTERNET slot's detector (v1.12.76).

    Returns ``(detector, error)``: ``(None, None)`` when the
    slot is simply empty (no file configured/installed —
    not an error), ``(None, reason)`` when a configured file
    cannot be loaded with the home slot's verification
    discipline, ``(detector, None)`` when it runs. Unlike
    make_detector there is NEVER a motion fallback here: a
    second slot that cannot run its model just does not
    run, and the home pipeline is untouched."""
    path = (config.get("internet_model_path") or "").strip()
    if not path:
        return None, None
    if not os.path.isfile(path):
        return None, "internet model file is not installed"
    icfg = dict(config)
    icfg["model_path"] = path
    icfg["model_sha256"] = (
        config.get("internet_model_sha256") or "").strip()
    icfg["labelmap_path"] = (
        config.get("internet_labelmap_path") or "").strip()
    icfg.pop("_model_fallback_reason", None)
    try:
        det = _load_model_detector(icfg, path)
    except DetectorUnavailable as exc:
        return None, str(exc)
    return det, None


def validate_model_candidate(config: dict, model_dir: str) -> str | None:
    """Probe a proposed home-model configuration without activating it.

    Returns ``None`` only when the exact selected model, checksum and label
    map can load and execute one inference.  The caller uses this before
    writing Supervisor options, so an invalid candidate cannot turn a
    running detector into motion-only mode on restart.
    """
    candidate = dict(config)
    path = resolve_model_selection(candidate, model_dir)
    if not path:
        return None
    try:
        _load_model_detector(candidate, path,
                             candidate.get("_model_fallback_reason"))
    except DetectorUnavailable as exc:
        return str(exc)
    return None


def make_detector(config: dict):
    """Build the best available detector for this config.

    Returns ``(detector, mode_description)``. If a model path is configured
    but the model cannot run, falls back to motion and says so in the mode
    description — the UI must never claim model detection it isn't doing.
    With motion switched off (``motion_enabled`` false) there is no
    fallback: the unavailable detector is returned instead, with the
    model error (when there is one) recorded as the reason.

    The model runs with a low internal floor (``uncertainty_low``) so the
    caller can see near-miss candidates; presence decisions use
    ``confidence_threshold`` in the worker, not here.
    """
    model_path = (config.get("model_path") or "").strip()
    # v1.12.3: a v3 -> v1 fallback reason travels on the
    # config (resolve_model_selection) — it becomes the
    # detector's model_error, so the provenance records why
    # v1 is running when v3 was picked.
    fallback_reason = (
        config.get("_model_fallback_reason") or "").strip() or None
    if model_path:
        try:
            det = _load_model_detector(config, model_path,
                                       fallback_reason)
            return det, "model"
        except DetectorUnavailable as exc:
            log.warning("model detector unavailable (%s)", exc)
            model_error = str(exc)
    else:
        model_error = fallback_reason
    if not bool(config.get("motion_enabled", True)):
        # Motion off (v1.12.58): no fallback detector. What runs
        # instead is an honest "unavailable" — the model error (if
        # any) is the reason, and the Worker's gate on this mode
        # publishes nothing rather than a fake absence. The class
        # names are still read from the label map when one is
        # readable, so the panel and the tracked classes stay the
        # owner's real ones.
        names: tuple[str, ...] = ()
        _labelmap_path = (config.get("labelmap_path") or "").strip()
        if not _labelmap_path:
            _labelmap_path = _default_labelmap_path(model_path)
        if _labelmap_path:
            try:
                names, _lm_version = load_labelmap_versioned(
                    _labelmap_path)
            except Exception:
                names = ()
        reason = model_error or (
            "no AI model is configured"
            if not model_path else "the AI model could not be loaded")
        unavailable = UnavailableDetector(class_names=names)
        unavailable.model_error = f"{reason} — motion is off"
        unavailable.provenance = model_provenance(
            unavailable, config, model_error=unavailable.model_error)
        log.warning("detector unavailable (%s)", unavailable.model_error)
        return unavailable, "unavailable"
    motion = MotionDetector(
        threshold=int(config.get("motion_threshold", 25)),
        min_blob_area=int(config.get("min_blob_area", 120)),
    )
    mode = "motion (model unavailable)" if model_path else "motion"
    # The fallback reason is recorded on the detector itself
    # (and in its provenance) — a SHA mismatch or an unloadable
    # model is a fact about this run, not a silent downgrade.
    motion.model_error = model_error
    motion.provenance = model_provenance(
        motion, config, model_error=model_error)
    if model_path:
        log.warning(
            "model unavailable — using motion fallback (%s)", model_error)
    return motion, mode
