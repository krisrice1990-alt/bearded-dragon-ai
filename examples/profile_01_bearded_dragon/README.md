# Profile #1 — Bearded Dragon (example)

The first working profile for the generic animal detector, and the template
every other profile copies. An animal profile is just three things:

1. **A camera** — `camera_entity` in `options.json` (any HA camera entity).
2. **A model** — a YOLO ONNX file trained on labeled photos from that
   camera (`model_path`), plus its SHA-256 if you recorded one at export.
3. **Class names** — `labelmap.txt` mapping the model's class ids to names.

## This profile's model (already trained)

`model/bearded_dragon.onnx` is the finished v1 dragon model (YOLOv8n,
100 epochs on the NTU set + the owner's photos: precision 0.84,
recall 0.77, mAP50 0.81). SHA-256:
`147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d`
— the same hash is recorded in `options.json`, and the add-on verifies
the file against it on every load.

To use it: copy `model/bearded_dragon.onnx` and `labelmap.txt` into your
Home Assistant `/share/animal_detector/` folder (the paths `options.json`
already points at), then use `options.json` as the add-on configuration.

To make your own profile (a cat, a dog, birds at a feeder):

1. Copy this folder and rename it for your animal.
2. Label photos from your camera with `dataset/label_tool/index.html`.
3. Train on Kaggle's free GPU (see `training/`) and export `best.onnx`.
4. Point `options.json` at your camera, model, and labelmap.

MQTT credentials are intentionally NOT in this file: the add-on takes them
from the Supervisor's MQTT service when available, so no password lives in
the profile.
