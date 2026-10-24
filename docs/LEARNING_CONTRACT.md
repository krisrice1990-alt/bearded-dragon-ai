# Learning App ↔ Add-on Contract v1 (shared source of truth for both builds)

## Topics (node = slug of camera entity: lowercase, [^a-z0-9]+ → "_", trimmed;
## camera.terrarium → camera_terrarium)

- Examples:  `animal_detector/<node>/learning/inbox`     (app → broker → add-on, QoS 1, not retained)
- App status:`animal_detector/<node>/learning/status`    (app → broker → add-on, QoS 1, retained)

## Example event JSON (one object per message)

{
  "event_id": "<uuid4>",                // dedupe key, primary key on add-on
  "type": "learning_example",
  "version": 1,
  "captured_at": "<ISO-8601 UTC, e.g. 2026-10-24T17:00:00Z>",
  "confirmed_label": "bearded_dragon" | "no_dragon",
  "behaviour_tag": "basking"|"in_hide"|"moving"|"eating"|"drinking"|"digging"|"other"|"uncertain"|null,
  "box": {"x":0.0,"y":0.0,"w":0.0,"h":0.0} | null,   // normalised top-left + size, 0..1; null iff no_dragon
  "camera_id": "camera.terrarium",
  "model_name": "bearded_dragon.onnx" | null,
  "model_version": "v1" | null,
  "ai_prediction": "bearded_dragon"|"no_dragon"|null,
  "ai_confidence": 0.0..1.0 | null,
  "verification": "confirmed"|"corrected"|"unconfirmed",
  "notes": "<free text, may be empty>",
  "image_included": false               // v1: images never travel over MQTT
}

Rules: behaviour_tag is metadata, NEVER a model class. Only confirmed_label
trains the model (bearded_dragon → YOLO class 0; no_dragon → empty label file).
verification=unconfirmed records are stored by the app but MUST NOT be sent
until the user confirms or corrects them (the app enforces this; the add-on
still stores what it receives but excludes unconfirmed from its activity stat).

## App status JSON (retained, republished on every sync + app start)

{
  "type": "learning_status", "version": 1,
  "app_device": "learning_app",
  "total_examples": 0, "pending_uploads": 0,
  "last_sync_at": "<ISO-8601 UTC>" | null,
  "app_version": "0.1.0"
}

## Add-on behaviour

- Subscribe to both topics on the SAME authenticated MQTT connection it
  already opens for publishing. No new ports, no listeners, no new credentials.
- Inbox message → validate (required fields, label enum, box ranges,
  confidence range) → insert into SQLite table `learning_examples`
  (event_id PRIMARY KEY) in `learning.db` beside the activity DB →
  duplicate event_id = no-op (counted as duplicate, not an error).
- After each accepted event and on status messages, publish (retained, QoS 1)
  MQTT-discovery sensors on the existing Animal Detector device:
  `learning_examples_total`, `learning_pending_uploads`,
  `learning_last_sync` (timestamp), `learning_last_confirmed_activity`.
- Malformed messages are logged (no payload secrets — payloads contain no
  credentials by design) and dropped; the worker must never crash on them.
- ha_api.py is untouched; the notify-only guard and detection-only scope stand.
