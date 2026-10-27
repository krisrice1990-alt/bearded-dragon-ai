# Bootstrap dataset migration — dragon + lamp → dragon + cage objects

**Status: tool only. NOT a Kaggle upload, NOT a retrain, NOT an
add-on change. No Kaggle dataset version is created by this tool,
no live Home Assistant is touched, and this folder is not packaged
into either add-on build — it runs on a PC copy of the dataset.**

## Why this exists

1.12.35's `kaggle_cycle.sync_cumulative_dataset` refuses any retrain
if the downloaded bootstrap `data.yaml` names do not equal the frozen
merged registry:

- Old: `bearded_dragon, heating_lamp`
- New: `bearded_dragon, rock, stick, basket, cinder_block, dish`

Class ids are positional. Uploading the old dataset unchanged under
the new registry would re-label every old class-1 "heating_lamp" box
as class-1 "rock". This tool strips those lamp lines, on a copy,
so that mis-labelling can never happen. Dragon stays class 0 in
both registries, so dragon lines need no remapping.

## What it does / does not do

- **Runs on a PC, on a downloaded copy of the dataset.** It is not
  part of the add-on runtime and never runs on the legacy test PC / Home
  Assistant. It reads no credentials and makes no network calls
  (stdlib only).
- **Never overwrites the original.** The input tree is read-only.
  The output is a new tree, and the tool refuses to write over an
  existing output or quarantine directory.
- **Dry-run by default.** Without `--apply`, it writes no output
  tree — only a JSON report. Add `--apply` to write.
- **Fails loudly, never guesses.** Wrong `data.yaml` names, unpaired
  image/label stems, malformed label lines, class ids other than
  0/1 in the input, or coordinates outside [0, 1] all abort with
  exit code 2 and no partial output.

## Emptied images — read this before you choose

An image whose label file had only lamp lines becomes empty after
stripping. In YOLO format an empty label file is a **negative**
("no taught object in this image"), not a neutral file. The label
file alone cannot prove that frame contains no dragon and no cage
object — the old annotation was lamp-only by design, not an
exhaustive survey, and a dragon frame whose only box was a lamp
box would become a false "no dragon" negative, the worst training
signal.

**Default (recommended):** emptied images are **excluded** from the
migrated training tree and quarantined (image + original label)
in `<output>.quarantine/`, listed in the report. Nothing is deleted.
Review the quarantine, then either leave those images out, or
re-run with both `--keep-emptied-as-negative` **and**
`--confirm-reviewed-emptied` — the second flag is the human
attestation that every emptied image was reviewed and contains no
dragon and no cage object. Without it, the script refuses to keep
emptied images as negatives. When kept, every emptied stem is
listed in the report under `emptied_kept_as_negative` as the audit
record for that decision.

Images that had dragon + lamp lines are kept with the dragon line
only — lamp is no longer a class, so that is not a claim about any
taught class.

## Steps the owner will run later (not done by this tool)

1. On a trusted PC (not on the legacy test PC), download the private Kaggle
   dataset `exampleuser/animal-detector-dataset` to a folder, e.g.
   `dataset-original/`. Keep that folder untouched — it is the
   rollback copy.
2. Dry-run first:
   ```
   python3 migrate_bootstrap.py --input dataset-original \
       --output dataset-migrated --report migration-report.json
   ```
   Read the report: total images, lamp lines stripped, images
   emptied, per-split counts, validation result.
3. Apply:
   ```
   python3 migrate_bootstrap.py --input dataset-original \
       --output dataset-migrated --apply --report migration-report.json
   ```
   Check the migrated tree validates (the script re-validates it
   against the new 6-class registry and rewrites `data.yaml` to
   the merged registry) and review `dataset-migrated.quarantine/`.
4. **Only then, as a separate owner-approved step**, upload the
   migrated tree as a **new version of the same private dataset**
   (same slug, new version — never a new public dataset, never
   overwriting the original version's files in place without a
   version bump), using the Kaggle CLI / web upload on that PC.
   That upload, and any retrain after it, is NOT part of this tool
   and was NOT done here.
5. After the new version is live on Kaggle, the next add-on retrain
   (Prepare → Start) will pass the sync guard instead of refusing
   with "bootstrap dataset must be migrated".

## Expected input layout

```
<input>/
  data.yaml
  train/images/*.jpg|jpeg|png
  train/labels/*.txt
  valid/images/...
  valid/labels/...
  test/images/...
  test/labels/...
```

`dataset-metadata.json` and `README.md` at the root, if present,
are copied unchanged (except `data.yaml`, which is rewritten to
the merged registry). The migrated `data.yaml` is:

```
train: train/images
val: valid/images
test: test/images
names:
  0: bearded_dragon
  1: rock
  2: stick
  3: basket
  4: cinder_block
  5: dish
```

## Tests run (synthetic only — see REPORT.md)

No local bootstrap tree was found on this machine, so the real
~695-image set was **not** tested here. Tests used a synthetic
6-image tree (dragon-only, dragon+lamp, lamp-only, across
train/valid/test): dry-run wrote nothing, apply wrote 4 kept
images + 2 quarantined emptied images, migrated labels contain
dragon lines only, `data.yaml` is the merged registry, and the
migrated tree passes 1.12.35's own `_validate_tree`. Failure cases
all refuse with exit 2 and no output: unknown class id, wrong
`data.yaml` names (including an already-migrated tree),
unpaired stems, and keep-as-negative without the review flag.
