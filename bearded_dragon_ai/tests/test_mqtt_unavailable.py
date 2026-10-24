"""MQTT broker configured but unreachable: plain error, not a crash.

Regression tests for the startup path. A refused broker connection
must behave like a missing broker: the publisher raises MqttError
naming the host:port, and main() logs "MQTT unavailable", returns
exit code 2, and writes NO crash report — an expected environment
failure is not a crash.
"""
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from mqtt_pub import MqttError, MqttPublisher

SETTINGS = {
    "host": "127.0.0.1",
    "port": 59999,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}


class RefusingClient:
    """Paho-shaped fake whose connect() is refused, like a dead broker."""

    def username_pw_set(self, username, password):
        pass

    def tls_set(self, **kwargs):
        pass

    def will_set(self, topic, payload=None, qos=0, retain=False):
        pass

    def connect(self, host, port, keepalive=60):
        raise ConnectionRefusedError(111, "Connection refused")

    def loop_start(self):
        pass


class FakeHA:
    def get_mqtt_service(self):
        return None

    def notify(self, service, title, message):
        pass


class FakeDetector:
    mode = "model"
    class_names = ("bearded_dragon",)


class TestUnreachableBroker(unittest.TestCase):
    def test_connect_converts_refusal_to_mqtt_error(self):
        pub = MqttPublisher(
            SETTINGS,
            "camera.terrarium",
            ["bearded_dragon"],
            client=RefusingClient(),
        )
        with self.assertRaises(MqttError) as ctx:
            pub.connect()
        self.assertIn("127.0.0.1:59999", str(ctx.exception))
        self.assertIn("connection refused", str(ctx.exception).lower())

    def test_main_returns_2_and_writes_no_crash_log(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "camera_entity": "camera.terrarium",
                "log_level": "info",
                "notify_service": "",
                "notify_events": ["crash"],
                "crash_log_dir": tmp,
                "mqtt_host": "127.0.0.1",
                "mqtt_port": 59999,
                "mqtt_username": "addons",
                "mqtt_password": "secret",
                "mqtt_use_tls": False,
                "discovery_prefix": "homeassistant",
            }
            real_publisher = worker_main.MqttPublisher

            def refusing_publisher(
                settings, entity, classes, discovery_prefix="homeassistant",
                activity_enabled=False
            ):
                return real_publisher(
                    settings,
                    entity,
                    classes,
                    discovery_prefix=discovery_prefix,
                    activity_enabled=activity_enabled,
                    client=RefusingClient(),
                )

            saved = (
                worker_main.load_config,
                worker_main.HomeAssistantAPI,
                worker_main.make_detector,
                worker_main.MqttPublisher,
            )
            worker_main.load_config = lambda: dict(cfg)
            worker_main.HomeAssistantAPI = FakeHA
            worker_main.make_detector = lambda config: (FakeDetector(), "model")
            worker_main.MqttPublisher = refusing_publisher
            try:
                rc = worker_main.main()
            finally:
                (
                    worker_main.load_config,
                    worker_main.HomeAssistantAPI,
                    worker_main.make_detector,
                    worker_main.MqttPublisher,
                ) = saved
            self.assertEqual(rc, 2)
            leftovers = [f for f in os.listdir(tmp) if f.startswith("crash_")]
            self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
