"""MQTT phone lessons (v1.12.59, Dragon Learning contract v2).

The shipped MqttPublisher is publish-only until main.py opts in
via enable_phone_lessons(handler) — the opt-in subscribe
pattern ported from the learning branch's enable_learning_inbox,
retargeted from the dead learning inbox to phone lessons.

Pinned here: discovery output is byte-identical whether the
inbox is enabled or not (the feature adds NO sensors); the v2
frame/meta topics are subscribed on connect and REsubscribed on
reconnect; enabling after connect subscribes immediately; a
handler that raises does not kill on_message; ack topics and
payloads are well-formed (fake client, per the existing mqtt
test patterns).
"""
import json
import os
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from mqtt_pub import MqttPublisher  # noqa: E402

SETTINGS = {
    "host": "192.0.2.10",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}

EVENT = "12345678-1234-1234-1234-1234567890ab"


class FakeClient:
    """Paho-shaped fake recording publishes and subscribes."""

    def __init__(self):
        self.published = []      # (topic, payload, qos, retain)
        self.subscriptions = []  # the raw argument of each subscribe()
        self.on_connect = None
        self.on_message = None
        self.connected_to = None

    def username_pw_set(self, username, pw):
        pass

    def tls_set(self, **kwargs):
        pass

    def will_set(self, topic, payload=None, qos=0, retain=False):
        pass

    def connect(self, host, port, keepalive=60):
        self.connected_to = (host, port)

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload=None, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))

    def subscribe(self, topics):
        self.subscriptions.append(topics)


def make_pub(client=None, enabled=False, handler=None):
    client = client if client is not None else FakeClient()
    pub = MqttPublisher(SETTINGS, "", ["bearded_dragon"], client=client)
    if enabled:
        pub.enable_phone_lessons(handler or (lambda topic, payload: None))
    return pub, client


def make_live_pub(enabled=False, handler=None):
    """A publisher whose client is built by connect() (the
    production shape: the client does not exist until connect,
    so enabling before connect cannot subscribe early)."""
    client = FakeClient()
    pub = MqttPublisher(SETTINGS, "", ["bearded_dragon"])
    pub._build_client = lambda: client
    if enabled:
        pub.enable_phone_lessons(handler or (lambda topic, payload: None))
    return pub, client


class TestTopics(unittest.TestCase):
    def test_v2_topic_helpers(self):
        pub, _client = make_pub()
        self.assertEqual(pub.node, "direct_rtsp")
        self.assertEqual(
            pub.learning_v2_frame_topic(),
            "animal_detector/direct_rtsp/learning/v2/frame/+")
        self.assertEqual(
            pub.learning_v2_meta_topic(),
            "animal_detector/direct_rtsp/learning/v2/meta/+")
        self.assertEqual(
            pub.learning_v2_ack_topic(EVENT),
            f"animal_detector/direct_rtsp/learning/v2/ack/{EVENT}")
        self.assertEqual(
            pub.learning_v2_topics(),
            [pub.learning_v2_frame_topic(), pub.learning_v2_meta_topic()])


class TestDiscoveryUnchanged(unittest.TestCase):
    def test_discovery_identical_enabled_vs_disabled(self):
        plain, _c1 = make_pub()
        enabled, _c2 = make_pub(enabled=True)
        self.assertEqual(plain.discovery_messages(),
                         enabled.discovery_messages())

    def test_discovery_identical_with_activity_enabled(self):
        def build(enabled):
            client = FakeClient()
            pub = MqttPublisher(SETTINGS, "camera.example",
                                ["bearded_dragon"], client=client,
                                activity_enabled=True)
            if enabled:
                pub.enable_phone_lessons(lambda t, p: None)
            return pub
        self.assertEqual(build(False).discovery_messages(),
                         build(True).discovery_messages())

    def test_on_connect_publishes_identical_messages(self):
        plain, pc = make_live_pub()
        enabled, ec = make_live_pub(enabled=True)
        plain.connect()
        enabled.connect()
        pc.on_connect(pc, None, None, 0)
        ec.on_connect(ec, None, None, 0)
        self.assertEqual(pc.published, ec.published)


class TestSubscribe(unittest.TestCase):
    def test_no_subscribe_and_no_on_message_when_disabled(self):
        pub, client = make_live_pub()
        pub.connect()
        self.assertIsNone(client.on_message)
        client.on_connect(client, None, None, 0)
        self.assertEqual(client.subscriptions, [])

    def test_subscribe_on_connect(self):
        pub, client = make_live_pub(enabled=True)
        pub.connect()
        self.assertIsNotNone(client.on_message)
        client.on_connect(client, None, None, 0)
        self.assertEqual(
            client.subscriptions,
            [[("animal_detector/direct_rtsp/learning/v2/frame/+", 1),
              ("animal_detector/direct_rtsp/learning/v2/meta/+", 1)]])

    def test_resubscribe_on_reconnect(self):
        pub, client = make_live_pub(enabled=True)
        pub.connect()
        client.on_connect(client, None, None, 0)
        client.on_connect(client, None, None, 0)
        self.assertEqual(len(client.subscriptions), 2)
        self.assertEqual(client.subscriptions[0],
                         client.subscriptions[1])

    def test_enable_after_connect_subscribes_immediately(self):
        # The production wiring: main.py enables phone lessons on
        # the already-connected publisher returned by
        # connect_mqtt_publisher — the subscribe must happen at
        # enable time, not wait for a reconnect.
        pub, client = make_live_pub()
        pub.connect()
        client.on_connect(client, None, None, 0)
        self.assertEqual(client.subscriptions, [])
        pub.enable_phone_lessons(lambda t, p: None)
        self.assertIsNotNone(client.on_message)
        self.assertEqual(len(client.subscriptions), 1)


class FakeMsg:
    def __init__(self, topic, payload):
        self.topic = topic
        self.payload = payload


class TestOnMessage(unittest.TestCase):
    def test_handler_receives_topic_and_payload(self):
        seen = []
        pub, client = make_live_pub(
            enabled=True, handler=lambda t, p: seen.append((t, p)))
        pub.connect()
        topic = f"animal_detector/direct_rtsp/learning/v2/meta/{EVENT}"
        client.on_message(client, None, FakeMsg(topic, b"{}"))
        self.assertEqual(seen, [(topic, b"{}")])

    def test_raising_handler_does_not_kill_on_message(self):
        def boom(topic, payload):
            raise RuntimeError("handler exploded")

        pub, client = make_live_pub(enabled=True, handler=boom)
        pub.connect()
        # Must not propagate: paho's network thread would die.
        client.on_message(client, None, FakeMsg("t", b"p"))
        pub._on_message(client, None, FakeMsg("t", b"p"))


class TestAckPublish(unittest.TestCase):
    def test_ack_topic_and_payload_well_formed(self):
        pub, client = make_live_pub(enabled=True)
        pub.connect()
        ack = {"event_id": EVENT, "status": "filed", "filed": True}
        pub.publish_phone_ack(EVENT, ack)
        topic, payload, qos, retain = client.published[-1]
        self.assertEqual(
            topic,
            f"animal_detector/direct_rtsp/learning/v2/ack/{EVENT}")
        self.assertEqual(json.loads(payload), ack)
        self.assertEqual(qos, 1)
        self.assertFalse(retain)


if __name__ == "__main__":
    unittest.main()
