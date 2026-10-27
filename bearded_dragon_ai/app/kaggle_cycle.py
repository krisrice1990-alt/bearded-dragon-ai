"""Kaggle retrain cycle orchestration (Learn on its own).

Runs inside the add-on (never on the HA host's CPU for
training — training happens on Kaggle's GPU via a pushed
script kernel). Stdlib only, plus ``learn``/``evaluate``.

Design corrections baked in (from the train-step research):
- Privacy is set at dataset CREATION (create defaults to
  private, no ``-u`` flag), never at versioning — versions
  inherit it. The cycle verifies ``is_private`` via the
  list JSON before uploading another byte, and aborts
  (fail closed) on any ambiguity.
- ``merge_lessons`` output alone is never a training set.
  The cycle syncs ONE cumulative dataset: download the
  current version, overlay new lessons without overwriting
  a stem, re-validate, rewrite data.yaml, then version.
  The dataset bootstraps itself (v1.12.54, see
  ``ensure_dataset_ready``): a missing dataset is created
  private and seeded with the packaged lessons from the
  app — no PC step — and an old-format dataset (the
  heating_lamp registry) is migrated in the app, stripping
  the lamp lines exactly as the PC migration tool defined.
  The cycle never trains on lessons alone: seeding creates
  the cumulative dataset FIRST, and the same run then
  syncs against it.
- Kernel metadata has no dataset-version field, so a
  kernel trains on whatever version is current when its
  session starts. The cycle therefore polls ``datasets
  status`` until the new version is live BEFORE pushing,
  and the kernel records the staged data.yaml hash + image
  counts in run_summary.json, which the cycle verifies
  after download. A mismatch fails the cycle.
- Attempt 2 is a FULL retrain (API-pushed kernels start
  with an empty working dir — the notebook's resume logic
  does not survive a re-push). Max 2 attempts, then failed.
- Every Kaggle call goes through one injectable
  ``runner(cmd, env)`` (same shape as
  ``learn.test_connection``), so tests never touch Kaggle.
  The real runner runs the CLI inside a temp kaggle.json
  dir (mode 0600, deleted in ``finally``) via
  ``learn.kaggle_token_dir``. All CLI output is scrubbed
  (key -> ``***``) before it is stored or shown.
- The cycle lock lives in learn state (``cycle_running``).
  On any terminal state the lock is cleared in ``finally``.
  If the add-on restarts mid-cycle, the next start marks
  the cycle failed ("interrupted by restart") rather than
  silently resuming a half-known Kaggle state.
"""

from __future__ import annotations

import json
import os
import py_compile
import re
import shutil
import subprocess
import time
from datetime import date

import learn
from evaluate import evaluate_onnx

DATASET_SLUG_SUFFIX = "animal-detector-dataset"
#: The pre-merge bootstrap registry (the dataset the PC route
#: originally seeded). Class ids are positional: 1 was
#: heating_lamp then and is rock now, so an old-format tree
#: must be migrated (lamp lines stripped) before its labels
#: can be read under learn.CLASSES. See _migrate_tree_in_place.
OLD_CLASSES = ["bearded_dragon", "heating_lamp"]
KERNEL_TIMEOUT_S = 14400
POLL_INTERVAL_S = 300
POLL_DEADLINE_S = 21600
VERSION_READY_TIMEOUT_S = 1800
MAX_ATTEMPTS = 2


class CycleError(Exception):
    """A cycle step failed; message is safe to store/show."""


class CliMissing(CycleError):
    """The Kaggle CLI binary is not in this image (armv7)."""


class DatasetMissing(CycleError):
    pass


class PrivacyRefused(CycleError):
    pass


class KernelFailed(CycleError):
    pass


class OutputVerificationError(CycleError):
    pass


def slugify_run_name(day: str, lesson_count: int) -> str:
    """animal-detector-train-YYYYMMDD-NNNlessons (Kaggle slugs
    are lowercase + dashes; the same slug is re-pushed for
    attempt 2, creating a new kernel version)."""
    digits = re.sub(r"\D", "", day)
    return f"animal-detector-train-{digits}-{lesson_count}lessons"


def dataset_ref(username: str) -> str:
    return f"{username}/{DATASET_SLUG_SUFFIX}"


def _default_runner(cmd, env):
    return subprocess.run(cmd, capture_output=True, text=True, env=env)


def _run(runner, cmd, username, key, scrub=True):
    """Run one Kaggle CLI command. A missing CLI binary becomes
    CliMissing (the standard message) instead of a bare
    FileNotFoundError, so a missing verdicts file elsewhere
    in the cycle is never misreported as a missing CLI."""
    with learn.kaggle_token_dir(username, key) as tmpdir:
        env = dict(os.environ)
        env["KAGGLE_CONFIG_DIR"] = tmpdir
        try:
            proc = runner(cmd, env)
        except FileNotFoundError:
            raise CliMissing("Kaggle CLI not found in this image.")
    if scrub:
        proc_stdout = learn.scrub(getattr(proc, "stdout", "") or "", key)
        proc_stderr = learn.scrub(getattr(proc, "stderr", "") or "", key)
    else:
        proc_stdout = getattr(proc, "stdout", "") or ""
        proc_stderr = getattr(proc, "stderr", "") or ""
    return proc, proc_stdout, proc_stderr


def verify_dataset_private(runner, username, key, ref: str) -> bool:
    """True ONLY if the list JSON names this dataset with
    is_private true. Missing entry, missing field, CLI error,
    or unparseable output -> False (fail closed, never upload)."""
    try:
        proc, out, _err = _run(
            runner, ["kaggle", "datasets", "list", "--user", username,
                     "--format", "json"], username, key)
    except CliMissing:
        raise
    except Exception:
        return False
    if getattr(proc, "returncode", 1) != 0:
        return False
    try:
        entries = json.loads(out)
    except ValueError:
        return False
    for entry in entries if isinstance(entries, list) else []:
        if str(entry.get("ref") or "") == ref:
            return entry.get("is_private") is True
    return False


def _dataset_status(runner, username, key, ref: str) -> dict:
    proc, out, _err = _run(
        runner, ["kaggle", "datasets", "status", ref, "--format", "json"],
        username, key)
    if getattr(proc, "returncode", 1) != 0:
        raise CycleError("dataset status check failed")
    try:
        data = json.loads(out)
    except ValueError:
        raise CycleError("dataset status returned unparseable output")
    if not isinstance(data, dict):
        raise CycleError("dataset status returned an unexpected shape")
    return data


def _validate_tree(tree_dir: str) -> None:
    """Same checks as the PC packager, ported to stdlib:
    per split, every image stem has a label file, every label
    has an image, labels are 5-field with a class id in range
    and coords in [0, 1]. Raises CycleError on the first problem."""
    for split in ("train", "valid", "test"):
        img_dir = os.path.join(tree_dir, split, "images")
        lbl_dir = os.path.join(tree_dir, split, "labels")
        if not os.path.isdir(img_dir) or not os.path.isdir(lbl_dir):
            raise CycleError(f"dataset tree missing {split} images/labels")
        imgs = {os.path.splitext(n)[0] for n in os.listdir(img_dir)
                if n.lower().endswith((".jpg", ".jpeg", ".png"))}
        lbls = {os.path.splitext(n)[0] for n in os.listdir(lbl_dir)
                if n.endswith(".txt")}
        if imgs != lbls:
            raise CycleError(
                f"{split} split: image/label stems do not pair "
                f"({len(imgs)} images, {len(lbls)} labels)")
        for stem in sorted(lbls):
            with open(os.path.join(lbl_dir, stem + ".txt"),
                      encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if len(parts) != 5:
                        raise CycleError(
                            f"{split}/{stem}.txt: label line is not 5-field")
                    try:
                        cls_i = int(parts[0])
                        vals = [float(p) for p in parts[1:]]
                    except ValueError:
                        raise CycleError(
                            f"{split}/{stem}.txt: non-numeric label")
                    if not 0 <= cls_i < len(learn.CLASSES):
                        raise CycleError(
                            f"{split}/{stem}.txt: class id out of range")
                    if any(v < 0.0 or v > 1.0 for v in vals):
                        raise CycleError(
                            f"{split}/{stem}.txt: coordinate out of [0, 1]")


def _tree_size(path: str) -> int:
    total = 0
    for root, _dirs, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _data_yaml_text() -> str:
    """The merged-registry data.yaml, byte-identical to what
    merge_lessons writes into a package."""
    return ("train: train/images\nval: valid/images\n"
            "test: test/images\nnames:\n" + "".join(
                f"  {i}: {name}\n"
                for i, name in enumerate(learn.CLASSES)))


def _write_dataset_files(staging_dir: str, ref: str) -> str:
    """data.yaml (same layout merge_lessons writes) +
    dataset-metadata.json + private README. Returns the
    data.yaml SHA-256 the kernel summary must match."""
    yaml_text = _data_yaml_text()
    with open(os.path.join(staging_dir, "data.yaml"), "w",
              encoding="utf-8") as fh:
        fh.write(yaml_text)
    with open(os.path.join(staging_dir, "dataset-metadata.json"), "w",
              encoding="utf-8") as fh:
        json.dump({"title": "Bearded Dragon Detector Dataset", "id": ref,
                   "licenses": [{"name": "other"}]}, fh, indent=2)
    with open(os.path.join(staging_dir, "README.md"), "w",
              encoding="utf-8") as fh:
        fh.write("# Bearded Dragon Detector Dataset\n\nPRIVATE — photos from "
                 "the owner's own camera. Do not make public.\n")
    return learn._sha256(os.path.join(staging_dir, "data.yaml"))


def _count_tree_images(tree_dir: str) -> int:
    total = 0
    for split in ("train", "valid", "test"):
        img_dir = os.path.join(tree_dir, split, "images")
        if os.path.isdir(img_dir):
            total += len([n for n in os.listdir(img_dir)
                          if n.lower().endswith((".jpg", ".jpeg", ".png"))])
    return total


def _migrate_tree_in_place(tree_dir: str) -> dict:
    """Migrate a downloaded OLD-registry tree (a staging copy —
    the dataset on Kaggle is untouched until a version upload)
    to the merged registry, exactly as the PC migration tool
    (tools/bootstrap_migration) defines: strip class-1
    heating_lamp lines; dragon lines need no remapping (class
    0 in both registries). An image left with no lines is
    EXCLUDED from the tree — never kept as an empty-label
    negative, because the old lamp-only annotation cannot
    prove nothing taught is in the frame (the PC tool
    quarantines those images; here they stay in the previous
    dataset version). Anything unexpected — a missing split,
    unpaired stems, a malformed line, a class id other than
    0/1 — raises CycleError: the migration never guesses.
    Returns {"lamp_lines_stripped": n, "emptied_excluded": m}."""
    stripped = 0
    emptied = 0
    for split in ("train", "valid", "test"):
        img_dir = os.path.join(tree_dir, split, "images")
        lbl_dir = os.path.join(tree_dir, split, "labels")
        if not os.path.isdir(img_dir) or not os.path.isdir(lbl_dir):
            raise CycleError(
                f"old-format dataset is missing {split} images/labels "
                "— refusing to migrate it")
        imgs = {os.path.splitext(n)[0] for n in os.listdir(img_dir)
                if n.lower().endswith((".jpg", ".jpeg", ".png"))}
        lbls = {os.path.splitext(n)[0] for n in os.listdir(lbl_dir)
                if n.endswith(".txt")}
        if imgs != lbls:
            raise CycleError(
                f"old-format dataset: {split} split image/label stems "
                "do not pair — refusing to migrate it")
        for stem in sorted(lbls):
            lbl_path = os.path.join(lbl_dir, stem + ".txt")
            with open(lbl_path, encoding="utf-8") as fh:
                lines = [ln for ln in fh if ln.strip()]
            kept = []
            for line in lines:
                parts = line.split()
                if len(parts) != 5:
                    raise CycleError(
                        f"old-format dataset: {split}/{stem}.txt label "
                        "line is not 5-field — refusing to migrate it")
                try:
                    cid = int(parts[0])
                    vals = [float(p) for p in parts[1:]]
                except ValueError:
                    raise CycleError(
                        f"old-format dataset: {split}/{stem}.txt has a "
                        "non-numeric label — refusing to migrate it")
                if cid not in (0, 1):
                    raise CycleError(
                        f"old-format dataset holds an unexpected class "
                        f"id {cid} in {split}/{stem}.txt — refusing to "
                        "guess a migration")
                if any(v < 0.0 or v > 1.0 for v in vals):
                    raise CycleError(
                        f"old-format dataset: {split}/{stem}.txt "
                        "coordinate out of [0, 1] — refusing to migrate it")
                if cid == 1:
                    stripped += 1
                else:
                    kept.append(line)
            if kept:
                with open(lbl_path, "w", encoding="utf-8") as fh:
                    fh.writelines(kept)
            else:
                emptied += 1
                # Exclude the image with its label: an unpaired
                # image would fail the sync's validation, and
                # keeping it beside an empty label is exactly
                # the unproven negative the migration forbids.
                os.remove(lbl_path)
                for name in os.listdir(img_dir):
                    if os.path.splitext(name)[0] == stem:
                        os.remove(os.path.join(img_dir, name))
    with open(os.path.join(tree_dir, "data.yaml"), "w",
              encoding="utf-8") as fh:
        fh.write(_data_yaml_text())
    return {"lamp_lines_stripped": stripped, "emptied_excluded": emptied}


def _create_dataset(seed_dir: str, runner, username: str, key: str) -> None:
    """Create the dataset from a staged tree. Privacy is set
    HERE, at creation: the CLI creates private by default (no
    -u flag — the standing rule in the module docstring), and
    the caller verifies is_private before relying on it."""
    proc, out, err = _run(
        runner, ["kaggle", "datasets", "create", "-p", seed_dir,
                 "--dir-mode", "zip"],
        username, key)
    if getattr(proc, "returncode", 1) != 0:
        raise CycleError(
            "dataset create failed: " + (out + err).strip()[:200])
    if "Dataset creation error" in (out + err):
        # CLI 2.x prints this yet still exits 0 (e.g. the slug
        # is already in use) — never mistake it for a create:
        # the caller would go on to verify and sync against a
        # dataset this run did not seed.
        raise CycleError(
            "dataset create failed: " + (out + err).strip()[:200])


def _provider_package(package_provider) -> str:
    pkg = package_provider() if package_provider is not None else None
    if not pkg or not os.path.isdir(str(pkg)):
        raise CycleError(
            "no training dataset exists yet and there are no "
            "packaged lessons to seed it with — the dataset is "
            "created automatically once lessons are packaged")
    return str(pkg)


def _seed_new_dataset(staging_dir: str, sync_dir: str, ref: str,
                      runner, username: str, key: str,
                      package_provider) -> dict:
    """Create the cumulative dataset, private, seeded with the
    packaged lessons (v1.12.54 — the old PC seeding step, done
    by the app). The seeded tree becomes the sync copy, so the
    same run syncs against it and proceeds to training."""
    pkg = _provider_package(package_provider)
    seed_dir = os.path.join(staging_dir, "seed")
    if os.path.isdir(seed_dir):
        shutil.rmtree(seed_dir)
    shutil.copytree(pkg, seed_dir)
    _validate_tree(seed_dir)
    _write_dataset_files(seed_dir, ref)
    _create_dataset(seed_dir, runner, username, key)
    if not verify_dataset_private(runner, username, key, ref):
        raise PrivacyRefused(
            "the new dataset could not be verified private — "
            "refusing to use it until its privacy can be confirmed")
    if os.path.isdir(sync_dir):
        shutil.rmtree(sync_dir)
    shutil.copytree(seed_dir, sync_dir)
    return {"action": "seeded", "ref": ref, "version": 1,
            "lamp_lines_stripped": 0, "emptied_excluded": 0}


def ensure_dataset_ready(staging_dir: str, runner, username: str,
                         key: str, package_provider=None,
                         upload: bool = False,
                         sleep=time.sleep) -> dict:
    """Bootstrap (v1.12.54): make the cumulative dataset exist
    and be in the merged class registry, so neither a cycle
    nor a sign-in needs a PC step. Downloads the current
    dataset into staging_dir/current (the caller's sync reuses
    that copy) and returns {"action", "ref", "version",
    "lamp_lines_stripped", "emptied_excluded"}:

    - current-format dataset -> action "none".
    - old-format (heating_lamp registry) -> migrated in the
      staging copy (see _migrate_tree_in_place); with
      upload=True the migrated tree is also versioned onto
      the dataset now (the sign-in path — no cycle follows);
      with upload=False the caller's own version step uploads
      it together with the new lessons (the cycle path).
    - dataset exists but holds no images and no readable
      data.yaml (the shell an interrupted create can leave
      behind) -> seeded from the package now, same upload
      split; the next run recognises this state instead of
      mistaking it for a usable dataset.
    - no dataset at all -> created PRIVATE and seeded with
      the package (see _seed_new_dataset), privacy verified
      before returning.
    - a class list that is neither registry -> CycleError.
      Nothing is trained on and nothing is guessed.

    package_provider() returns the packaged-lessons dir to
    seed with, or None when there are no lessons yet."""
    runner = runner or _default_runner
    ref = dataset_ref(username)
    sync_dir = os.path.join(staging_dir, "current")
    # A stale local copy from a crashed run must never be
    # mistaken for the remote state (it could mask a missing
    # dataset), so the download target starts empty.
    if os.path.isdir(sync_dir):
        shutil.rmtree(sync_dir)
    os.makedirs(sync_dir, exist_ok=True)
    proc, _out, _err = _run(
        runner, ["kaggle", "datasets", "download", ref,
                 "--unzip", "-p", sync_dir], username, key)
    if getattr(proc, "returncode", 1) != 0:
        # A failed download is NOT proof the dataset is
        # missing: an auth rejection (the CLI answers its API
        # calls with 401 and prints its auth help) or a network
        # error fails the download exactly the same way, and
        # seeding then tries to CREATE a dataset that already
        # exists — the CLI's own create even reads its internal
        # status check's 401 as "not found" and charges into an
        # upload that can only fail, blaming the create. Probe
        # the status first: a dataset that answers exists, and
        # the honest failure is the download's. Only a probe
        # that also fails (genuinely missing, or auth down —
        # in which case the create surfaces the real error)
        # falls through to seeding.
        try:
            _dataset_status(runner, username, key, ref)
        except CycleError:
            return _seed_new_dataset(staging_dir, sync_dir, ref,
                                     runner, username, key,
                                     package_provider)
        raise CycleError(
            "the training dataset exists but could not be "
            "downloaded — check the Kaggle sign-in and the "
            "connection, then try again (nothing was created "
            "or uploaded): " + (_out + _err).strip()[:200])
    names = _parse_data_yaml_names(os.path.join(sync_dir, "data.yaml"))
    if names == list(learn.CLASSES):
        return {"action": "none", "ref": ref, "version": None,
                "lamp_lines_stripped": 0, "emptied_excluded": 0}
    if names == OLD_CLASSES:
        counts = _migrate_tree_in_place(sync_dir)
        version = None
        if upload:
            version = version_dataset(
                sync_dir, runner, username, key,
                "migrate training dataset to the merged class "
                "registry (from the app)", sleep=sleep)
        return {"action": "migrated", "ref": ref, "version": version,
                **counts}
    if names is None and _count_tree_images(sync_dir) == 0:
        pkg = _provider_package(package_provider)
        shutil.rmtree(sync_dir)
        shutil.copytree(pkg, sync_dir)
        _write_dataset_files(sync_dir, ref)
        version = None
        if upload:
            version = version_dataset(
                sync_dir, runner, username, key,
                "seed training dataset from the app", sleep=sleep)
        return {"action": "seeded", "ref": ref, "version": version,
                "lamp_lines_stripped": 0, "emptied_excluded": 0}
    if names is not None:
        raise CycleError(
            "the training dataset's class list is neither the "
            "old heating_lamp registry nor the merged one "
            f"(found {names}) — it cannot be migrated "
            "automatically, and training on it under the wrong "
            "class names is refused")
    # names unreadable but images present: the shipped cycles
    # accepted this (sync rewrites data.yaml at the end) — the
    # sync's own validation remains the judge.
    return {"action": "none", "ref": ref, "version": None,
            "lamp_lines_stripped": 0, "emptied_excluded": 0}


def bootstrap_text(result: dict | None) -> str | None:
    """Plain sentence naming the bootstrap action a run took,
    for the cycle result and the morning record. None when
    the dataset was already current — nothing to report."""
    if not isinstance(result, dict):
        return None
    action = result.get("action")
    if action == "seeded":
        return ("Seeded the training dataset from the app "
                "— no PC step needed")
    if action == "migrated":
        stripped = int(result.get("lamp_lines_stripped") or 0)
        emptied = int(result.get("emptied_excluded") or 0)
        return ("Migrated the training dataset to the current "
                "classes from the app "
                f"({stripped} heating-lamp labels removed, "
                f"{emptied} lamp-only pictures left out)")
    return None


def sync_cumulative_dataset(staging_dir: str, new_package_dir: str,
                            runner, username: str, key: str) -> dict:
    """Download the current dataset, overlay the new package
    without overwriting a stem, validate, rewrite metadata.
    The dataset is bootstrapped first (ensure_dataset_ready):
    created + seeded when missing, migrated when old-format.
    Returns {ref, data_yaml_sha256, counts, bootstrap}.
    Raises CycleError on any failure — nothing trains."""
    ref = dataset_ref(username)
    boot = ensure_dataset_ready(
        staging_dir, runner, username, key,
        package_provider=lambda: new_package_dir)
    sync_dir = os.path.join(staging_dir, "current")
    # Disk preflight before staging a second full copy: the
    # download + the staged tree + the upload zip need room.
    need = 3 * (_tree_size(sync_dir) + _tree_size(new_package_dir))
    free = shutil.disk_usage(staging_dir).free
    if free < need:
        raise CycleError(
            f"not enough free space to stage the dataset "
            f"(need ~{need} bytes, have {free})")
    merged_dir = os.path.join(staging_dir, "merged")
    if os.path.isdir(merged_dir):
        shutil.rmtree(merged_dir)
    shutil.copytree(sync_dir, merged_dir)
    skipped = 0
    for split in ("train", "valid", "test"):
        for sub in ("images", "labels"):
            src = os.path.join(new_package_dir, split, sub)
            if not os.path.isdir(src):
                continue
            dst = os.path.join(merged_dir, split, sub)
            os.makedirs(dst, exist_ok=True)
            for name in os.listdir(src):
                dest = os.path.join(dst, name)
                if os.path.exists(dest):
                    skipped += 1  # never overwrite an existing stem
                    continue
                shutil.copyfile(os.path.join(src, name), dest)
    _old_names = _parse_data_yaml_names(
        os.path.join(merged_dir, "data.yaml"))
    if _old_names is not None and _old_names != list(learn.CLASSES):
        raise CycleError(
            "bootstrap dataset must be migrated from the "
            "heating_lamp registry to the merged registry "
            f"(found {_old_names}) before any retrain cycle — "
            "migrating means stripping class-1 lamp lines, "
            "re-validating, and creating a new dataset version "
            "on a copy, never training on the old labels under "
            "the new class names")
    _validate_tree(merged_dir)
    data_hash = _write_dataset_files(merged_dir, ref)
    counts = {}
    for split in ("train", "valid", "test"):
        counts[split] = len([
            n for n in os.listdir(os.path.join(merged_dir, split, "images"))
            if n.lower().endswith((".jpg", ".jpeg", ".png"))])
    return {"ref": ref, "data_yaml_sha256": data_hash, "counts": counts,
            "merged_dir": merged_dir, "skipped_existing": skipped,
            "bootstrap": boot}


def version_dataset(merged_dir: str, runner, username: str, key: str,
                    message: str, sleep=time.sleep) -> int:
    """Version the merged tree, then poll status until the new
    version is live. Returns the new version number. The kernel
    is NEVER pushed before this returns — a kernel pushed
    while the version is still processing trains on the
    previous version."""
    ref = dataset_ref(username)
    try:
        old = _dataset_status(runner, username, key, ref)
        old_version = int(old.get("current_version_number") or 0)
    except (CycleError, ValueError, TypeError):
        old_version = 0
    proc, out, err = _run(
        runner, ["kaggle", "datasets", "version", "-p", merged_dir,
                 "-m", message, "--dir-mode", "zip"], username, key)
    if getattr(proc, "returncode", 1) != 0:
        raise CycleError("dataset version failed: " + (out + err).strip()[:200])
    deadline = time.monotonic() + VERSION_READY_TIMEOUT_S
    while True:
        status = _dataset_status(runner, username, key, ref)
        try:
            current = int(status.get("current_version_number") or 0)
        except (ValueError, TypeError):
            current = 0
        if current > old_version:
            return current
        if time.monotonic() >= deadline:
            raise CycleError(
                "new dataset version did not go live in time — "
                "nothing trained on a stale version")
        sleep(60)


def build_kernel_dir(kernel_dir: str, run_slug: str, ref: str,
                     script_src: str) -> str:
    """Write kernel-metadata.json + copy the kernel script.
    The script must compile, or the cycle fails here — never
    push a broken script to Kaggle."""
    os.makedirs(kernel_dir, exist_ok=True)
    metadata = {
        "id": f"{ref.split('/')[0]}/{run_slug}",
        "title": run_slug.replace("-", " ").title(),
        "code_file": "train_cycle.py",
        "language": "python",
        "kernel_type": "script",
        "is_private": True,
        "enable_gpu": True,
        "enable_internet": True,
        "machine_shape": "NvidiaTeslaT4",
        "dataset_sources": [ref],
        "competition_sources": [],
        "kernel_sources": [],
        "model_sources": [],
    }
    with open(os.path.join(kernel_dir, "kernel-metadata.json"), "w",
              encoding="utf-8") as fh:
        json.dump(metadata, fh, indent=2)
    dest = os.path.join(kernel_dir, "train_cycle.py")
    shutil.copyfile(script_src, dest)
    py_compile.compile(dest, doraise=True)
    return dest


def push_kernel(kernel_dir: str, runner, username: str, key: str) -> int:
    proc, out, err = _run(
        runner, ["kaggle", "kernels", "push", "-p", kernel_dir,
                 "-t", str(KERNEL_TIMEOUT_S)], username, key)
    if getattr(proc, "returncode", 1) != 0:
        raise KernelFailed("kernel push failed: " + (out + err).strip()[:200])
    match = re.search(r"Kernel version (\d+) successfully pushed", out)
    if not match:
        raise KernelFailed(
            "kernel push output did not confirm a version: " + out.strip()[:200])
    return int(match.group(1))


def _parse_kernel_status(output: str) -> tuple[str, str]:
    match = re.search(r'has status "([A-Z]+)"', output)
    status = match.group(1) if match else ""
    failure = ""
    fail_match = re.search(r"Failure message: (.*)", output)
    if fail_match:
        failure = fail_match.group(1).strip()
    return status, failure


def poll_kernel(run_slug: str, runner, username: str, key: str,
                sleep=time.sleep) -> str:
    """Poll kernels status until COMPLETE or ERROR. Unknown
    status strings raise — never treated as success."""
    ref_user = username
    deadline = time.monotonic() + POLL_DEADLINE_S
    while True:
        proc, out, _err = _run(
            runner, ["kaggle", "kernels", "status",
                     f"{ref_user}/{run_slug}"], username, key)
        if getattr(proc, "returncode", 1) != 0:
            raise KernelFailed("kernel status check failed")
        status, failure = _parse_kernel_status(out)
        if status == "COMPLETE":
            return status
        if status == "ERROR":
            raise KernelFailed(
                "kernel failed" + (f": {failure}" if failure else ""))
        if status not in ("QUEUED", "RUNNING"):
            raise KernelFailed(
                f"unknown kernel status {status!r} — refusing to proceed")
        if time.monotonic() >= deadline:
            raise KernelFailed(
                "kernel did not finish in time; the run was abandoned, "
                "its outputs will never be downloaded")
        sleep(POLL_INTERVAL_S)


def download_outputs(run_slug: str, runner, username: str, key: str,
                     out_dir: str, expected_data_hash: str) -> dict:
    """Download exactly best.onnx + run_summary.json, then
    verify in order: both files exist, summary parses, SHA
    matches, size cap, dataset hash matches the staged data.
    Any failure discards the candidate — nothing unverified
    is ever installed."""
    os.makedirs(out_dir, exist_ok=True)
    proc, out, err = _run(
        runner, ["kaggle", "kernels", "output", f"{username}/{run_slug}",
                 "-p", out_dir, "-o",
                 "--file-pattern", r"^(best\.onnx|run_summary\.json)$"],
        username, key)
    if getattr(proc, "returncode", 1) != 0:
        raise OutputVerificationError(
            "kernel output download failed: " + (out + err).strip()[:200])
    onnx_path = os.path.join(out_dir, "best.onnx")
    summary_path = os.path.join(out_dir, "run_summary.json")
    if not os.path.isfile(onnx_path) or not os.path.isfile(summary_path):
        raise OutputVerificationError(
            "kernel outputs incomplete (best.onnx + run_summary.json required)")
    try:
        with open(summary_path, encoding="utf-8") as fh:
            summary = json.load(fh)
    except ValueError:
        raise OutputVerificationError("run_summary.json does not parse")
    actual_sha = learn._sha256(onnx_path)
    if actual_sha != summary.get("onnx_sha256"):
        raise OutputVerificationError(
            "candidate ONNX SHA does not match run_summary.json")
    if os.path.getsize(onnx_path) > learn.MAX_ONNX_BYTES:
        raise OutputVerificationError("candidate ONNX exceeds the 32 MB cap")
    dataset = summary.get("dataset") or {}
    if dataset.get("data_yaml_sha256") != expected_data_hash:
        raise OutputVerificationError(
            "kernel trained on different data than staged "
            "(data.yaml hash mismatch) — candidate discarded")
    return {"onnx_path": onnx_path, "summary": summary}


def _classes_from_label_dir(labels_dir: str) -> list[str]:
    found: set[str] = set()
    if not os.path.isdir(labels_dir):
        return []
    for name in os.listdir(labels_dir):
        if not name.endswith(".txt"):
            continue
        try:
            with open(os.path.join(labels_dir, name), encoding="utf-8") as fh:
                for line in fh:
                    parts = line.split()
                    if not parts:
                        continue
                    try:
                        cid = int(parts[0])
                    except ValueError:
                        continue
                    if 0 <= cid < len(learn.CLASSES):
                        found.add(learn.CLASSES[cid])
        except OSError:
            continue
    return [c for c in learn.CLASSES if c in found]


def _populated_classes_from_tree(tree_dir: str) -> list[str]:
    found: set[str] = set()
    for split in ("train", "valid", "test"):
        found.update(_classes_from_label_dir(
            os.path.join(tree_dir, split, "labels")))
    return [c for c in learn.CLASSES if c in found]


def _parse_data_yaml_names(path: str) -> list[str] | None:
    try:
        with open(path, encoding="utf-8") as fh:
            text = fh.read()
    except OSError:
        return None
    names: dict[int, str] = {}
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


def _gate_candidate(config: dict, candidate_onnx: str, summary: dict,
                    test_images_dir: str, test_labels_dir: str,
                    evaluator=None, populated_classes=None) -> dict:
    """Gate: kernel ONNX eval vs running-model ONNX eval on the
    SAME packaged test split, same spec. per_class is always
    built from onnx_eval on both sides — never None, so a
    NEEDS_HUMAN_REVIEW outcome can only come from a genuine
    missing-data situation, not a forgotten argument."""
    evaluate = evaluator or evaluate_onnx
    running_path = str(config.get("model_path") or "")
    if not running_path or not os.path.isfile(running_path):
        raise CycleError("running model file not found for gate evaluation")
    if populated_classes is None:
        populated_classes = _classes_from_label_dir(test_labels_dir)
        if not populated_classes:
            # No test-label instances readable (offline fakes):
            # fall back to the classes the kernel evaluator
            # actually reported, so a direct gate call without
            # an explicit populated set still gates what was
            # evaluated, exactly as before v1.12.34.
            _reported = (summary.get("onnx_eval") or {}).get("per_class") or {}
            populated_classes = [c for c in learn.CLASSES
                                 if c in _reported]
    try:
        old_eval = evaluate(running_path, test_images_dir, test_labels_dir,
                            list(learn.CLASSES))
    except Exception:
        old_eval = evaluate(running_path, test_images_dir, test_labels_dir,
                            ["bearded_dragon", "heating_lamp"])
    new_eval = summary.get("onnx_eval") or {}
    for key in ("confidence_threshold", "imgsz", "test_images"):
        if new_eval.get(key) != old_eval.get(key):
            raise CycleError(
                f"gate comparability failed: {key} differs between "
                "kernel and add-on evaluations — refusing to compare")
    old_by_name = old_eval.get("per_class") or {}
    new_by_name = new_eval.get("per_class") or {}
    old_pc: dict[str, dict] = {}
    for cls in populated_classes:
        if cls in old_by_name:
            old_pc[cls] = {"precision": old_by_name[cls]["precision"],
                           "recall": old_by_name[cls]["recall"]}
        elif cls in learn.CLASSES:
            old_pc[cls] = {"precision": 0.0, "recall": 0.0}
    new_pc: dict[str, dict] = {}
    for cls in populated_classes:
        if cls in new_by_name:
            new_pc[cls] = {"precision": new_by_name[cls]["precision"],
                           "recall": new_by_name[cls]["recall"]}
    per_class = {"old": old_pc, "new": new_pc}
    return learn.promotion_gate(
        {"test_map50": old_eval["test_map50"],
         "test_map50_95": old_eval["test_map50_95"]},
        {"test_map50": new_eval["test_map50"],
         "test_map50_95": new_eval["test_map50_95"],
         "onnx_sha256": summary.get("onnx_sha256")},
        per_class, onnx_path=candidate_onnx,
        populated_classes=list(populated_classes))


def _count_package_images(package_dir: str) -> int:
    """Images staged in a package dir, across splits. Used
    only to recover a package whose state was clobbered to
    merged=0 by a pre-1.12.25 second Prepare (the files on
    disk were never deleted by that merge)."""
    count = 0
    for split in ("train", "valid", "test"):
        img_dir = os.path.join(package_dir, split, "images")
        if not os.path.isdir(img_dir):
            continue
        count += len([n for n in os.listdir(img_dir)
                      if n.lower().endswith((".jpg", ".jpeg", ".png"))])
    return count


def run_train_cycle(config: dict, feedback_root: str, state_path: str,
                    runner=None, sleep=time.sleep, today=None,
                    evaluator=None, script_src: str | None = None) -> dict:
    """The orchestrator. Single entry point; holds the cycle
    lock in learn state and always clears it on terminal
    states. Returns the terminal result dict. Raises nothing
    for expected failures — they land in state as failed —
    except programmer errors (missing config is a CycleError
    recorded the same way)."""
    runner = runner or _default_runner
    state = learn.load_state(state_path)
    if state.get("cycle_running"):
        return {"ok": False, "status": state.get("status"),
                "reason": "a cycle is already running"}
    username = str(config.get("learn_kaggle_username") or "").strip()
    key = str(config.get("learn_kaggle_api_key") or "")
    if not bool(config.get("learn_enabled")) or not username or not key:
        return {"ok": False, "status": "failed",
                "reason": "learning is off or Kaggle is not signed in"}
    day = (today or date.today()).isoformat()
    base, package_dir, _watermark = learn.learn_paths(state_path)
    work_dir = os.path.join(base, "cycle")
    os.makedirs(work_dir, exist_ok=True)
    # v1.12.25 (the first-cycle blocker): the prepared check
    # used to run AFTER status was overwritten to "training",
    # so it was always False — every Prepare -> Start cycle
    # re-merged, found zero new lessons (watermark advanced),
    # and failed "no new lessons to train on", even though a
    # good package was staged. Capture it BEFORE overwriting.
    was_prepared = (state.get("status") == "prepared"
                    and isinstance(state.get("package"), dict)
                    and os.path.isfile(
                        os.path.join(package_dir, "data.yaml")))
    prepared_merged = int((state.get("package") or {}).get("merged") or 0) \
        if was_prepared else 0
    state["cycle_running"] = True
    state["status"] = "training"
    learn.save_state(state_path, state)
    merge_report = None
    try:
        # Package: use the panel-prepared package when it is
        # fresh (re-merging it would find zero new lessons —
        # the watermark already advanced — and wrongly fail).
        # Otherwise merge now (same rules, same watermark).
        prepared = was_prepared
        if prepared:
            lesson_count = prepared_merged
            if lesson_count == 0:
                # Recovery for an already-clobbered package
                # (pre-1.12.25 second Prepare set merged=0 but
                # never deleted the staged files): count the
                # staged images instead of failing outright.
                lesson_count = _count_package_images(package_dir)
        else:
            report = learn.merge_lessons(feedback_root, package_dir,
                                         watermark_path=os.path.join(
                                             base, "watermark.json"))
            merge_report = report
            lesson_count = len(report["merged"])
        if lesson_count == 0:
            raise CycleError("no new lessons to train on")
        run_slug = slugify_run_name(day, lesson_count)
        state["cycle"] = {"run_slug": run_slug, "attempt": 1,
                          "step": "dataset", "started_at": day}
        learn.save_state(state_path, state)
        synced = sync_cumulative_dataset(
            os.path.join(work_dir, "dataset"), package_dir,
            runner, username, key)
        # Bootstrap (v1.12.54): if this run had to create or
        # migrate the dataset, name it in the result and the
        # last-cycle record — the morning record and the panel
        # reports surface it from here.
        boot_text = bootstrap_text(synced.get("bootstrap"))
        if not verify_dataset_private(runner, username, key, synced["ref"]):
            raise PrivacyRefused(
                "dataset privacy could not be verified private — "
                "aborting before any upload")
        state["cycle"]["step"] = "version"
        learn.save_state(state_path, state)
        version = version_dataset(
            synced["merged_dir"], runner, username, key,
            f"retrain {day}: {lesson_count} new lessons", sleep=sleep)
        script_src = script_src or os.path.join(
            os.path.dirname(os.path.abspath(__file__)), "kaggle_train.py")
        last_error = None
        for attempt in (1, 2):
            state["cycle"]["attempt"] = attempt
            state["cycle"]["step"] = "push"
            state["cycle"]["dataset_version"] = version
            learn.save_state(state_path, state)
            kernel_dir = os.path.join(work_dir, f"kernel-{attempt}")
            build_kernel_dir(kernel_dir, run_slug, synced["ref"], script_src)
            try:
                push_kernel(kernel_dir, runner, username, key)
                state["cycle"]["step"] = "poll"
                learn.save_state(state_path, state)
                poll_kernel(run_slug, runner, username, key, sleep=sleep)
                state["cycle"]["step"] = "download"
                learn.save_state(state_path, state)
                out_dir = os.path.join(work_dir, f"output-{attempt}")
                downloaded = download_outputs(
                    run_slug, runner, username, key, out_dir,
                    synced["data_yaml_sha256"])
                break
            except (KernelFailed, OutputVerificationError) as exc:
                last_error = exc
                if attempt >= MAX_ATTEMPTS:
                    raise
                continue
        state["cycle"]["step"] = "gate"
        learn.save_state(state_path, state)
        gate = _gate_candidate(
            config, downloaded["onnx_path"], downloaded["summary"],
            os.path.join(synced["merged_dir"], "test", "images"),
            os.path.join(synced["merged_dir"], "test", "labels"),
            evaluator=evaluator,
            populated_classes=_populated_classes_from_tree(
                synced["merged_dir"]))
        if gate["outcome"] == "REFUSE":
            state["cycle_running"] = False
            state["status"] = "failed"
            state["last_error"] = ("gate refused: " + "; ".join(gate["reasons"]))
            state["candidate"] = None
            state["gate_report"] = gate
            learn.save_state(state_path, state)
            return {"ok": False, "status": "failed",
                    "reason": state["last_error"],
                    "bootstrap": boot_text}
        state["cycle_running"] = False
        state["status"] = "awaiting_approval"
        state["candidate"] = {
            "path": downloaded["onnx_path"],
            "sha256": downloaded["summary"].get("onnx_sha256"),
            "run_name": run_slug,
            "classes": _populated_classes_from_tree(synced["merged_dir"]),
            "model_version": f"merged-{run_slug}",
        }
        state["gate_report"] = gate
        state["last_cycle"] = {"date": day, "outcome": gate["outcome"],
                               "run_slug": run_slug,
                               "dataset_version": version,
                               "bootstrap": boot_text}
        learn.save_state(state_path, state)
        return {"ok": True, "status": "awaiting_approval", "gate": gate,
                "bootstrap": boot_text}
    except CycleError as exc:
        state["cycle_running"] = False
        state["last_error"] = str(exc)
        # Aftermath for dataset-step failures: the package was
        # merged and the watermark advanced BEFORE the dataset
        # step ran, so leaving the state "failed" with the
        # package unrecorded wedges those lessons — Prepare
        # will not keep a package whose status is not
        # "prepared" (it tells the user to teach first), and a
        # bare Start re-merges, finds zero new lessons, and
        # fails again. When the failure happened at the dataset
        # step and the staged package is still on disk, hand
        # the package back as "prepared" so the SAME lessons
        # can be retried with Start once the cause (sign-in,
        # connection) is fixed. The run itself still reports
        # failed, and later-step failures (kernel, gate) keep
        # the plain "failed" state they have always had.
        if ((state.get("cycle") or {}).get("step") == "dataset"
                and lesson_count > 0
                and os.path.isfile(
                    os.path.join(package_dir, "data.yaml"))):
            state["status"] = "prepared"
            if not isinstance(state.get("package"), dict):
                state["package"] = {
                    "merged": lesson_count,
                    "skipped": len(merge_report["skipped"])
                    if merge_report else 0,
                    "rebox_queue": len(merge_report["rebox_queue"])
                    if merge_report else 0,
                    "days": merge_report["days"]
                    if merge_report else [day],
                    "out_dir": package_dir,
                }
        else:
            state["status"] = "failed"
        learn.save_state(state_path, state)
        return {"ok": False, "status": "failed", "reason": str(exc)}
    except Exception as exc:  # noqa: BLE001 - cycle must never wedge
        state["cycle_running"] = False
        state["status"] = "failed"
        state["last_error"] = learn.scrub(f"cycle failed: {exc}", key)
        learn.save_state(state_path, state)
        return {"ok": False, "status": "failed", "reason": state["last_error"]}
