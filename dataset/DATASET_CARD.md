# Dataset Card — Bearded Dragon Detection

## Purpose
Train a small, local object detector that finds the bearded dragon in
terrarium camera frames. Used by the Home Assistant add-on for presence
detection only.

## Classes

| id | name            | notes                                    |
|----|-----------------|------------------------------------------|
| 0  | bearded_dragon  | Whole visible animal; box the full body  |
| 1  | heating_lamp    | The enclosure heat lamp                  |

Partially hidden animals: box the visible part.

## Label format (YOLO / Darknet txt)

One `.txt` file per image, same base name (`000001.jpg` → `000001.txt`).
One line per box:

```
<class_id> <x_center> <y_center> <width> <height>
```

All coordinates normalized to 0–1 relative to image size. Example:

```
0 0.742 0.551 0.183 0.214
```

Empty file = image checked, no dragon visible.

## Image requirements
- Source: the actual enclosure camera (same angle/lighting as deployment).
- Format: JPG or PNG, any reasonable resolution (camera native is fine).
- Naming: zero-padded numbers, `000001.jpg`, `000002.jpg`, …

## Splits (applied at training time)
- train 80% / val 10% / test 10%, split by day where possible so the same
  day's near-identical frames don't leak across splits.

## License / rights
The owner's own enclosure photos are his and are NOT included in this
repository. The bootstrap training images came from the NTU bearded
dragon dataset (Zenodo, CC BY 4.0 — attribution required). The combined
training dataset itself is not redistributed here; this card documents
how it was assembled so anyone can rebuild their own.

## Status
- Combined set used for v1: 695 images — 233 bearded_dragon boxes and
  260 heating_lamp boxes (train 499 / valid 126 / test 70).
- v1 model trained from this set: precision 0.84, recall 0.77,
  mAP50 0.81. Best accuracy on your own camera still needs a few
  dozen labeled photos from that camera — see LABELING_GUIDE.md.
