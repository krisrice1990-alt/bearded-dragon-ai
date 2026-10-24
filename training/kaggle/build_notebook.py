"""Generate animal_detector_kaggle.ipynb (reproducible — edit here, regenerate).

The notebook mirrors training/train.py's proven settings, but runs on Kaggle's
free GPU against the private Kaggle dataset instead of the local prepared tree.
"""
import json
import os

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                   "animal_detector_kaggle.ipynb")

md_1 = '''# Animal Detector — YOLOv8n training (Kaggle)

Trains the detector for the Home Assistant animal-detector add-on. Works for any
animal: the classes come from the dataset you attach, and the add-on loads the
resulting model file + its embedded class names.

## Before you run
1. Settings (right side): **Accelerator = GPU T4 x1**, **Internet = ON** (needed once to pin ultralytics + onnxruntime and fetch the base weights, unless yolov8n.pt is bundled in the dataset).
2. Add data: attach the private **animal-detector-dataset** (images + YOLO labels + data.yaml).
3. Run all cells top to bottom. The notebook is resume-safe: an interrupted run continues from `last.pt`; a finished run is skipped on re-run.

## After the run
Outputs in `/kaggle/working` (notebook Output tab): **best.onnx** (the one the add-on loads), best.pt, run_summary.json (metrics + ONNX SHA-256). Download best.onnx, verify its SHA-256 matches run_summary.json, and place it in the add-on's model folder.'''

code_config = '''# ---- Config (env overrides for local validation; defaults are Kaggle) ----
import os, json, sys

CFG = {
    "epochs":       int(os.environ.get("EPOCHS", "100")),
    "imgsz":        int(os.environ.get("IMGSZ", "640")),
    "batch":        int(os.environ.get("BATCH", "16")),
    "seed":         0,
    "run_name":     os.environ.get("RUN_NAME", "animal_detector"),
    "base_weights": os.environ.get("BASE_WEIGHTS", "yolov8n.pt"),
    "working":      os.environ.get("WORKING_DIR", "/kaggle/working"),
    "dataset_root": os.environ.get("DATASET_ROOT", ""),  # "" = auto-find under /kaggle/input
}
os.makedirs(CFG["working"], exist_ok=True)
print(json.dumps(CFG, indent=2))'''

code_deps = '''# ---- Dependencies (pinned to the version the pipeline was proven with) ----
import subprocess

ULTRALYTICS_PIN = "8.4.183"

def _ultralytics_ok():
    try:
        import ultralytics
        return ultralytics.__version__ == ULTRALYTICS_PIN
    except Exception:
        return False

if not _ultralytics_ok():
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q",
                           "ultralytics==" + ULTRALYTICS_PIN])

# onnxruntime is needed for the final ONNX export; v1 of the Kaggle run
# failed in the export cell with ModuleNotFoundError because it was never
# installed. 1.31.0 verified (2026-10-24) to ship py3.13 manylinux wheels.
ONNXRUNTIME_PIN = "1.31.0"

def _onnxruntime_ok():
    try:
        import onnxruntime
        return onnxruntime.__version__ == ONNXRUNTIME_PIN
    except Exception:
        return False

if not _onnxruntime_ok():
    subprocess.check_call([sys.executable, "-m", "pip", "install", "-q",
                           "onnxruntime==" + ONNXRUNTIME_PIN])

import torch, ultralytics, onnxruntime
print("ultralytics", ultralytics.__version__)
print("torch", torch.__version__)
print("onnxruntime", onnxruntime.__version__)

ON_KAGGLE = "KAGGLE_KERNEL_RUN_TYPE" in os.environ
if torch.cuda.is_available():
    print("GPU:", torch.cuda.get_device_name(0))
    DEVICE = 0
else:
    DEVICE = "cpu"
    if ON_KAGGLE:
        raise RuntimeError("No GPU on Kaggle - set Settings > Accelerator to 'GPU T4 x1' and re-run. "
                           "A 100-epoch CPU run would take many hours.")
    print("WARNING: no GPU - fine for a local smoke test, far too slow for a real run.")'''

code_dataset = '''# ---- Locate the attached dataset and build a runtime data.yaml ----
import glob, random
import yaml

def find_dataset_root():
    if CFG["dataset_root"]:
        return CFG["dataset_root"]
    hits = sorted(glob.glob("/kaggle/input/**/data.yaml", recursive=True), key=len)
    if not hits:
        raise FileNotFoundError("No data.yaml under /kaggle/input - attach the private "
                                "animal-detector dataset to this notebook (Add Data) and re-run.")
    return os.path.dirname(hits[0])

DS_ROOT = find_dataset_root()
with open(os.path.join(DS_ROOT, "data.yaml")) as f:
    SRC_YAML = yaml.safe_load(f)
NAMES = SRC_YAML["names"]
if isinstance(NAMES, dict):
    NAMES = [NAMES[i] for i in sorted(NAMES)]
print("dataset root:", DS_ROOT)
print("classes:", NAMES)

def _count(split_key, default_dir):
    rel = SRC_YAML.get(split_key, default_dir)
    img_dir = os.path.join(DS_ROOT, rel)
    imgs = [p for p in glob.glob(os.path.join(img_dir, "*"))
            if p.lower().endswith((".jpg", ".jpeg", ".png"))]
    lbls = glob.glob(img_dir.replace(os.sep + "images", os.sep + "labels") + os.sep + "*.txt")
    print(f"{split_key}: {rel} -> {len(imgs)} images, {len(lbls)} label files")
    if not imgs:
        raise RuntimeError(f"split '{split_key}' has no images at {rel} - dataset layout problem.")
    return rel

_count("train", "train/images")
_count("val", "valid/images")
_count("test", "test/images")

# spot-check label sanity: 5 fields, class id in range, coords normalized
label_files = glob.glob(os.path.join(DS_ROOT, "**", "labels", "*.txt"), recursive=True)
random.seed(0)
for path in random.sample(label_files, min(25, len(label_files))):
    for line in open(path):
        parts = line.split()
        if len(parts) != 5:
            raise ValueError("bad label line in %s: %r" % (path, line))
        cid = int(parts[0])
        coords = [float(x) for x in parts[1:]]
        assert 0 <= cid < len(NAMES), "class id %d out of range in %s" % (cid, path)
        assert all(0.0 <= c <= 1.0 for c in coords), "coord out of [0,1] in %s" % path
print("label spot-check OK")

RUNTIME_YAML = os.path.join(CFG["working"], "data_runtime.yaml")
runtime_cfg = {
    "path": DS_ROOT,
    "train": SRC_YAML.get("train", "train/images"),
    "val": SRC_YAML.get("val", "valid/images"),
    "test": SRC_YAML.get("test", "test/images"),
    "names": {i: n for i, n in enumerate(NAMES)},
}
with open(RUNTIME_YAML, "w") as f:
    yaml.safe_dump(runtime_cfg, f, sort_keys=False)
print("runtime data.yaml ->", RUNTIME_YAML)'''

code_weights = '''# ---- Base weights: prefer a copy bundled in the dataset, else download ----
def find_base_weights():
    hits = glob.glob("/kaggle/input/**/" + CFG["base_weights"], recursive=True)
    return hits[0] if hits else CFG["base_weights"]

BASE_WEIGHTS = find_base_weights()
print("base weights:", BASE_WEIGHTS)'''

code_train = '''# ---- Train (idempotent: finished runs are skipped; interrupted ones resume) ----
from ultralytics import YOLO

RUN_DIR = os.path.join(CFG["working"], "runs", CFG["run_name"])
BEST_PT = os.path.join(RUN_DIR, "weights", "best.pt")
LAST_PT = os.path.join(RUN_DIR, "weights", "last.pt")
SUMMARY_PATH = os.path.join(CFG["working"], "run_summary.json")

if os.path.isfile(BEST_PT):
    print("Finished run found at", BEST_PT, "- skipping training.")
    print("Delete the run directory to force a retrain.")
elif os.path.isfile(LAST_PT):
    print("Resuming interrupted run from", LAST_PT)
    YOLO(LAST_PT).train(resume=True)
else:
    model = YOLO(BASE_WEIGHTS)
    model.train(
        data=RUNTIME_YAML,
        epochs=CFG["epochs"], imgsz=CFG["imgsz"], batch=CFG["batch"],
        project=os.path.join(CFG["working"], "runs"), name=CFG["run_name"],
        exist_ok=True, seed=CFG["seed"], deterministic=True,
        device=DEVICE, plots=True, verbose=True,
    )
print("best weights:", BEST_PT, os.path.getsize(BEST_PT), "bytes")'''

code_export = '''# ---- Evaluate on the test split, export ONNX, fingerprint it ----
import hashlib, shutil
import onnxruntime as ort
from ultralytics import YOLO

model = YOLO(BEST_PT)
metrics = model.val(data=RUNTIME_YAML, split="test", imgsz=CFG["imgsz"])
test_map50 = float(metrics.box.map50)
test_map = float(metrics.box.map)
print("test mAP50: %.3f   mAP50-95: %.3f" % (test_map50, test_map))

onnx_src = model.export(format="onnx", imgsz=CFG["imgsz"], simplify=True)
FINAL_ONNX = os.path.join(CFG["working"], "best.onnx")
shutil.copyfile(onnx_src, FINAL_ONNX)
shutil.copyfile(BEST_PT, os.path.join(CFG["working"], "best.pt"))

with open(FINAL_ONNX, "rb") as f:
    sha256 = hashlib.sha256(f.read()).hexdigest()

# the add-on reads class names from the ONNX metadata - prove they're embedded
sess = ort.InferenceSession(FINAL_ONNX, providers=["CPUExecutionProvider"])
meta = sess.get_modelmeta().custom_metadata_map
print("ONNX input:", sess.get_inputs()[0].shape)
print("ONNX names metadata:", meta.get("names"))
assert meta.get("names"), "class names missing from ONNX metadata - add-on cannot label detections"

summary = {
    "classes": NAMES,
    "test_map50": round(test_map50, 4),
    "test_map50_95": round(test_map, 4),
    "onnx_file": "best.onnx",
    "onnx_sha256": sha256,
    "onnx_bytes": os.path.getsize(FINAL_ONNX),
    "epochs": CFG["epochs"], "imgsz": CFG["imgsz"], "batch": CFG["batch"],
    "ultralytics": ultralytics.__version__,
}
with open(SUMMARY_PATH, "w") as f:
    json.dump(summary, f, indent=2)
print(json.dumps(summary, indent=2))
print("\\nDownload best.onnx from this notebook's Output and place it in the add-on's model folder.")'''

md_final = '''## After the run

1. In the notebook **Output** tab, download **best.onnx**, **best.pt**, and **run_summary.json**.
2. Verify the download is intact: `sha256sum best.onnx` must match `onnx_sha256` in run_summary.json.
3. Copy best.onnx into the add-on's model folder. Record the SHA-256 in the add-on config so it can self-check.
4. Keep best.pt — it is needed for AI-assisted re-labeling and future fine-tunes (retraining loop).
5. Check the test metrics in run_summary.json before shipping: this is the honest quality gate.'''

def md_cell(src):
    return {"cell_type": "markdown", "metadata": {}, "source": src.splitlines(True)}

def code_cell(src):
    return {"cell_type": "code", "metadata": {}, "execution_count": None,
            "outputs": [], "source": src.splitlines(True)}

nb = {
    "nbformat": 4,
    "nbformat_minor": 5,
    "metadata": {
        "kernelspec": {"display_name": "Python 3", "language": "python", "name": "python3"},
        "language_info": {"name": "python", "version": "3"},
    },
    "cells": [
        md_cell(md_1),
        code_cell(code_config),
        code_cell(code_deps),
        code_cell(code_dataset),
        code_cell(code_weights),
        code_cell(code_train),
        code_cell(code_export),
        md_cell(md_final),
    ],
}

with open(OUT, "w") as f:
    json.dump(nb, f, indent=1)
print("wrote", OUT, "with", len(nb["cells"]), "cells")
