"""Learning App inbox: contract parsing, storage, sensors, wiring.

Implements the test side of docs/LEARNING_CONTRACT.md: message
validation (each failure class), event_id dedupe, persistence across
store reopen, stats (incl. last_confirmed_activity skipping
unconfirmed records), learning discovery payloads, exact subscribe
topics, and the main-loop message handler surviving malformed input.
"""
import json
import os
import sys
import tempfile
import types
import unittest
import uuid

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import main as worker_main
from learning_inbox import LearningStore, parse_event, parse_status
from mqtt_pub import LEARNING_SENSORS, MqttPublisher

SETTINGS = {
    "host": "broker.local",
    "port": 1883,
    "username": "addons",
    "password": "secret",
    "use_tls": False,
}

NODE = "camera_terrarium"
INBOX_TOPIC = f"animal_detector/{NODE}/learning/inbox"
STATUS_TOPIC = f"animal_detector/{NODE}/learning/status"


def make_event(**overrides) -> bytes:
    event = {
        "event_id": str(uuid.uuid4()),
        "type": "learning_example",
        "version": 1,
        "captured_at": "2026-10-24T17:00:00Z",
        "confirmed_label": "bearded_dragon",
        "behaviour_tag": "basking",
        "box": {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4},
        "camera_id": "camera.terrarium",
        "model_name": "bearded_dragon.onnx",
        "model_version": "v1",
        "ai_prediction": "bearded_dragon",
        "ai_confidence": 0.9,
        "verification": "confirmed",
        "notes": "",
        "image_included": False,
    }
    event.update(overrides)
    return json.dumps(event).encode("utf-8")


def make_status(**overrides) -> bytes:
    status = {
        "type": "learning_status",
        "version": 1,
        "app_device": "learning_app",
        "total_examples": 3,
        "pending_uploads": 2,
        "last_sync_at": "2026-10-24T17:05:00Z",
        "app_version": "0.1.0",
    }
    status.update(overrides)
    return json.dumps(status).encode("utf-8")


class FakeClient:
    """Paho-shaped recording fake (same shape as test_pipeline_smoke)."""

    def __init__(self):
        self.published = []    # (topic, payload, qos, retain)
        self.subscribed = []   # list of [(topic, qos), ...] calls
        self.creds = None
        self.will = None
        self.on_message = None

    def username_pw_set(self, username, password):
        self.creds = (username, password)

    def will_set(self, topic, payload=None, qos=0, retain=False):
        self.will = (topic, payload, retain)

    def tls_set(self, **kwargs):
        pass

    def connect(self, host, port, keepalive=60):
        self.connected_to = (host, port)

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, qos, retain))

    def subscribe(self, topics, qos=0):
        self.subscribed.append(topics)


def payload_for(client, topic):
    vals = [p for t, p, _, _ in client.published if t == topic]
    return vals[-1] if vals else None


def make_publisher(client, enable=False):
    pub = MqttPublisher(
        SETTINGS, "camera.terrarium", ["bearded_dragon"], client=client)
    if enable:
        pub.enable_learning_inbox(lambda topic, payload: None)
    return pub


class TestParseEvent(unittest.TestCase):
    def test_valid_event(self):
        event = parse_event(make_event())
        self.assertEqual(event["confirmed_label"], "bearded_dragon")
        self.assertEqual(event["behaviour_tag"], "basking")
        self.assertEqual(event["box"], {"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.4})
        self.assertEqual(event["ai_confidence"], 0.9)
        self.assertEqual(event["verification"], "confirmed")
        self.assertEqual(event["version"], 1)

    def test_valid_no_dragon_event(self):
        event = parse_event(make_event(
            confirmed_label="no_dragon", behaviour_tag=None, box=None,
            ai_prediction=None, ai_confidence=None,
            model_name=None, model_version=None))
        self.assertEqual(event["confirmed_label"], "no_dragon")
        self.assertIsNone(event["box"])
        self.assertIsNone(event["ai_confidence"])

    def test_validation_failures(self):
        raw = json.loads(make_event())
        missing_id = dict(raw)
        del missing_id["event_id"]
        missing_label = dict(raw)
        del missing_label["confirmed_label"]
        missing_camera = dict(raw)
        del missing_camera["camera_id"]
        cases = {
            "not json": b"{not json",
            "not an object": b"[1, 2]",
            "wrong type": make_event(type="learning_status"),
            "wrong version": make_event(version=2),
            "missing event_id": json.dumps(missing_id).encode(),
            "empty event_id": make_event(event_id=" "),
            "missing confirmed_label": json.dumps(missing_label).encode(),
            "bad confirmed_label": make_event(confirmed_label="dragon"),
            "bad behaviour_tag": make_event(behaviour_tag="sleeping"),
            "bad ai_prediction": make_event(ai_prediction="cat"),
            "bad verification": make_event(verification="guessed"),
            "missing camera_id": json.dumps(missing_camera).encode(),
            "bad captured_at": make_event(captured_at="yesterday"),
            "box out of range": make_event(
                box={"x": 1.5, "y": 0.2, "w": 0.3, "h": 0.4}),
            "box negative": make_event(
                box={"x": 0.1, "y": -0.2, "w": 0.3, "h": 0.4}),
            "box zero width": make_event(
                box={"x": 0.1, "y": 0.2, "w": 0.0, "h": 0.4}),
            "box zero height": make_event(
                box={"x": 0.1, "y": 0.2, "w": 0.3, "h": 0.0}),
            "box missing key": make_event(box={"x": 0.1, "y": 0.2, "w": 0.3}),
            "box not an object": make_event(box=[0.1, 0.2, 0.3, 0.4]),
            "confidence above 1": make_event(ai_confidence=1.5),
            "confidence below 0": make_event(ai_confidence=-0.1),
            "confidence not a number": make_event(ai_confidence="high"),
            "notes not a string": make_event(notes=42),
        }
        for name, payload in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(ValueError):
                    parse_event(payload)


class TestParseStatus(unittest.TestCase):
    def test_valid_status(self):
        status = parse_status(make_status())
        self.assertEqual(status["pending_uploads"], 2)
        self.assertEqual(status["total_examples"], 3)
        self.assertEqual(status["last_sync_at"], "2026-10-24T17:05:00Z")

    def test_valid_status_null_sync(self):
        status = parse_status(make_status(last_sync_at=None))
        self.assertIsNone(status["last_sync_at"])

    def test_status_failures(self):
        cases = {
            "wrong type": make_status(type="learning_example"),
            "wrong version": make_status(version=2),
            "negative pending": make_status(pending_uploads=-1),
            "negative total": make_status(total_examples=-1),
            "non-integer total": make_status(total_examples=1.5),
            "bad last_sync_at": make_status(last_sync_at="soon"),
            "missing app_version": json.dumps(
                {k: v for k, v in json.loads(make_status()).items()
                 if k != "app_version"}).encode(),
        }
        for name, payload in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(ValueError):
                    parse_status(payload)


class TestLearningStore(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db_path = os.path.join(self.tmp.name, "learning.db")

    def test_insert_and_dedupe(self):
        store = LearningStore(self.db_path)
        event = parse_event(make_event())
        self.assertEqual(store.insert_event(event), "inserted")
        self.assertEqual(store.insert_event(event), "duplicate")
        stats = store.stats()
        self.assertEqual(stats["total"], 1)
        self.assertEqual(stats["by_label"], {"bearded_dragon": 1})
        store.close()

    def test_persistence_across_reopen(self):
        store = LearningStore(self.db_path)
        store.insert_event(parse_event(make_event()),
                           received_at="2026-10-24T17:00:00Z")
        store.insert_event(parse_event(make_event(
            confirmed_label="no_dragon", box=None, behaviour_tag=None)),
            received_at="2026-10-24T17:01:00Z")
        store.close()

        reopened = LearningStore(self.db_path)
        stats = reopened.stats()
        self.assertEqual(stats["total"], 2)
        self.assertEqual(
            stats["by_label"], {"bearded_dragon": 1, "no_dragon": 1})
        self.assertEqual(stats["last_sync"], "2026-10-24T17:01:00Z")
        reopened.close()

    def test_last_confirmed_activity_skips_unconfirmed(self):
        store = LearningStore(self.db_path)
        store.insert_event(
            parse_event(make_event(behaviour_tag="basking")),
            received_at="2026-10-24T10:00:00Z")
        # Newer, but unconfirmed: must NOT become the activity stat.
        store.insert_event(
            parse_event(make_event(
                behaviour_tag="eating", verification="unconfirmed")),
            received_at="2026-10-24T11:00:00Z")
        # Newest of all, confirmed, but no behaviour tag: also skipped.
        store.insert_event(
            parse_event(make_event(behaviour_tag=None)),
            received_at="2026-10-24T12:00:00Z")
        self.assertEqual(
            store.stats()["last_confirmed_activity"], "basking")
        store.insert_event(
            parse_event(make_event(
                behaviour_tag="moving", verification="corrected")),
            received_at="2026-10-24T13:00:00Z")
        stats = store.stats()
        self.assertEqual(stats["last_confirmed_activity"], "moving")
        self.assertEqual(stats["total"], 4)
        self.assertEqual(stats["last_sync"], "2026-10-24T13:00:00Z")
        store.close()

    def test_empty_store_stats(self):
        store = LearningStore(self.db_path)
        stats = store.stats()
        self.assertEqual(stats["total"], 0)
        self.assertIsNone(stats["last_sync"])
        self.assertIsNone(stats["last_confirmed_activity"])
        self.assertEqual(stats["by_label"], {})
        store.close()


class TestLearningDiscoveryAndSubscribe(unittest.TestCase):
    def test_no_learning_sensors_until_enabled(self):
        client = FakeClient()
        pub = make_publisher(client, enable=False)
        topics = [t for t, _ in pub.discovery_messages()]
        self.assertFalse(any("learning" in t for t in topics))

    def test_discovery_contains_four_learning_sensors(self):
        client = FakeClient()
        pub = make_publisher(client, enable=True)
        msgs = dict(pub.discovery_messages())
        self.assertEqual(
            {key for key, _ in LEARNING_SENSORS},
            {"examples_total", "pending_uploads", "last_sync",
             "last_confirmed_activity"})
        for key, device_class in LEARNING_SENSORS:
            topic = f"homeassistant/sensor/{NODE}_learning_{key}/config"
            self.assertIn(topic, msgs)
            cfg = json.loads(msgs[topic])
            self.assertEqual(
                cfg["state_topic"], f"animal_detector/{NODE}/learning/{key}")
            self.assertEqual(
                cfg["unique_id"], f"animal_detector_{NODE}_learning_{key}")
            self.assertEqual(
                cfg["device"]["identifiers"], [f"animal_detector_{NODE}"])
            if device_class:
                self.assertEqual(cfg["device_class"], device_class)

    def test_subscribe_topics_exactly_as_contract(self):
        client = FakeClient()
        pub = make_publisher(client, enable=True)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        # enable_learning_inbox subscribes immediately (client already
        # set) and _on_connect resubscribes; every call must carry
        # exactly the two contract topics at QoS 1.
        self.assertTrue(client.subscribed)
        for call in client.subscribed:
            self.assertEqual(call, [(INBOX_TOPIC, 1), (STATUS_TOPIC, 1)])
        self.assertEqual(pub.learning_topics(), [INBOX_TOPIC, STATUS_TOPIC])

    def test_no_subscribe_when_not_enabled(self):
        client = FakeClient()
        pub = make_publisher(client, enable=False)
        pub.connect()
        pub._on_connect(client, None, None, 0)
        self.assertEqual(client.subscribed, [])
        self.assertIsNone(client.on_message)


class TestPublishLearningStats(unittest.TestCase):
    def _connected_publisher(self):
        client = FakeClient()
        pub = make_publisher(client, enable=True)
        pub.connect()
        return pub, client

    def test_pending_not_published_without_status(self):
        pub, client = self._connected_publisher()
        pub.publish_learning_stats(
            {"total": 5, "last_sync": "2026-10-24T17:00:00Z",
             "last_confirmed_activity": "basking", "by_label": {}}, None)
        base = f"animal_detector/{NODE}/learning"
        self.assertEqual(payload_for(client, f"{base}/examples_total"), "5")
        self.assertEqual(
            payload_for(client, f"{base}/last_sync"), "2026-10-24T17:00:00Z")
        self.assertEqual(
            payload_for(client, f"{base}/last_confirmed_activity"), "basking")
        # No status seen: pending is never invented.
        self.assertIsNone(payload_for(client, f"{base}/pending_uploads"))
        for _, _, qos, retain in client.published:
            self.assertEqual(qos, 1)
            self.assertTrue(retain)

    def test_pending_and_last_sync_from_status(self):
        pub, client = self._connected_publisher()
        status = parse_status(make_status(
            pending_uploads=2, last_sync_at="2026-10-24T18:00:00Z"))
        pub.publish_learning_stats(
            {"total": 5, "last_sync": "2026-10-24T17:00:00Z",
             "last_confirmed_activity": None, "by_label": {}}, status)
        base = f"animal_detector/{NODE}/learning"
        self.assertEqual(payload_for(client, f"{base}/pending_uploads"), "2")
        # Newest of store / status wins.
        self.assertEqual(
            payload_for(client, f"{base}/last_sync"), "2026-10-24T18:00:00Z")
        self.assertIsNone(
            payload_for(client, f"{base}/last_confirmed_activity"))


class TestLearningHandler(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LearningStore(os.path.join(self.tmp.name, "learning.db"))
        self.addCleanup(self.store.close)
        self.client = FakeClient()
        self.pub = make_publisher(self.client, enable=True)
        self.pub.connect()
        self.handler = worker_main.LearningHandler(self.store, self.pub)

    def test_inbox_message_stores_and_publishes(self):
        payload = make_event()
        self.handler(INBOX_TOPIC, payload)
        self.assertEqual(self.store.stats()["total"], 1)
        base = f"animal_detector/{NODE}/learning"
        self.assertEqual(
            payload_for(self.client, f"{base}/examples_total"), "1")
        # Redelivery of the same event_id: still exactly one row.
        self.handler(INBOX_TOPIC, payload)
        self.assertEqual(self.store.stats()["total"], 1)

    def test_status_message_updates_pending(self):
        self.handler(INBOX_TOPIC, make_event())
        self.assertEqual(self.store.stats()["total"], 1)
        self.handler(STATUS_TOPIC, make_status(pending_uploads=7))
        base = f"animal_detector/{NODE}/learning"
        self.assertEqual(
            payload_for(self.client, f"{base}/pending_uploads"), "7")
        self.assertIsNotNone(self.handler.last_status)

    def test_malformed_messages_never_raise(self):
        self.handler(INBOX_TOPIC, b"{not json")
        self.handler(INBOX_TOPIC, make_event(confirmed_label="dragon"))
        self.handler(INBOX_TOPIC, make_event(version=99))
        self.handler(STATUS_TOPIC, b"[1, 2]")
        self.handler(STATUS_TOPIC, make_status(pending_uploads=-3))
        self.handler("animal_detector/other/learning/inbox", make_event())
        self.assertEqual(self.store.stats()["total"], 0)
        self.assertIsNone(self.handler.last_status)

    def test_publisher_dispatch_survives_malformed(self):
        # Route inbound messages through the real handler, as main() does.
        self.pub.enable_learning_inbox(self.handler)
        msg = types.SimpleNamespace(topic=INBOX_TOPIC, payload=b"junk")
        self.pub._on_message(self.client, None, msg)  # must not raise
        self.assertEqual(self.store.stats()["total"], 0)
        msg = types.SimpleNamespace(topic=INBOX_TOPIC, payload=make_event())
        self.pub._on_message(self.client, None, msg)
        self.assertEqual(self.store.stats()["total"], 1)


if __name__ == "__main__":
    unittest.main()
