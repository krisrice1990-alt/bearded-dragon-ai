# Training day — dry-run checklist (Kaggle)

Everything is prepared and locally validated. The only blocker is the owner's
Kaggle API token. Expected total wall-clock: **~45–75 min**, most of it the
training run itself (browser can close during it — Kaggle runs in background).

## Before (needs the owner, ~5 min)

- [ ] `kaggle.json` downloaded from kaggle.com → Settings → API → Create New Token
- [ ] Placed at `~/.kaggle/kaggle.json`, `chmod 600` — never pasted into chat, never committed
- [ ] `venv/bin/pip install kaggle` done; `kaggle datasets list --mine` answers

## Dataset (~5 min)

- [ ] Stage + validate:
      `venv/bin/python training/kaggle/package_dataset.py --owner your-kaggle-username`
      — expect "695 images — validation OK" (count grows as the owner labels more photos)
- [ ] Create: `kaggle datasets create -p training/kaggle/staging/animal-detector-dataset --dir-mode zip`
- [ ] Open the dataset page → **confirm it says Private** (home photos — stop if not)
- [ ] (Optional, offline safety) copy `yolov8n.pt` into the staged folder and
      `kaggle datasets version ... -m "add base weights"` so the notebook never needs a download

## Notebook (~5 min setup)

- [x] `your-kaggle-username` filled in `training/kaggle/kernel-metadata.json` (id + dataset_sources) — done 2026-10-24
- [ ] Push: `kaggle kernels push -p training/kaggle` (or upload the .ipynb in the web UI)
- [ ] In the notebook UI confirm: dataset attached, **Accelerator = GPU T4 x1**, **Internet = ON**

## Run (~30–60 min)

- [ ] Run All. First cells must print: GPU name (T4), classes from data.yaml, split counts, "label spot-check OK"
- [ ] Training starts (epoch progress). Safe to close the browser.
- [ ] If the session dies mid-run: re-open, Run All again — the notebook resumes
      from `last.pt` or skips a finished run; it never restarts from zero unnecessarily

## After (~5 min)

- [ ] Download from the notebook Output: **best.onnx**, **best.pt**, **run_summary.json** — all from the *same* notebook version (re-export can change bytes between runs; the summary always fingerprints the file it shipped with)
- [ ] Verify integrity: `sha256sum best.onnx` == `onnx_sha256` in run_summary.json
- [ ] Read the quality gate in run_summary.json: `test_map50` / per-class results — this is the honest ship/no-ship number
- [ ] Place best.onnx in the add-on's model folder; record the SHA-256 with it (add-on verifies the hash at load)
- [ ] Keep best.pt archived — needed for AI-assisted re-labeling and fine-tunes

## If something's wrong

| Symptom | Cause | Fix |
|---|---|---|
| "No GPU on Kaggle" error | Accelerator not set | Settings → Accelerator → GPU T4 x1, re-run |
| "No data.yaml under /kaggle/input" | Dataset not attached | Add Data → attach the private dataset |
| pip install / weights download stalls | Internet off | Settings → Internet ON (or bundle yolov8n.pt in the dataset) |
| Version-pin import errors after pip | Stale kernel modules | Restart kernel, Run All |
| Dataset page not Private | Visibility default changed | Fix visibility on the dataset page before proceeding |
