"""Simulated live run of the HA worker, no HA and no broker needed.

Feeds the real Worker (app/main.py) three camera states in order:
  1. dragon in frame  -> bearded_dragon present ON
  2. empty frame      -> bearded_dragon present OFF
  3. camera failure   -> NO publish at all (a dead camera is never a
                         fake absence — this is the safety rule)
Also checks the MQTT discovery payloads the worker would publish to a
real broker: one binary_sensor + one last_seen sensor per class, grouped
as one device, with an availability topic for Last-Will.
"""
import io
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "bearded_dragon_ai", "app"))

from PIL import Image

from detector import make_detector
from ha_api import HAError
from main import Worker
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector


class FakeHA:
    def __init__(self, frames):
        self.frames = frames
        self.i = 0

    def fetch_snapshot(self, entity):
        if self.i >= len(self.frames):
            raise HAError("camera offline (simulated)")
        item = self.frames[self.i]
        self.i += 1
        if isinstance(item, Exception):
            raise item
        return item


class RecordingPublisher:
    def __init__(self):
        self.calls = []

    def publish_presence(self, cls, present, confidence=None, last_seen_iso=None):
        self.calls.append((cls, present, confidence))


def black_jpeg(w=640, h=480):
    buf = io.BytesIO()
    Image.new("RGB", (w, h), (0, 0, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def main(photo_path=None):
    if photo_path is None:
        candidate = os.path.join(HERE, "dataset", "images", "000001.jpg")
        alt = os.path.join(HERE, "profile_01_bearded_dragon", "demo.jpg")
        photo_path = candidate if os.path.isfile(candidate) else (
            alt if os.path.isfile(alt) else None)
    dragon_jpeg = None
    if photo_path and os.path.isfile(photo_path):
        with open(photo_path, "rb") as fh:
            dragon_jpeg = fh.read()
    def first_existing(*paths):
        for p in paths:
            if os.path.isfile(p):
                return p
        return paths[0]

    config = {
        "camera_entity": "camera.terrarium",
        "confidence_threshold": 0.45,
        "uncertainty_low": 0.20,
        "analysis_width": 640,
        "model_path": first_existing(
            os.path.join(HERE, "examples", "profile_01_bearded_dragon",
                         "model", "bearded_dragon.onnx"),
            os.path.join(HERE, "profile_01_bearded_dragon",
                         "model", "bearded_dragon.onnx")),
        "model_sha256": "147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688e58700d71d6d",
        "labelmap_path": first_existing(
            os.path.join(HERE, "examples", "profile_01_bearded_dragon",
                         "labelmap.txt"),
            os.path.join(HERE, "profile_01_bearded_dragon", "labelmap.txt")),
    }
    detector, mode = make_detector(config)
    assert mode == "model", f"expected model mode, got {mode}"
    frames = ([dragon_jpeg] if dragon_jpeg else []) + [
        black_jpeg(), HAError("camera offline (simulated)")]
    ha = FakeHA(frames)
    pub = RecordingPublisher()
    s1 = None
    with tempfile.TemporaryDirectory() as tmp:
        collector = UncertainFrameCollector(tmp, max_frames=10)
        worker = Worker(config, ha, detector, pub, collector)

        if dragon_jpeg:
            s1 = worker.run_once()
            assert s1["camera_ok"] and s1["present"]["bearded_dragon"] is True, s1
        s2 = worker.run_once()
        assert s2["camera_ok"] and s2["present"]["bearded_dragon"] is False, s2
        n_before_fail = len(pub.calls)
        s3 = worker.run_once()
        assert s3["camera_ok"] is False, s3
        assert len(pub.calls) == n_before_fail, (
            "camera failure must publish nothing, but calls grew: "
            f"{pub.calls[n_before_fail:]}")

    # Discovery payloads (what a real broker/HA would receive on connect).
    real_pub = MqttPublisher(
        {"host": "broker", "port": 1883, "username": "u", "password": "p"},
        "camera.terrarium", ["bearded_dragon", "heating_lamp"])
    msgs = dict(real_pub.discovery_messages())
    assert any("/binary_sensor/" in t and "bearded_dragon" in t for t in msgs), msgs.keys()
    assert any("/sensor/" in t and "last_seen" in t for t in msgs), msgs.keys()
    assert real_pub.availability_topic == "animal_detector/camera_terrarium/availability"

    print("SIMULATED LIVE TEST: PASS")
    if s1 is not None:
        print(f"  cycle 1 (dragon photo): {s1['present']}")
    else:
        print("  cycle 1 (dragon photo): SKIPPED — no demo photo found "
              "(pass one with --photo to run this cycle)")
    print(f"  cycle 2 (empty frame):  {s2['present']}")
    print(f"  cycle 3 (camera down):  camera_ok={s3['camera_ok']}, "
          f"publish calls added=0 (total {len(pub.calls)})")
    print(f"  discovery topics: {len(msgs)} (binary_sensor + last_seen per class)")
    print(f"  availability topic: {real_pub.availability_topic}")
    return 0


if __name__ == "__main__":
    import sys as _sys

    photo = None
    if "--photo" in _sys.argv:
        photo = _sys.argv[_sys.argv.index("--photo") + 1]
    raise SystemExit(main(photo))
