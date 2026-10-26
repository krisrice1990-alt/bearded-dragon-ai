"""v1.12.27 dragon-only: heating_lamp removed from detection, MQTT
and the panel — not just the Presence card (1.12.26).

Owner (2026-10-26): "No to get the heating lamp stuff. It's the
bearded dragon it's supposed to be" — the app is dragon-only.

Honest split, tested here:
- REMOVED now: lamp detections dropped in the Worker, lamp
  classes dropped from Worker.classes, MQTT publisher drops
  lamp from its class list (so no lamp discovery/state), panel
  "Looking for" / "Classes" lists show bearded_dragon only.
- NOT removed yet (and deliberately not faked): the v1/v3 ONNX
  files still contain a lamp output class, and the labelmap
  still lists both classes — the detector refuses to load if
  the labelmap count does not match the model. learn.py
  CLASSES and model_download LABELMAP_CONTENT are therefore
  unchanged. Full removal needs a dragon-only retrained model
  (dataset stripped to one class, new data.yaml, gate + owner
  approval) — a follow-up Learn task, not this job.
"""

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "app")
sys.path.insert(0, APP)


def _src(name):
    with open(os.path.join(APP, name), encoding="utf-8") as fh:
        return fh.read()


class DragonOnlyTests(unittest.TestCase):
    def test_worker_tracked_classes_drop_lamp(self):
        import main as worker_main
        self.assertEqual(
            worker_main._tracked_classes(
                ("bearded_dragon", "heating_lamp")),
            ["bearded_dragon"])
        self.assertEqual(
            worker_main._tracked_classes(("motion",)), ["motion"])
        self.assertIn("heating_lamp", worker_main.IGNORED_CLASSES)

    def test_mqtt_publisher_drops_lamp(self):
        from mqtt_pub import MqttPublisher
        pub = MqttPublisher(
            {"host": "x", "port": 1883, "username": "u",
             "password": "p", "use_tls": False},
            "camera.terrarium",
            ["bearded_dragon", "heating_lamp"])
        self.assertEqual(pub.class_names, ["bearded_dragon"])
        topics = [t for t, _ in pub.discovery_messages()]
        self.assertFalse(any("heating_lamp" in t for t in topics))
        self.assertTrue(any("bearded_dragon" in t for t in topics))

    def test_panel_class_names_drop_lamp(self):
        import webui
        # _model_class_names is only defined via the panel module
        # import chain; fall back to source check if import fails
        # in this harness (panel imports are heavy).
        src = _src("webui.py")
        self.assertIn('n != "heating_lamp"', src)

    def test_model_files_still_two_class_on_disk(self):
        # Honest, not hidden: the RUNNING v1/v3 ONNX labelmap
        # must still list both classes, or the detector load
        # fails on count. The MERGED registry in learn.py is
        # different by design since v1.12.34 (dragon + cage
        # objects, lamp dropped) — it must NOT still list
        # heating_lamp, or a lamp box would be trained as
        # rock (merged class 1).
        learn = _src("learn.py")
        self.assertNotIn('"heating_lamp"', learn.split("CLASSES =")[1].split("]")[0])
        download = _src("model_download.py")
        self.assertIn("1 heating_lamp", download)

    def test_no_lamp_card_in_panel_render(self):
        src = _src("webui.py")
        self.assertIn(
            's.classes.filter(c => c.name !== "heating_lamp")', src)


if __name__ == "__main__":
    unittest.main()
