"""Resolve optional per-slot model overrides using the existing verified loader."""

import json
from pathlib import Path
import re

from detector import make_detector


SLOTS = ("primary", "secondary")
MODEL_MANIFEST = Path("/share/animal_detector/camera-models.json")


def load_camera_models(config, shared_detector, manifest=MODEL_MANIFEST):
    """Return slot detectors and load errors. Missing slots use the shared model."""
    detectors = dict.fromkeys(SLOTS, shared_detector)
    errors = {}
    if not config.get("use_home_model", True):
        return detectors, errors
    manifest = Path(manifest)
    try:
        settings = json.loads(manifest.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return detectors, errors
    except (OSError, ValueError) as error:
        return detectors, {"manifest": str(error)}
    if (not isinstance(settings, dict) or settings.get("schema") != 1
            or not isinstance(settings.get("models"), dict)
            or set(settings["models"]) - set(SLOTS)):
        return detectors, {"manifest": "Invalid camera model manifest"}
    for slot, entry in settings["models"].items():
        try:
            filename = entry["filename"]
            sha256 = entry["sha256"]
            if (not isinstance(filename, str)
                    or re.fullmatch(r"[a-zA-Z0-9_-]+\.onnx", filename) is None
                    or not isinstance(sha256, str)
                    or re.fullmatch(r"[0-9a-f]{64}", sha256) is None):
                raise ValueError("Invalid model filename or SHA-256")
            input_size = entry.get("input_size")
            if input_size is not None and (type(input_size) is not int or input_size <= 0):
                raise ValueError("Invalid camera model input size")
            path = manifest.parent / filename
            detector, mode = make_detector({
                **config, "model_path": str(path), "model_sha256": sha256,
                "labelmap_path": "", "_model_fallback_reason": "",
                "motion_enabled": False,
            })
            if mode != "model":
                raise ValueError(getattr(detector, "model_error", None)
                                 or "Camera model failed to load")
            if input_size is not None:
                if (getattr(detector, "_in_w", None), getattr(detector, "_in_h", None)) != (input_size, input_size):
                    raise ValueError("Camera model input does not match the manifest")
                detector.camera_input_size = input_size
            if "bearded_dragon" not in detector.class_names:
                raise ValueError("Camera model has no bearded_dragon class")
        except (KeyError, TypeError, ValueError) as error:
            errors[slot] = str(error)
        else:
            detectors[slot] = detector
    return detectors, errors
