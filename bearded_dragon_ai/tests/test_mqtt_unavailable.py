"""MQTT broker configured but unreachable: plain error, not a crash.

Regression tests for the startup path. A refused broker connection
must behave like a missing broker: the publisher raises MqttError
naming the host:port, and main() logs "MQTT unavailable", returns
exit code 2, and writes NO crash report — an expected environment
failure is not a crash.

Since v1.5.2 startup WAITS for the broker first (retrying for up
to MQTT_WAIT_SECONDS — after a reboot the broker add-on can start
slower than this one), so these tests shrink the wait window to
milliseconds; TestMqttStartupWait covers the waiting itself.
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
                worker_main.MQTT_WAIT_SECONDS,
                worker_main.MQTT_RETRY_SECONDS,
            )
            worker_main.load_config = lambda: dict(cfg)
            worker_main.HomeAssistantAPI = FakeHA
            worker_main.make_detector = lambda config: (FakeDetector(), "model")
            worker_main.MqttPublisher = refusing_publisher
            # Shrink the startup broker wait: the refusal must
            # still end at exit 2, just without ten real minutes.
            worker_main.MQTT_WAIT_SECONDS = 0.3
            worker_main.MQTT_RETRY_SECONDS = 0.05
            try:
                rc = worker_main.main()
            finally:
                (
                    worker_main.load_config,
                    worker_main.HomeAssistantAPI,
                    worker_main.make_detector,
                    worker_main.MqttPublisher,
                    worker_main.MQTT_WAIT_SECONDS,
                    worker_main.MQTT_RETRY_SECONDS,
                ) = saved
            self.assertEqual(rc, 2)
            leftovers = [f for f in os.listdir(tmp) if f.startswith("crash_")]
            self.assertEqual(leftovers, [])


class FakePublisher:
    """Publisher stand-in: connect() succeeds unless scripted."""

    node = "direct_rtsp"

    def __init__(self, fail=False):
        self.fail = fail
        self.connected = False
        self.phone_lessons_handler = None
        self.teach_handler = None
        self.teach_reconnect = None
        self.teach_request_handler = None

    def connect(self):
        if self.fail:
            raise MqttError("broker at 127.0.0.1:59999: connection refused")
        self.connected = True

    def disconnect(self):
        self.connected = False

    def enable_phone_lessons(self, handler):
        # v1.12.59: main() wires phone lessons onto the publisher
        # right after connect; the stand-in records the handler.
        self.phone_lessons_handler = handler

    def publish_phone_ack(self, event_id, ack):
        pass

    def enable_teach(self, handler, on_reconnect=None,
                     request_handler=None):
        # Teach contract v1: main() wires teach-to-phone onto the
        # publisher the same way; the stand-in records the
        # handlers and swallows the teach publishes the sync
        # engine makes against it.
        self.teach_handler = handler
        self.teach_reconnect = on_reconnect
        self.teach_request_handler = request_handler

    def publish_teach_request_status(self, request_id, status):
        pass

    def publish_teach_ack(self, question_id, ack):
        pass

    def publish_teach_question(self, question_id, payload):
        pass

    def publish_teach_meta(self, question_id, meta):
        pass

    def withdraw_teach_question(self, question_id):
        pass

    def publish_teach_queue(self, queue):
        pass


HELPER_CFG = {
    "camera_entity": "camera.terrarium",
    "discovery_prefix": "homeassistant",
    "activity_enabled": False,
}


class TestMqttStartupWait(unittest.TestCase):
    """The broker wait (v1.5.2): retry, proceed when it appears,
    and give up with the same error only after the window."""

    def setUp(self):
        self._saved = (
            worker_main.resolve_mqtt_settings,
            worker_main.MqttPublisher,
        )
        self.addCleanup(self._restore)

    def _restore(self):
        (worker_main.resolve_mqtt_settings,
         worker_main.MqttPublisher) = self._saved

    def test_resolution_retried_until_broker_appears(self):
        attempts = {"resolve": 0}
        good = FakePublisher()

        def resolve(config, ha):
            attempts["resolve"] += 1
            if attempts["resolve"] < 3:
                raise MqttError(
                    "no MQTT broker configured (Supervisor service "
                    "not found and mqtt_host is empty)")
            return dict(SETTINGS)

        worker_main.resolve_mqtt_settings = resolve
        worker_main.MqttPublisher = lambda *a, **kw: good
        publisher = worker_main.connect_mqtt_publisher(
            HELPER_CFG, FakeHA(), ["bearded_dragon"],
            wait_seconds=5.0, retry_seconds=0.01, sleep=lambda s: None)
        self.assertIs(publisher, good)
        self.assertTrue(good.connected)
        self.assertEqual(attempts["resolve"], 3)

    def test_connect_refusal_retried_then_raises(self):
        made = []

        def factory(*a, **kw):
            pub = FakePublisher(fail=True)
            made.append(pub)
            return pub

        worker_main.resolve_mqtt_settings = lambda config, ha: dict(SETTINGS)
        worker_main.MqttPublisher = factory
        with self.assertRaises(MqttError):
            worker_main.connect_mqtt_publisher(
                HELPER_CFG, FakeHA(), ["bearded_dragon"],
                wait_seconds=0.15, retry_seconds=0.05)
        self.assertGreaterEqual(len(made), 2)

    def test_window_expiry_raises_the_same_clear_error(self):
        def resolve(config, ha):
            raise MqttError(
                "no MQTT broker configured (Supervisor service not "
                "found and mqtt_host is empty)")

        worker_main.resolve_mqtt_settings = resolve
        with self.assertRaises(MqttError) as ctx:
            worker_main.connect_mqtt_publisher(
                HELPER_CFG, FakeHA(), ["bearded_dragon"],
                wait_seconds=0.15, retry_seconds=0.05)
        self.assertIn("no MQTT broker configured", str(ctx.exception))

    def test_main_proceeds_when_broker_appears_on_later_retry(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg = {
                "camera_entity": "camera.terrarium",
                "log_level": "info",
                "notify_service": "",
                "notify_events": ["crash"],
                "crash_log_dir": tmp,
                "uncertain_dir": os.path.join(tmp, "uncertain"),
                # Keep the test self-contained.  Production defaults to
                # /share, but a CI runner must not need that mount merely to
                # create the per-install pairing token.
                "feedback_root": os.path.join(tmp, "feedback"),
                "panel_enabled": False,
                "mqtt_host": "127.0.0.1",
                "mqtt_port": 59999,
                "mqtt_username": "addons",
                "mqtt_password": "secret",
                "mqtt_use_tls": False,
                "discovery_prefix": "homeassistant",
            }
            good = FakePublisher()
            calls = {"n": 0}

            def factory(*a, **kw):
                calls["n"] += 1
                if calls["n"] == 1:
                    return FakePublisher(fail=True)  # broker not up yet
                return good

            class FakeWorker:
                publisher = None

                def __init__(self, config, ha, detector, publisher,
                             collector, tracker=None, panel=None,
                             rtsp_source=None, internet_detector=None,
                             internet_error=None):
                    FakeWorker.publisher = publisher

                def run_forever(self):
                    raise KeyboardInterrupt

                def stop_sources(self):
                    pass

            saved = (
                worker_main.load_config,
                worker_main.HomeAssistantAPI,
                worker_main.make_detector,
                worker_main.Worker,
                worker_main.MQTT_WAIT_SECONDS,
                worker_main.MQTT_RETRY_SECONDS,
            )
            worker_main.load_config = lambda: dict(cfg)
            worker_main.HomeAssistantAPI = FakeHA
            worker_main.make_detector = (
                lambda config: (FakeDetector(), "model"))
            # The helper in main.py constructs the module-global
            # MqttPublisher each attempt; the real resolve runs off
            # the config's mqtt_host.
            worker_main.MqttPublisher = factory
            worker_main.Worker = FakeWorker
            worker_main.MQTT_WAIT_SECONDS = 5.0
            worker_main.MQTT_RETRY_SECONDS = 0.01
            try:
                rc = worker_main.main()
            finally:
                (
                    worker_main.load_config,
                    worker_main.HomeAssistantAPI,
                    worker_main.make_detector,
                    worker_main.Worker,
                    worker_main.MQTT_WAIT_SECONDS,
                    worker_main.MQTT_RETRY_SECONDS,
                ) = saved
            # Startup proceeded past the broker wait (first attempt
            # refused, second connected) into the worker, which the
            # KeyboardInterrupt then ends cleanly: exit 0.
            self.assertEqual(rc, 0)
            self.assertEqual(calls["n"], 2)
            self.assertIs(FakeWorker.publisher, good)
            self.assertFalse(good.connected)  # disconnected at shutdown


if __name__ == "__main__":
    unittest.main()
