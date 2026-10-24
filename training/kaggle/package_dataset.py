"""Stage + validate the assembled dataset for upload as a PRIVATE Kaggle dataset.

Copies dataset/combined/ into a staging dir, rewrites data.yaml without the
local absolute path, validates image/label pairing and label sanity, and
writes dataset-metadata.json for `kaggle datasets create`.

This script never calls the Kaggle API itself — creating/versioning the
dataset needs your kaggle.json and is a training-day step (see
DATASET_PACKAGING.md).

Usage:
  python package_dataset.py [--owner your-kaggle-username]
                            [--src <dataset-dir>]
                            [--staging <staging-dir>]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(os.path.dirname(HERE))
DEFAULT_SRC = os.path.join(REPO, "dataset", "combined")
DEFAULT_STAGING = os.path.join(HERE, "staging", "animal-detector-dataset")

IMG_EXTS = (".jpg", ".jpeg", ".png")
SPLITS = (("train", "train"), ("val", "valid"), ("test", "test"))  # yaml key -> dir


def fail(msg: str) -> int:
    print(f"ERROR: {msg}", file=sys.stderr)
    return 1


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=DEFAULT_SRC)
    ap.add_argument("--staging", default=DEFAULT_STAGING)
    ap.add_argument("--owner", default="your-kaggle-username",
                    help="Kaggle username for the dataset id (default: the owner's)")
    args = ap.parse_args()

    import yaml

    src_yaml_path = os.path.join(args.src, "data.yaml")
    if not os.path.isfile(src_yaml_path):
        return fail(f"missing {src_yaml_path} — run dataset assembly first")
    with open(src_yaml_path) as f:
        src_yaml = yaml.safe_load(f)
    names = src_yaml["names"]
    if isinstance(names, dict):
        names = [names[i] for i in sorted(names)]
    n_classes = len(names)
    print(f"classes ({n_classes}): {names}")

    # ---- validate the source tree ----
    total_images = 0
    totals: dict[str, int] = {}
    for yaml_key, dirname in SPLITS:
        img_dir = os.path.join(args.src, dirname, "images")
        lbl_dir = os.path.join(args.src, dirname, "labels")
        if not os.path.isdir(img_dir) or not os.path.isdir(lbl_dir):
            return fail(f"split '{dirname}': missing images/ or labels/ under {args.src}")
        images = sorted(p for p in os.listdir(img_dir)
                        if p.lower().endswith(IMG_EXTS))
        labels = sorted(p for p in os.listdir(lbl_dir) if p.endswith(".txt"))
        img_stems = {os.path.splitext(p)[0] for p in images}
        lbl_stems = {os.path.splitext(p)[0] for p in labels}
        if img_stems != lbl_stems:
            only_img = sorted(img_stems - lbl_stems)[:5]
            only_lbl = sorted(lbl_stems - img_stems)[:5]
            return fail(f"split '{dirname}': image/label mismatch. "
                        f"images without labels: {only_img}; labels without images: {only_lbl}")
        # full label sanity scan (small set — cheap)
        boxes = 0
        for lf in labels:
            with open(os.path.join(lbl_dir, lf)) as fh:
                for lineno, line in enumerate(fh, 1):
                    parts = line.split()
                    if len(parts) != 5:
                        return fail(f"{dirname}/labels/{lf}:{lineno}: expected 5 fields")
                    cid = int(parts[0])
                    coords = [float(x) for x in parts[1:]]
                    if not 0 <= cid < n_classes:
                        return fail(f"{dirname}/labels/{lf}:{lineno}: class id {cid} out of range")
                    if not all(0.0 <= c <= 1.0 for c in coords):
                        return fail(f"{dirname}/labels/{lf}:{lineno}: coord outside [0,1]")
                    boxes += 1
        totals[dirname] = boxes
        total_images += len(images)
        print(f"{dirname}: {len(images)} images, {len(labels)} label files, {boxes} boxes")
    print(f"total: {total_images} images — validation OK")

    # ---- stage ----
    if os.path.exists(args.staging):
        shutil.rmtree(args.staging)
    os.makedirs(args.staging)
    for _, dirname in SPLITS:
        shutil.copytree(os.path.join(args.src, dirname),
                        os.path.join(args.staging, dirname))

    staged_yaml = {
        "train": "train/images",
        "val": "valid/images",
        "test": "test/images",
        "names": {i: n for i, n in enumerate(names)},
    }
    with open(os.path.join(args.staging, "data.yaml"), "w") as f:
        yaml.safe_dump(staged_yaml, f, sort_keys=False)

    metadata = {
        "title": "Animal Detector Dataset",
        "id": f"{args.owner}/animal-detector-dataset",
        "licenses": [{"name": "other"}],
    }
    with open(os.path.join(args.staging, "dataset-metadata.json"), "w") as f:
        json.dump(metadata, f, indent=2)

    with open(os.path.join(args.staging, "README.md"), "w") as f:
        f.write("# Animal Detector Dataset (PRIVATE)\n\n"
                "Labeled camera photos for training the Home Assistant "
                "animal-detector add-on.\n\n"
                "**PRIVATE — contains photos from a home. Never make this "
                "dataset public.**\n\n"
                "Contents: YOLO-format images + labels in train/valid/test "
                "splits, data.yaml with class names.\n\n"
                "Sources: the owner's own enclosure-camera photos, plus a "
                "bootstrap subset from the NTU bearded-dragon dataset "
                "(CC BY 4.0, NTU — attribution per its Zenodo record) "
                "filtered to the classes in data.yaml.\n")

    size_mb = sum(os.path.getsize(os.path.join(d, fn))
                  for d, _, fns in os.walk(args.staging) for fn in fns) / 1e6
    print(f"\nstaged at {args.staging} ({size_mb:.1f} MB)")
    print("\nNext steps (training day, needs ~/.kaggle/kaggle.json):")
    print(f"  kaggle datasets create -p {args.staging} --dir-mode zip")
    print("  -> then open the dataset page and CONFIRM it says Private.")
    print("Updates later:")
    print(f"  kaggle datasets version -p {args.staging} -m \"<what changed>\" --dir-mode zip")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
