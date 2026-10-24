#!/usr/bin/env python3
"""Standalone camera AI recognizer — detection only.

This is the camera-facing front end of the generic animal detector, built
on the exact same proven code the Home Assistant add-on runs
(``bearded_dragon_ai/app/detector.py`` — full-frame YOLO ONNX inference,
no motion gate, so a motionless animal is still seen).

What it does:
  * Takes a camera source and tells you what animal is in frame, with
    boxes and confidences — nothing else.
  * Sources: a single photo, a folder of photos (camera snapshots), a
    video file, a webcam index (``0``), or a stream URL (RTSP/HTTP) you
    supply on the command line. No source is stored, uploaded, or
    streamed anywhere else.
  * Writes annotated copies of the frames plus a ``detections.json``
    log (one record per frame: which classes were present, every box).
  * Optionally publishes the same presence to an MQTT broker (the
    Home Assistant path) — authenticated only, never anonymous.

What it does NOT do, by design:
  * No control or switching of anything (no heaters, lights, switches).
  * No listening sockets, no web server, no inbound connections.
  * No credentials are logged, saved, or embedded in its output.
    A stream URL is used for this run only and is never written to disk.

Usage:
  python3 camera_recognizer.py --source dataset/images/000001.jpg
  python3 camera_recognizer.py --source /path/to/snapshots/ --output-dir out/
  python3 camera_recognizer.py --source video.mp4 --save-all
  python3 camera_recognizer.py --source 0 --interval 5 --max-frames 60
  python3 camera_recognizer.py --source rtsp://192.168.1.50:554/stream \\
      --interval 10 --max-frames 120

Defaults point at profile #1 (bearded dragon, v1 model, SHA-256 verified
on load). Swap ``--model`` / ``--labelmap`` / ``--model-sha256`` together
to recognize a different trained animal — the recognizer itself is
generic; the animal is just the model file.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
APP_DIR = os.path.join(HERE, "bearded_dragon_ai", "app")
sys.path.insert(0, APP_DIR)

from detector import DetectorUnavailable, load_labelmap, make_detector  # noqa: E402

def _find_first(candidates):
    for path in candidates:
        if os.path.isfile(path):
            return path
    return candidates[0]


# The profile can live in either layout: the source tree
# (examples/profile_01_bearded_dragon/) or the packaged add-on folder
# (profile_01_bearded_dragon/). Use whichever is actually present so
# the defaults work in both.
PROFILE_MODEL = _find_first([
    os.path.join(HERE, "examples", "profile_01_bearded_dragon",
                 "model", "bearded_dragon.onnx"),
    os.path.join(HERE, "profile_01_bearded_dragon",
                 "model", "bearded_dragon.onnx"),
    os.path.join(HERE, "model", "bearded_dragon.onnx"),
])
PROFILE_LABELMAP = _find_first([
    os.path.join(HERE, "examples", "profile_01_bearded_dragon", "labelmap.txt"),
    os.path.join(HERE, "profile_01_bearded_dragon", "labelmap.txt"),
    os.path.join(HERE, "labelmap.txt"),
])
# v1 profile model hash — verified on every load unless --no-sha-check.
PROFILE_SHA256 = "147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d"

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="Camera AI recognizer (detection only).")
    p.add_argument("--source", required=True,
                   help="Photo, folder of photos, video file, webcam index (0), or stream URL.")
    p.add_argument("--model", default=PROFILE_MODEL, help="YOLO ONNX model file.")
    p.add_argument("--labelmap", default=PROFILE_LABELMAP, help="Class-names file.")
    p.add_argument("--model-sha256", default=PROFILE_SHA256,
                   help="Expected SHA-256 of the model file (empty = skip check).")
    p.add_argument("--no-sha-check", action="store_true",
                   help="Skip the model SHA-256 check (not recommended).")
    p.add_argument("--threshold", type=float, default=0.45,
                   help="Presence confidence threshold (default 0.45).")
    p.add_argument("--uncertainty-low", type=float, default=0.20,
                   help="Low floor so near-misses are still reported (default 0.20).")
    p.add_argument("--interval", type=float, default=0,
                   help="Seconds between frames for video/live sources (0 = every frame).")
    p.add_argument("--max-frames", type=int, default=0,
                   help="Stop after this many frames (0 = no limit).")
    p.add_argument("--output-dir", default="recognizer_output",
                   help="Where annotated frames and detections.json go.")
    p.add_argument("--no-annotate", action="store_true",
                   help="Do not write annotated frame images.")
    p.add_argument("--save-all", action="store_true",
                   help="Save an annotated copy of every frame, not just detections.")
    p.add_argument("--mqtt-host", default="", help="Optional MQTT broker host.")
    p.add_argument("--mqtt-port", type=int, default=1883, help="MQTT broker port.")
    p.add_argument("--mqtt-username", default="", help="MQTT username (required with --mqtt-host).")
    p.add_argument("--mqtt-password", default="", help="MQTT password (required with --mqtt-host).")
    p.add_argument("--mqtt-use-tls", action="store_true", help="Use MQTT over TLS.")
    p.add_argument("--camera-entity", default="camera.standalone",
                   help="Camera name used for MQTT device/topics.")
    return p.parse_args(argv)


def build_detector(args):
    if not args.no_sha_check and args.model_sha256:
        from detector import _verify_model_sha256

        _verify_model_sha256(args.model, args.model_sha256)
    class_names = ()
    if args.labelmap:
        class_names = load_labelmap(args.labelmap)
    config = {
        "model_path": args.model,
        "model_sha256": "" if args.no_sha_check else (args.model_sha256 or ""),
        "labelmap_path": args.labelmap,
        "confidence_threshold": args.threshold,
        "uncertainty_low": args.uncertainty_low,
    }
    detector, mode = make_detector(config)
    # make_detector already applied the labelmap via config; if it fell
    # back to motion, say so loudly — never claim model detection falsely.
    if mode != "model":
        print(f"WARNING: detector mode is '{mode}', not model — "
              "check --model / --labelmap. Continuing in fallback mode.",
              file=sys.stderr)
    return detector, mode, class_names


def annotate(frame_rgb, detections, threshold):
    """Draw boxes + labels on an RGB numpy frame; returns a PIL image."""
    from PIL import Image, ImageDraw

    img = Image.fromarray(frame_rgb)
    draw = ImageDraw.Draw(img)
    w, h = img.size
    for d in detections:
        if d.confidence < threshold:
            continue
        x1, y1, x2, y2 = int(d.x1 * w), int(d.y1 * h), int(d.x2 * w), int(d.y2 * h)
        draw.rectangle([x1, y1, x2, y2], outline=(255, 0, 0), width=3)
        draw.text((x1 + 2, max(0, y1 - 14)), f"{d.label} {d.confidence:.2f}", fill=(255, 0, 0))
    return img


def iter_frames(source):
    """Yield (name, RGB numpy frame) for any supported source."""
    import numpy as np
    from PIL import Image

    if source.isdigit():
        yield from _iter_video(int(source), source)
        return
    if os.path.isdir(source):
        names = sorted(
            f for f in os.listdir(source)
            if os.path.splitext(f)[1].lower() in IMAGE_EXTS
        )
        if not names:
            raise SystemExit(f"no photos found in folder: {source}")
        for name in names:
            with Image.open(os.path.join(source, name)) as im:
                yield name, np.asarray(im.convert("RGB"))
        return
    if os.path.isfile(source):
        ext = os.path.splitext(source)[1].lower()
        if ext in IMAGE_EXTS:
            with Image.open(source) as im:
                yield os.path.basename(source), np.asarray(im.convert("RGB"))
        elif ext in VIDEO_EXTS:
            yield from _iter_video(source, source)
        else:
            raise SystemExit(f"unsupported file type: {source}")
        return
    # Anything else is treated as a stream URL / camera path for OpenCV.
    # It is used for this run only and never written to any output file.
    yield from _iter_video(source, "stream")


def _iter_video(path_or_index, label):
    import cv2
    import numpy as np

    cap = cv2.VideoCapture(path_or_index)
    if not cap.isOpened():
        raise SystemExit(f"could not open camera/video source: {label}")
    i = 0
    try:
        while True:
            ok, bgr = cap.read()
            if not ok:
                break
            yield f"frame_{i:06d}.jpg", np.asarray(cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB))
            i += 1
    finally:
        cap.release()


def main(argv=None):
    args = parse_args(argv)
    try:
        detector, mode, class_names = build_detector(args)
    except DetectorUnavailable as exc:
        print(f"detector error: {exc}", file=sys.stderr)
        return 2
    classes = list(class_names) or list(getattr(detector, "class_names", ()) or ())
    if not classes:
        classes = ["motion"] if detector.mode == "motion" else ["class_0"]

    publisher = None
    if args.mqtt_host:
        if not args.mqtt_username or not args.mqtt_password:
            print("MQTT error: --mqtt-username and --mqtt-password are required "
                  "(anonymous MQTT is refused).", file=sys.stderr)
            return 2
        from mqtt_pub import MqttPublisher, resolve_mqtt_settings

        settings = resolve_mqtt_settings({
            "mqtt_host": args.mqtt_host, "mqtt_port": args.mqtt_port,
            "mqtt_username": args.mqtt_username, "mqtt_password": args.mqtt_password,
            "mqtt_use_tls": args.mqtt_use_tls,
        })
        publisher = MqttPublisher(settings, args.camera_entity, classes)
        try:
            publisher.connect()
        except Exception as exc:  # broker unreachable: fail, don't fake results
            print(f"MQTT error: could not connect to broker: {exc}", file=sys.stderr)
            return 2

    os.makedirs(args.output_dir, exist_ok=True)
    records = []
    present_counts = {c: 0 for c in classes}
    total = 0
    last = 0.0
    try:
        for name, frame in iter_frames(args.source):
            if args.interval and total:
                wait = args.interval - (time.time() - last)
                if wait > 0:
                    time.sleep(wait)
            last = time.time()
            detections = detector.detect(frame)
            present = {}
            for cls in classes:
                confs = [d.confidence for d in detections if d.label == cls]
                best = max(confs) if confs else 0.0
                is_present = best >= args.threshold
                present[cls] = is_present
                if is_present:
                    present_counts[cls] += 1
            record = {
                "frame": name,
                "present": present,
                "detections": [
                    {"label": d.label, "confidence": round(float(d.confidence), 4),
                     "box": [round(float(d.x1), 4), round(float(d.y1), 4),
                             round(float(d.x2), 4), round(float(d.y2), 4)]}
                    for d in detections if d.confidence >= args.uncertainty_low
                ],
            }
            records.append(record)
            total += 1
            if publisher is not None:
                for cls in classes:
                    confs = [d.confidence for d in detections if d.label == cls]
                    publisher.publish_presence(
                        cls, present[cls],
                        confidence=max(confs) if confs else None,
                    )
            if not args.no_annotate and (args.save_all or any(present.values())):
                out = os.path.join(args.output_dir, name)
                annotate(frame, detections, args.threshold).save(out)
            top = max(detections, key=lambda d: d.confidence) if detections else None
            print(f"{name}: " + ", ".join(
                f"{c}={'ON' if present[c] else 'OFF'}" for c in classes) +
                (f" | top: {top.label} {top.confidence:.3f}" if top else ""))
            if args.max_frames and total >= args.max_frames:
                break
    finally:
        if publisher is not None:
            publisher.disconnect()

    with open(os.path.join(args.output_dir, "detections.json"), "w", encoding="utf-8") as fh:
        json.dump({"source": args.source if not args.source.isdigit() else f"camera:{args.source}",
                   "model": args.model, "mode": mode, "threshold": args.threshold,
                   "frames": total, "present_counts": present_counts,
                   "records": records}, fh, indent=2)
    print(f"\nDone: {total} frame(s), mode={mode}, "
          f"present counts={present_counts}, output in {args.output_dir}/")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
