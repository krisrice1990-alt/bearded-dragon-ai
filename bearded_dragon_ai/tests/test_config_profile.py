"""The example dragon profile loads as valid add-on config."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from config import ConfigError, load_config

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
PROFILE_OPTIONS = os.path.join(
    REPO, "examples", "profile_01_bearded_dragon", "options.json"
)


class TestProfileConfig(unittest.TestCase):
    def test_example_profile_parses(self):
        cfg = load_config(PROFILE_OPTIONS)
        self.assertEqual(cfg["camera_entity"], "camera.terrarium")
        self.assertEqual(cfg["scan_interval"], 10)
        self.assertEqual(cfg["confidence_threshold"], 0.45)
        self.assertTrue(cfg["model_path"].endswith(".onnx"))
        self.assertTrue(cfg["labelmap_path"].endswith(".txt"))

    def test_defaults_fill_in_safely(self):
        cfg = load_config("/nonexistent/options.json")
        self.assertEqual(cfg["mqtt_port"], 1883)
        self.assertIn("uncertainty_low", cfg)
        self.assertIn("uncertain_dir", cfg)

    def test_scan_interval_range_two_seconds_to_one_hour(self):
        import json
        import tempfile

        def load_with(value):
            with tempfile.NamedTemporaryFile(
                "w", suffix=".json", delete=False
            ) as fh:
                json.dump(
                    {"camera_entity": "camera.x", "scan_interval": value}, fh
                )
                path = fh.name
            try:
                return load_config(path)
            finally:
                os.unlink(path)

        self.assertEqual(load_with(2)["scan_interval"], 2)
        self.assertEqual(load_with(3600)["scan_interval"], 3600)
        with self.assertRaises(ConfigError):
            load_with(1)
        with self.assertRaises(ConfigError):
            load_with(3601)

    def test_zones_json_syncs_classics_on_load(self):
        import json
        import tempfile

        zones = [
            {"id": "basking", "name": "Basking", "classic": "basking",
             "shape": "poly",
             "points": [[0.5, 0.1], [0.9, 0.05], [0.95, 0.4]]},
            {"id": "c1", "name": "Rock", "classic": None,
             "shape": "rect", "points": [[0.1, 0.1], [0.2, 0.2]]},
        ]
        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as fh:
            json.dump({"zones_json": json.dumps(zones)}, fh)
            path = fh.name
        try:
            cfg = load_config(path)
        finally:
            os.unlink(path)
        self.assertEqual(cfg["basking_zone"], [0.5, 0.05, 0.95, 0.4])
        self.assertEqual(cfg["hide_zone"], [])  # removed
        self.assertEqual(cfg["feed_zone"], [])  # removed
        self.assertEqual(
            [z["name"] for z in json.loads(cfg["zones_json"])],
            ["Basking", "Rock"])

    def test_zones_json_empty_keeps_classic_defaults(self):
        cfg = load_config("/nonexistent/options.json")
        self.assertEqual(cfg["zones_json"], "")
        self.assertEqual(cfg["basking_zone"], [0.55, 0.05, 0.95, 0.45])

    def test_malformed_zones_json_rejected_on_load(self):
        import json
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as fh:
            json.dump({"zones_json": "[{oops"}, fh)
            path = fh.name
        try:
            with self.assertRaises(ConfigError):
                load_config(path)
        finally:
            os.unlink(path)

    def test_bad_camera_entity_rejected(self):
        import json
        import tempfile

        with tempfile.NamedTemporaryFile(
            "w", suffix=".json", delete=False
        ) as fh:
            json.dump({"camera_entity": "not_a_camera"}, fh)
            path = fh.name
        with self.assertRaises(ConfigError):
            load_config(path)
        os.unlink(path)


if __name__ == "__main__":
    unittest.main()
