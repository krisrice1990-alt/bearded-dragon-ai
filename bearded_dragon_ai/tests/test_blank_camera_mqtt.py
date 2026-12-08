"""Blank camera name in direct_rtsp mode must not produce
broken MQTT topics/discovery (audit H2).

Default direct_rtsp mode leaves camera_entity blank, and
MqttPublisher used to build node="" -> device_id
"animal_detector_", topics "animal_detector//.../state"
(empty topic level) and discovery
"homeassistant/binary_sensor/_bearded_dragon/config",
plus a device name with a trailing space.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from mqtt_pub import MqttPublisher  # noqa: E402

SETTINGS = {
    "host": "127.0.0.1",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}


class TestBlankCameraMqtt(unittest.TestCase):
    def test_blank_entity_gives_well_formed_topics(self):
        pub = MqttPublisher(SETTINGS, "", ["bearded_dragon"])
        self.assertEqual(pub.node, "direct_rtsp")
        self.assertEqual(pub.device_id, "animal_detector_direct_rtsp")
        self.assertEqual(
            pub.state_topic("bearded_dragon"),
            "animal_detector/direct_rtsp/bearded_dragon/state")
        self.assertNotIn("//", pub.state_topic("bearded_dragon"))
        self.assertNotIn("//", pub.availability_topic)
        topics = [t for t, _ in pub.discovery_messages()]
        self.assertTrue(topics)
        for topic in topics:
            self.assertNotIn("//", topic)
            self.assertFalse(topic.split("/")[-2].startswith("_"),
                             topic)

    def test_blank_entity_device_name_has_no_trailing_space(self):
        pub = MqttPublisher(SETTINGS, "", ["bearded_dragon"])
        device = pub._device_block()
        self.assertEqual(device["name"],
                         "Bearded Dragon Detector (Direct RTSP)")
        self.assertNotEqual(device["name"].strip(), "")

    def test_whitespace_only_entity_behaves_like_blank(self):
        pub = MqttPublisher(SETTINGS, "   ", ["bearded_dragon"])
        self.assertEqual(pub.node, "direct_rtsp")

    def test_real_entity_unchanged(self):
        pub = MqttPublisher(SETTINGS, "camera.terrarium",
                            ["bearded_dragon"])
        self.assertEqual(pub.node, "camera_terrarium")
        self.assertEqual(pub.device_id,
                         "animal_detector_camera_terrarium")
        self.assertEqual(
            pub._device_block()["name"],
            "Bearded Dragon Detector camera.terrarium")

    def test_cleanup_tombstones_only_stale_detector_discovery(self):
        class Client:
            def __init__(self):
                self.published = []

            def publish(self, topic, payload, qos=0, retain=False):
                self.published.append((topic, payload, qos, retain))

        client = Client()
        pub = MqttPublisher(SETTINGS, "", ["bearded_dragon"],
                            activity_enabled=True, client=client)
        cleared = pub.clear_stale_discovery([
            "binary_sensor.bearded_dragon_detector_direct_rtsp_motion_present",
            "binary_sensor.bearded_dragon_detector_direct_rtsp_heating_lamp_present",
            "binary_sensor.animal_detector_camera_old_bearded_dragon_present",
            "binary_sensor.bearded_dragon_detector_bearded_dragon_present",
            "binary_sensor.bearded_dragon_detector_direct_rtsp_bearded_dragon_present",
            "binary_sensor.someone_elses_sensor_present",
        ])
        topics = {item[0] for item in client.published}
        self.assertEqual(cleared, len(topics))
        self.assertNotIn(
            "homeassistant/binary_sensor/direct_rtsp_bearded_dragon/config",
            topics)
        self.assertIn(
            "homeassistant/binary_sensor/direct_rtsp_motion/config", topics)
        self.assertIn(
            "homeassistant/sensor/direct_rtsp_motion_rest_minutes_today/config",
            topics)
        self.assertIn(
            "homeassistant/binary_sensor/camera_old_bearded_dragon/config",
            topics)
        self.assertIn(
            "homeassistant/sensor/camera_old_camera_status/config", topics)
        self.assertIn(
            "homeassistant/binary_sensor/_bearded_dragon/config", topics)
        self.assertTrue(all(item[1] == b"" and item[2:] == (1, True)
                            for item in client.published))


if __name__ == "__main__":
    unittest.main()
