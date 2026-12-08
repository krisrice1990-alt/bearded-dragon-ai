"""Train and export a single-class YOLO model independently for each camera."""
import argparse
import hashlib
import json
import math
import shutil
import sys
import traceback
from pathlib import Path


def validate(root, seen):
    from PIL import Image

    for split in ("train", "val", "test"):
        images = root / "images" / split
        labels = root / "labels" / split
        positives = negatives = 0
        stems = set()
        for image in sorted(images.glob("*")):
            if image.suffix.lower() not in {".jpg", ".jpeg", ".png"}:
                continue
            stem = image.stem.casefold()
            if stem in stems:
                raise ValueError(f"More than one image shares the label stem {image.stem} in {images}")
            stems.add(stem)
            with Image.open(image) as decoded:
                decoded.load()
                fingerprint = hashlib.sha256(
                    str(decoded.size).encode() + decoded.convert("RGB").tobytes()
                ).digest()
            if fingerprint in seen:
                raise ValueError(f"Duplicate image: {image} matches {seen[fingerprint]}")
            seen[fingerprint] = image
            label = labels / (image.stem + ".txt")
            if not label.is_file():
                raise ValueError(f"Missing label {label}; use an empty file for an empty frame.")
            rows = [line.split() for line in label.read_text(encoding="utf-8-sig").splitlines()
                    if line.strip()]
            for row in rows:
                if len(row) != 5:
                    raise ValueError(f"Expected YOLO class and four coordinates in {label}")
                cls, *coords = row
                x, y, width, height = map(float, coords)
                if (cls != "0" or not all(math.isfinite(v) for v in (x,y,width,height))
                    or min(width,height) <= 0 or x-width/2 < -1e-6 or x+width/2 > 1.000001
                    or y-height/2 < -1e-6 or y+height/2 > 1.000001):
                    raise ValueError(f"Invalid class or box in {label}")
            positives += bool(rows)
            negatives += not rows
        if not positives or not negatives:
            raise ValueError(f"{images} needs boxed and confirmed-empty examples.")
        print(f"{root.name} {split}: {positives} boxed, {negatives} empty", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("datasets", type=Path, nargs="+", help="Separate YOLO dataset folders, one per camera")
    parser.add_argument("--output", type=Path, required=True, help="New output folder")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--epochs", type=int, default=100)
    parser.add_argument("--size", type=int, default=960)
    parser.add_argument("--camera-size", action="append", default=[], metavar="FOLDER=PIXELS")
    parser.add_argument("--batch", type=int, default=4)
    parser.add_argument("--preflight", action="store_true")
    args = parser.parse_args()
    if args.epochs < 1 or args.batch < 2 or args.size < 64 or args.size % 32:
        parser.error("Use at least one epoch, a batch of at least two, and a size divisible by 32.")
    roots = [path.resolve() for path in args.datasets]
    if len({root.name.casefold() for root in roots}) != len(roots):
        parser.error("Give every camera folder a distinct name.")
    sizes = {}
    for entry in args.camera_size:
        name, separator, value = entry.rpartition("=")
        if not separator or name not in {root.name for root in roots} or name in sizes:
            parser.error(f"Use one size override per camera folder: {entry}")
        try:
            size = int(value)
        except ValueError:
            parser.error(f"Invalid camera size: {entry}")
        if size < 64 or size % 32:
            parser.error(f"Camera size must be divisible by 32 and at least 64: {entry}")
        sizes[name] = size
    try:
        seen = {}
        for root in roots:
            validate(root, seen)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    if args.preflight:
        return
    import torch
    if args.device == "cuda" and (not torch.version.cuda or not torch.cuda.is_available()):
        parser.error("NVIDIA CUDA is unavailable. Check the driver and runtime or select CPU.")
    device = 0 if args.device == "cuda" else "cpu"
    output = args.output.resolve()
    output.mkdir(parents=True)
    failed = False
    for root in roots:
        size = sizes.get(root.name, args.size)
        try:
            train_camera(root, output, size, device, args.epochs, args.batch)
        except Exception as exc:
            failed = True
            print(f"{root.name}: training failed: {exc}", file=sys.stderr, flush=True)
            traceback.print_exc()
    if failed:
        raise SystemExit(1)


def train_camera(root, output, size, device, epochs, batch):
    import numpy as np
    import onnxruntime as ort
    from ultralytics import YOLO

    folder = output / root.name
    folder.mkdir()
    data = folder / "data.yaml"
    # JSON is valid YAML; quoting paths also handles Windows drive letters and spaces.
    data.write_text(json.dumps({"path": root.as_posix(), "train": "images/train",
                                "val": "images/val", "test": "images/test",
                                "names": {0: "bearded_dragon"}}), encoding="utf-8")
    print(f"Training {root.name} on {device}", flush=True)
    model = YOLO("yolov8n.yaml")
    model.train(data=str(data), epochs=epochs, imgsz=size,
                batch=batch, device=device, pretrained=False, workers=0,
                project=str(folder), name="fit", plots=False, amp=False)
    best = YOLO(str(folder / "fit" / "weights" / "best.pt"))
    report = best.val(data=str(data), split="test", workers=0, device=device,
                      plots=False, project=str(folder), name="held-out")
    export = Path(best.export(format="onnx", imgsz=size, opset=12,
                              simplify=False, dynamic=False, nms=False, device="cpu"))
    session = ort.InferenceSession(str(export), providers=["CPUExecutionProvider"])
    name = session.get_inputs()[0].name
    output_tensor, = session.run(None, {name: np.zeros((1, 3, size, size), dtype=np.float32)})
    if output_tensor.ndim != 3 or output_tensor.shape[:2] != (1, 5) or not np.isfinite(output_tensor).all():
        raise RuntimeError("Unexpected ONNX output for the detector's single-class decoder")
    model_file = folder / "bearded_dragon.onnx"
    shutil.copy2(export, model_file)
    (folder / "bearded_dragon.txt").write_text("bearded_dragon\n", encoding="ascii")
    source_key = root / "source-key.txt"
    (folder / "evaluation.json").write_text(json.dumps({
        "camera": root.name, "input_size": size,
        "source_key": source_key.read_text(encoding="ascii") if source_key.is_file() else "",
        "test_map50": report.box.map50, "test_map50_95": report.box.map,
        "sha256": hashlib.sha256(model_file.read_bytes()).hexdigest(),
    }, indent=2), encoding="utf-8")
    print(f"{root.name}: model and held-out evaluation saved in {folder}", flush=True)


if __name__ == "__main__":
    main()
