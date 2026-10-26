"""NCNN detection backend — the 32-bit ARM (armv7) engine.

Why this exists: onnxruntime publishes no armv7l wheel at all (checked
against the PyPI JSON API, 2026-10-24), so the ONNX backend cannot run
on 32-bit ARM. The NCNN runtime (Tencent, official ``ncnn`` package on
PyPI) does publish armv7l wheels, so armv7 builds of this add-on run
the same trained model converted to NCNN format (.param/.bin) through
this backend instead. Everywhere else the ONNX backend is used;
:func:`detector.make_detector` picks the engine by machine
architecture — the user configures nothing.

Same contract as :class:`detector.OnnxDetector`:

- ``detect(frame) -> list[Detection]`` with normalized 0..1 boxes,
- identical preprocessing (the shared letterbox helper), identical
  decode (threshold -> corner conversion -> the shared NMS),
- class names come from the caller's labelmap (an NCNN .param carries
  no class-name metadata; the ONNX metadata fallback has no twin here),
- both model files are SHA-256 verified at load when hashes are
  configured, exactly like the ONNX file: a mismatch raises
  :class:`DetectorUnavailable`, the add-on's loud "model cannot run"
  signal — it never silently runs an unverified model.

Converted with pnnx (official NCNN tooling) from the same ONNX export;
the .param fixes the graph, and the input size defaults to the
320x320 the v1 model was converted at.
"""
from __future__ import annotations

import logging
import os

import numpy as np

from detector import (
    Detection,
    DetectorUnavailable,
    _clip01,
    _letterbox,
    _nms,
    _sha256_file,
    _verify_model_sha256,
)

log = logging.getLogger(__name__)


def _param_blob_names(param_path: str) -> tuple[str, str]:
    """(input_blob, output_blob) from an NCNN .param file.

    The input blob is the top of the first ``Input`` layer; the output
    blob is the top of the last layer in the file. Falls back to the
    pnnx defaults (``in0`` / ``out0``) if the file does not parse.
    """
    in_blob, out_blob = "in0", "out0"
    try:
        with open(param_path, encoding="utf-8", errors="replace") as fh:
            lines = [ln.split() for ln in fh if ln.strip()]
        for parts in lines:
            if len(parts) >= 5 and parts[0] == "Input":
                n_out = int(parts[3])
                in_blob = parts[4 + n_out - 1] if n_out >= 1 else in_blob
                break
        for parts in reversed(lines):
            if len(parts) >= 5 and parts[0][0].isalpha() and parts[3].isdigit():
                n_bottom = int(parts[2])
                n_top = int(parts[3])
                if n_top >= 1 and len(parts) >= 4 + n_bottom + n_top:
                    out_blob = parts[4 + n_bottom + n_top - 1]
                break
    except Exception as exc:  # param parsing is best-effort
        log.debug("could not parse blob names from %s: %s", param_path, exc)
    return in_blob, out_blob


class NcnnDetector:
    """YOLO NCNN inference over the full frame (armv7 engine)."""

    mode = "model"

    def __init__(
        self,
        param_path: str,
        bin_path: str,
        confidence_threshold: float = 0.45,
        class_names: tuple[str, ...] = (),
        iou_threshold: float = 0.45,
        param_sha256: str = "",
        bin_sha256: str = "",
        input_width: int = 320,
        input_height: int = 320,
    ):
        if not os.path.isfile(param_path):
            raise DetectorUnavailable(f"NCNN param file not found: {param_path}")
        if not os.path.isfile(bin_path):
            raise DetectorUnavailable(f"NCNN bin file not found: {bin_path}")
        # Same integrity gate as the ONNX path: raises DetectorUnavailable
        # on mismatch, before any model code runs.
        _verify_model_sha256(param_path, param_sha256)
        _verify_model_sha256(bin_path, bin_sha256)
        try:
            import ncnn
        except ImportError as exc:
            raise DetectorUnavailable(
                "ncnn is not installed in this build"
            ) from exc
        self._ncnn = ncnn
        net = ncnn.Net()
        if net.load_param(param_path) != 0:
            raise DetectorUnavailable(f"ncnn could not load param: {param_path}")
        if net.load_model(bin_path) != 0:
            raise DetectorUnavailable(f"ncnn could not load bin: {bin_path}")
        self._net = net
        self._in_blob, self._out_blob = _param_blob_names(param_path)
        self._in_w = int(input_width)
        self._in_h = int(input_height)
        # Inference provider + provenance (v1.12.0): NCNN on
        # armv7 is CPU-only (the official ncnn wheel has no
        # Vulkan — see the GPU research report), so the
        # provider is reported as NCNN (CPU), never GPU.
        # provider_probed is False: the param/bin load proves
        # the files parse, but no dummy inference runs at load
        # on this path (the ONNX engine is the one probed).
        self.inference_provider = "NCNN (CPU)"
        self.provider_probed = False
        self.model_path = param_path
        self.param_sha256 = _sha256_file(param_path)
        self.bin_sha256 = _sha256_file(bin_path)
        self.model_sha256 = self.param_sha256
        self.sha_verified = bool(
            param_sha256 and bin_sha256
            and self.param_sha256
            and self.bin_sha256
            and self.param_sha256.lower() == param_sha256.lower()
            and self.bin_sha256.lower() == bin_sha256.lower())
        self.class_names_source = (
            "labelmap" if class_names else "none")
        self.confidence_threshold = confidence_threshold
        self.class_names = tuple(class_names)
        self.iou_threshold = iou_threshold
        # v1.10.0: expensive inference (NCNN on armv7) — the
        # worker may reuse its last result on a byte-identical
        # frame, same as the ONNX detector (app/detector.py).
        self.reuse_on_identical_frame = True
        log.info(
            "ncnn detector ready (in=%s out=%s, %dx%d)",
            self._in_blob, self._out_blob, self._in_w, self._in_h,
        )

    def detect(self, frame: np.ndarray) -> list[Detection]:
        h0, w0 = frame.shape[:2]
        blob, scale, pad_x, pad_y = _letterbox(frame, self._in_w, self._in_h)
        ex = self._net.create_extractor()
        # Mat(batch, batch_index=0) — the construction pnnx-generated
        # code uses. Mat(blob[0]) reports the same dims but copies the
        # buffer in (h, w, c) order, silently scrambling the image
        # (measured 2026-10-24: correct 0.698 vs scrambled ~0.006).
        ex.input(self._in_blob, self._ncnn.Mat(blob, batch_index=0))
        _ret, out_mat = ex.extract(self._out_blob)
        # Mat.numpy() is the binding's own conversion (the same one
        # pnnx-generated code uses); np.asarray(Mat) reads the buffer
        # with different dimension semantics and scrambles the layout.
        out = np.asarray(out_mat.numpy(), dtype=np.float32)
        # NCNN output is the ONNX (4 + nc, N) layout without the batch
        # dim; decode below is the OnnxDetector decode, verbatim.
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
