#!/usr/bin/env python3
"""Migrate the bearded-dragon-ai bootstrap Kaggle dataset from the old
2-class registry to the frozen merged registry, on a COPY only.

Old registry (what 1.12.35's sync guard refuses):
    0 bearded_dragon
    1 heating_lamp

New frozen merged registry (1.12.35, learn.CLASSES / feedback.TEACH_CLASSES):
    0 bearded_dragon
    1 rock
    2 stick
    3 basket
    4 cinder_block
    5 dish

Why this migration exists, in one paragraph: class ids are positional.
If the old dataset were uploaded unchanged under the new registry,
every old class-1 "heating_lamp" box would be read as class-1 "rock".
That is silent mis-labelling at dataset scale. The only safe change
is to strip the lamp lines, because dragon stays class 0 in both
registries, so dragon lines need no remapping at all.

What the script does, and does NOT do:
  * Operates on a local dataset tree copy only. It never touches the
    input tree (read-only), never contacts Kaggle, never uploads
    anything, never creates a Kaggle dataset version. Uploading the
    migrated tree as a new version of the SAME private dataset is a
    separate, owner-run step (see README.md).
  * Dry-run by default: with no --apply, it writes NO output tree,
    only a report (stdout JSON + optional --report file).
  * With --apply, it writes a migrated tree to --output and, by
    default, moves lamp-only (emptied) images to a quarantine
    directory, NOT into the training tree. See "Emptied images" below.
  * Fails loudly (non-zero exit, no partial output) on: wrong
    data.yaml names, unpaired image/label stems, malformed label
    lines, class ids other than 0/1, coordinates outside [0, 1],
    or a missing split. It never guesses, never remaps, never
    silently drops a file.

Emptied images (the decision that matters most):
  An image whose label file contained ONLY lamp lines becomes an
  empty label file after stripping. In YOLO format an empty label
  file means "no taught object in this image" -- it is a NEGATIVE,
  not a neutral file. Keeping it as a negative is only valid if a
  human has confirmed that no dragon and no cage object is visible
  in that picture. The label file alone cannot prove that: the old
  annotation was lamp-only by design, not an exhaustive survey of
  the frame, and a dragon frame whose only box was a lamp box would
  become a false "no dragon" negative -- the worst training signal,
  because it teaches the model to suppress dragon.
  Therefore the DEFAULT is: exclude emptied images from the
  migrated training tree and quarantine them (image + original
  label, plus a list in the report) for review. Nothing is deleted;
  the input tree is untouched and the quarantine preserves the
  originals for a later, reviewed decision.
  To keep emptied images as explicit negatives instead, pass BOTH
  --keep-emptied-as-negative AND --confirm-reviewed-emptied.
  The second flag is the human attestation that every emptied
  image was reviewed and contains no dragon and no cage object.
  Without it, the script refuses to keep emptied images, rather
  than silently writing negatives. When kept, every emptied stem
  is listed in the report under "emptied_kept_as_negative" so the
  negative set is auditable, never hidden.

Images that had dragon + lamp lines are kept with the dragon line
only. That is safe: lamp is no longer a class, so "lamp absent"
is not a claim about any taught class, and the dragon positive
is unchanged.

Expected input layout (the Kaggle download layout):
    <input>/
      data.yaml
      train/images/*.jpg|jpeg|png
      train/labels/*.txt
      valid/images/...
      valid/labels/...
      test/images/...
      test/labels/...
    dataset-metadata.json and README.md at the root, if present,
    are copied unchanged (except data.yaml, which is rewritten).

Validation replicated here is the same contract as 1.12.35
app/kaggle_cycle.py::_validate_tree: per split, image stems and
label stems must pair exactly; every label line must be 5 fields
"<class> <cx> <cy> <w> <h>"; class id in range; coordinates in
[0, 1]. The migrated tree is re-validated with the new registry
(6 classes) before the script reports success, and data.yaml
names are checked to equal the new registry, in order -- the
same check sync_cumulative_dataset performs when it refuses an
unmigrated dataset.

Usage:
    python3 migrate_bootstrap.py --input /path/to/downloaded-dataset \
        --output /path/to/migrated-dataset
    # dry-run report only; nothing is written.
    python3 migrate_bootstrap.py --input ... --output ... --apply \
        --report migration-report.json
    # writes the migrated tree + quarantine, and the report.

Stdlib only. No network. No Kaggle CLI. No credentials read.
"""

import argparse
import hashlib
import json
import os
import shutil
import sys

OLD_NAMES = ["bearded_dragon", "heating_lamp"]
NEW_NAMES = ["bearded_dragon", "rock", "stick", "basket",
             "cinder_block", "dish"]
OLD_LAMP_CLASS = 1
OLD_DRAGON_CLASS = 0
SPLITS = ("train", "valid", "test")
IMAGE_EXTS = (".jpg", ".jpeg", ".png")


class MigrationError(Exception):
    """Fail loudly: abort before writing any partial output."""


def parse_data_yaml_names(path):
    """Same parsing as 1.12.35 kaggle_cycle._parse_data_yaml_names."""
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    names = {}
    in_names = False
    for line in text.splitlines():
        if line.strip() == "names:":
            in_names = True
            continue
        if in_names:
            stripped = line.strip()
            if not stripped or ":" not in stripped:
                continue
            idx, _, name = stripped.partition(":")
            try:
                names[int(idx.strip())] = name.strip()
            except ValueError:
                continue
    if not names:
        return None
    return [names[i] for i in sorted(names)]


def validate_tree(tree_dir, num_classes, label):
    """Replicate kaggle_cycle._validate_tree, raising MigrationError."""
    for split in SPLITS:
        img_dir = os.path.join(tree_dir, split, "images")
        lbl_dir = os.path.join(tree_dir, split, "labels")
        if not os.path.isdir(img_dir) or not os.path.isdir(lbl_dir):
            raise MigrationError(
                f"{label}: dataset tree missing {split} images/labels")
        imgs = {os.path.splitext(n)[0] for n in os.listdir(img_dir)
                if n.lower().endswith(IMAGE_EXTS)}
        lbls = {os.path.splitext(n)[0] for n in os.listdir(lbl_dir)
                if n.endswith(".txt")}
        if imgs != lbls:
            raise MigrationError(
                f"{label}: {split} split: image/label stems do not pair "
                f"({len(imgs)} images, {len(lbls)} labels)")
        for stem in sorted(lbls):
            with open(os.path.join(lbl_dir, stem + ".txt"),
                      encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) != 5:
                        raise MigrationError(
                            f"{label}: {split}/{stem}.txt: label line "
                            f"is not 5-field: {line.strip()!r}")
                    try:
                        cls_i = int(parts[0])
                        vals = [float(p) for p in parts[1:]]
                    except ValueError:
                        raise MigrationError(
                            f"{label}: {split}/{stem}.txt: non-numeric label")
                    if not 0 <= cls_i < num_classes:
                        raise MigrationError(
                            f"{label}: {split}/{stem}.txt: class id "
                            f"out of range: {cls_i}")
                    if any(v < 0.0 or v > 1.0 for v in vals):
                        raise MigrationError(
                            f"{label}: {split}/{stem}.txt: coordinate "
                            f"out of [0, 1]")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def new_data_yaml_text():
    return ("train: train/images\nval: valid/images\n"
            "test: test/images\nnames:\n" + "".join(
                f"  {i}: {name}\n" for i, name in enumerate(NEW_NAMES)))


def migrate(input_dir, output_dir, keep_emptied, confirm_reviewed):
    if not os.path.isdir(input_dir):
        raise MigrationError(f"input directory not found: {input_dir}")
    data_yaml = os.path.join(input_dir, "data.yaml")
    old_names = parse_data_yaml_names(data_yaml)
    if old_names is None:
        raise MigrationError("input data.yaml missing or has no names: "
                             "cannot prove this is the old bootstrap set")
    if old_names != OLD_NAMES:
        raise MigrationError(
            f"input data.yaml names are {old_names}, expected exactly "
            f"{OLD_NAMES} -- refusing to migrate a dataset whose "
            f"registry is not the known old bootstrap registry")

    # Pre-validation against the OLD registry, before any stripping.
    validate_tree(input_dir, len(OLD_NAMES), "input")

    report = {
        "input": os.path.abspath(input_dir),
        "output": os.path.abspath(output_dir) if output_dir else None,
        "old_registry": OLD_NAMES,
        "new_registry": NEW_NAMES,
        "per_split": {},
        "totals": {},
        "emptied_stems": [],
        "emptied_kept_as_negative": [],
        "quarantine_dir": None,
        "validation": "not run",
        "action": "dry-run (no output written)",
    }

    totals = {"images": 0, "lamp_lines_stripped": 0,
              "dragon_lines_kept": 0, "kept": 0, "emptied": 0}
    # First pass: classify every label file, without writing anything.
    plan = {}  # split -> list of (stem, image_name, kept_lines, emptied)
    for split in SPLITS:
        img_dir = os.path.join(input_dir, split, "images")
        lbl_dir = os.path.join(input_dir, split, "labels")
        split_plan = []
        split_counts = {"images": 0, "lamp_lines_stripped": 0,
                        "dragon_lines_kept": 0, "kept": 0, "emptied": 0}
        for name in sorted(os.listdir(img_dir)):
            if not name.lower().endswith(IMAGE_EXTS):
                continue
            stem = os.path.splitext(name)[0]
            with open(os.path.join(lbl_dir, stem + ".txt"),
                      encoding="utf-8") as fh:
                lines = [ln for ln in fh if ln.strip()]
            kept = []
            stripped = 0
            for line in lines:
                parts = line.split()
                cid = int(parts[0])
                if cid == OLD_LAMP_CLASS:
                    stripped += 1
                elif cid == OLD_DRAGON_CLASS:
                    kept.append(line)
                else:
                    # validate_tree already proved this cannot happen
                    # for the old registry; keep the guard anyway.
                    raise MigrationError(
                        f"{split}/{stem}.txt: unexpected class id {cid}")
            emptied = not kept
            split_plan.append((stem, name, kept, emptied))
            split_counts["images"] += 1
            split_counts["lamp_lines_stripped"] += stripped
            split_counts["dragon_lines_kept"] += len(kept)
            if emptied:
                split_counts["emptied"] += 1
                report["emptied_stems"].append(f"{split}/{stem}")
            else:
                split_counts["kept"] += 1
            totals["images"] += 1
            totals["lamp_lines_stripped"] += stripped
            totals["dragon_lines_kept"] += len(kept)
        totals["kept"] += split_counts["kept"]
        totals["emptied"] += split_counts["emptied"]
        report["per_split"][split] = split_counts
        plan[split] = split_plan

    if totals["emptied"] and keep_emptied and not confirm_reviewed:
        raise MigrationError(
            f"{totals['emptied']} image(s) would become empty labels. "
            "Refusing --keep-emptied-as-negative without "
            "--confirm-reviewed-emptied: emptied images must be "
            "human-reviewed and confirmed to contain no dragon and "
            "no cage object before they may be kept as negatives. "
            "Without that flag they are quarantined instead.")

    report["totals"] = totals
    # "kept" above counts non-emptied images. Make the output count
    # explicit so a keep-negative report is never misread as losing
    # the emptied images: output = kept, or kept + emptied if kept
    # as negatives.
    report["totals"]["output_images"] = (
        totals["kept"] + totals["emptied"] if keep_emptied
        else totals["kept"])
    report["recommendation"] = (
        "Default (quarantine emptied images) is recommended: the "
        "old annotation cannot prove an emptied frame contains no "
        "dragon/object, and a false negative teaches the model to "
        "suppress dragon. Review the quarantine, and only then "
        "re-run with --keep-emptied-as-negative "
        "--confirm-reviewed-emptied for the reviewed subset, or "
        "delete the quarantine after review -- never silently "
        "re-add emptied labels to the training tree."
    )
    if keep_emptied:
        report["emptied_kept_as_negative"] = list(report["emptied_stems"])
        report["recommendation"] = (
            "Emptied images kept as explicit negatives ONLY because "
            "--confirm-reviewed-emptied was passed: the operator "
            "attests every listed emptied stem was reviewed and "
            "contains no dragon and no cage object. This list is "
            "the audit record for that decision."
        )
    return plan, report


def apply_plan(input_dir, output_dir, plan, report, keep_emptied):
    if os.path.exists(output_dir):
        raise MigrationError(f"output directory already exists: "
                             f"{output_dir} -- refusing to overwrite")
    quarantine = output_dir + ".quarantine"
    if os.path.exists(quarantine):
        raise MigrationError(f"quarantine directory already exists: "
                             f"{quarantine} -- refusing to overwrite")
    os.makedirs(output_dir)
    for split in SPLITS:
        os.makedirs(os.path.join(output_dir, split, "images"))
        os.makedirs(os.path.join(output_dir, split, "labels"))
    for split, items in plan.items():
        for stem, image_name, kept, emptied in items:
            src_img = os.path.join(input_dir, split, "images", image_name)
            src_lbl = os.path.join(input_dir, split, "labels",
                                   stem + ".txt")
            if emptied and not keep_emptied:
                qdir_img = os.path.join(quarantine, split, "images")
                qdir_lbl = os.path.join(quarantine, split, "labels")
                os.makedirs(qdir_img, exist_ok=True)
                os.makedirs(qdir_lbl, exist_ok=True)
                shutil.copyfile(src_img, os.path.join(qdir_img, image_name))
                shutil.copyfile(src_lbl, os.path.join(qdir_lbl, stem + ".txt"))
                continue
            shutil.copyfile(src_img, os.path.join(
                output_dir, split, "images", image_name))
            with open(os.path.join(output_dir, split, "labels",
                                   stem + ".txt"), "w",
                      encoding="utf-8") as fh:
                fh.writelines(kept)
    with open(os.path.join(output_dir, "data.yaml"), "w",
              encoding="utf-8") as fh:
        fh.write(new_data_yaml_text())
    for extra in ("dataset-metadata.json", "README.md"):
        src = os.path.join(input_dir, extra)
        if os.path.isfile(src):
            shutil.copyfile(src, os.path.join(output_dir, extra))
    report["quarantine_dir"] = os.path.abspath(quarantine) \
        if report["totals"]["emptied"] and not keep_emptied else None
    report["action"] = "applied"
    # Post-validation: the migrated tree must pass the NEW registry.
    validate_tree(output_dir, len(NEW_NAMES), "migrated output")
    if parse_data_yaml_names(os.path.join(output_dir, "data.yaml")) \
            != NEW_NAMES:
        raise MigrationError("migrated data.yaml names do not equal "
                             "the new registry -- aborting")
    report["validation"] = "passed (new 6-class registry)"
    report["migrated_data_yaml_sha256"] = sha256_file(
        os.path.join(output_dir, "data.yaml"))
    return report


def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Migrate bootstrap dataset to merged registry "
                    "(dry-run by default, copy only, no Kaggle).")
    ap.add_argument("--input", required=True,
                    help="downloaded bootstrap dataset directory (read-only)")
    ap.add_argument("--output", required=True,
                    help="migrated dataset directory to write with --apply")
    ap.add_argument("--apply", action="store_true",
                    help="actually write the migrated tree (default: dry-run)")
    ap.add_argument("--keep-emptied-as-negative", action="store_true",
                    help="keep emptied images with empty labels (negatives)")
    ap.add_argument("--confirm-reviewed-emptied", action="store_true",
                    help="attest emptied images were human-reviewed and "
                         "contain no dragon and no cage object")
    ap.add_argument("--report",
                    help="also write the JSON report to this file")
    args = ap.parse_args(argv)
    try:
        plan, report = migrate(args.input, args.output,
                               args.keep_emptied_as_negative,
                               args.confirm_reviewed_emptied)
        if args.apply:
            report = apply_plan(args.input, args.output, plan, report,
                                args.keep_emptied_as_negative)
        else:
            report["validation"] = (
                "dry-run: input validated against old 2-class "
                "registry; migrated tree not written, so new-registry "
                "validation runs only with --apply")
        print(json.dumps(report, indent=2))
        if args.report:
            with open(args.report, "w", encoding="utf-8") as fh:
                json.dump(report, fh, indent=2)
        return 0
    except MigrationError as exc:
        print(f"migration refused: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
