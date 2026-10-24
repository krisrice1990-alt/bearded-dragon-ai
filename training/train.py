"""Train the bearded-dragon detector and export it for the add-on.

Pipeline:
  1. Data: dataset/prepared/data.yaml (NTU set, CC BY 4.0, filtered to
     bearded_dragon + heating_lamp, plus the owner's own labeled photos).
  2. Train YOLOv8n (small, fast, runs on CPU in the add-on container).
  3. Export ONNX — the add-on's OnnxDragonDetector consumes it via
     onnxruntime, so torch never ships in the add-on image.

Usage:
  python training/train.py [--epochs 100] [--imgsz 640] [--smoke]

--smoke runs a tiny 3-epoch pass at 320px purely to prove the pipeline
(data loads, loss moves, weights save, ONNX export works). A smoke model
is NOT good enough to ship and the script says so in its output name.
"""
from __future__ import annotations

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_YAML = os.path.join(ROOT, "dataset", "prepared", "data.yaml")
RUNS_DIR = os.path.join(ROOT, "training", "runs")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=100)
    ap.add_argument("--imgsz", type=int, default=640)
    ap.add_argument("--batch", type=int, default=16)
    ap.add_argument("--smoke", action="store_true",
                    help="3 epochs at 320px to validate the pipeline only")
    ap.add_argument("--weights", default="yolov8n.pt",
                    help="base weights to fine-tune from")
    args = ap.parse_args()

    if args.smoke:
        args.epochs = 3
        args.imgsz = 320

    if not os.path.isfile(DATA_YAML):
        print(f"missing dataset: {DATA_YAML} — run dataset prep first",
              file=sys.stderr)
        return 1

    from ultralytics import YOLO

    name = "dragon_smoke" if args.smoke else "dragon_yolov8n"
    model = YOLO(args.weights)
    result = model.train(
        data=DATA_YAML,
        epochs=args.epochs,
        imgsz=args.imgsz,
        batch=args.batch,
        project=RUNS_DIR,
        name=name,
        exist_ok=True,
        device="cpu",
        verbose=True,
    )
    best = os.path.join(RUNS_DIR, name, "weights", "best.pt")
    print(f"training done. best weights: {best}")

    metrics = model.val(data=DATA_YAML, split="test", imgsz=args.imgsz)
    print(f"test mAP50: {metrics.box.map50:.3f}  mAP50-95: {metrics.box.map:.3f}")

    export_model = YOLO(best)
    onnx_path = export_model.export(format="onnx", imgsz=args.imgsz,
                                    simplify=True)
    print(f"ONNX exported: {onnx_path}")
    if args.smoke:
        print("NOTE: smoke model — pipeline validation only, do not ship.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
