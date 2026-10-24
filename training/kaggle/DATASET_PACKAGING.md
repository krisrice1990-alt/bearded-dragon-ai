# Packaging the dataset as a private Kaggle dataset

How `dataset/combined/` (images + YOLO labels + `data.yaml`, assembled by the
labeling workstream) becomes the
**private** Kaggle dataset the training notebook attaches as input.

> **Privacy rule — non-negotiable.** The dataset contains photos from inside a
> home. It is created private, verified private in the Kaggle UI after
> creation, and never switched to public. the owner's own photos stay his.

## One-time setup (Kaggle account — the owner's)

1. Sign in at kaggle.com → **Settings → API → Create New Token**. This
   downloads `kaggle.json` (username + key).
2. Place it at `~/.kaggle/kaggle.json` and lock it down: `chmod 600 ~/.kaggle/kaggle.json`.
   Never commit this file; never paste its contents into chat.
3. Install the CLI in the project venv: `venv/bin/pip install kaggle`.
4. Sanity-check: `kaggle datasets list --mine` should answer (empty list is fine).

## Per training run

1. **Stage + validate** (no credentials needed):
   ```
   venv/bin/python training/kaggle/package_dataset.py --owner your-kaggle-username
   ```
   Validates image↔label pairing, class-id range, and coordinates for every
   split; stages a clean copy under `training/kaggle/staging/animal-detector-dataset/`
   with a Kaggle-ready `data.yaml` (no local paths) and `dataset-metadata.json`.
   Current staged size ≈ 37.5 MB (695 images) — far below Kaggle's free
   dataset limits.
2. **Create the dataset** (first time only):
   ```
   kaggle datasets create -p training/kaggle/staging/animal-detector-dataset --dir-mode zip
   ```
3. **Verify privacy**: open the dataset page on kaggle.com and confirm it is
   marked **Private**. If it isn't, fix visibility there before doing anything else.
4. **Attach it to the notebook** — either "Add Data" in the notebook UI, or the
   `dataset_sources` entry in `kernel-metadata.json` when pushing via the API.
   In the notebook it mounts read-only at `/kaggle/input/animal-detector-dataset/`;
   the training notebook finds `data.yaml` automatically.
5. **Updates** (after labeling more photos and re-running the dataset assembly):
   ```
   venv/bin/python training/kaggle/package_dataset.py --owner your-kaggle-username
   kaggle datasets version -p training/kaggle/staging/animal-detector-dataset \
       -m "added N labeled frames" --dir-mode zip
   ```
   Re-attach (or let the notebook pick up the new version) before retraining.

## What's inside

- `train/ valid/ test/` — images + YOLO `.txt` labels (same layout as `dataset/combined/`).
- `data.yaml` — split paths + class names (`0: bearded_dragon, 1: heating_lamp` for profile #1; a new profile means new names here — the notebook and add-on read them from the data, nothing is hardcoded).
- `README.md` — source + license note (owner's own photos + NTU bootstrap subset, CC BY 4.0).
- Optional: drop `yolov8n.pt` into the staged folder to make the notebook fully offline-capable (it looks in the dataset first before downloading base weights).
