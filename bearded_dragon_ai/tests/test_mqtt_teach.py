"""MQTT wiring for teach contract v1 (teach-to-phone).

Mirrors test_mqtt_phone_lessons' fake-client patterns. Pinned:
teach topic helpers, discovery output unchanged by the opt-in
(the feature adds NO sensors), the answer topic subscribed on
connect and REsubscribed + reconciled on reconnect, enabling
after connect subscribes immediately, dispatch separation
(teach answers never reach the v2 handler and vice versa —
SPEC §13.8), publish shapes (question/meta/queue retained
QoS 1; ack not retained), tombstone withdraws, and a raising
handler not killing on_message.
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

QID = "uncertain_20261027-081500_0.31"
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


class Msg:
    def __init__(self, topic, payload):
        self.topic = topic
        self.payload = payload


def make_pub(client=None):
    client = client if client is not None else FakeClient()
    pub = MqttPublisher(SETTINGS, "", ["bearded_dragon"], client=client)
    return pub, client


class TestTopics(unittest.TestCase):
    def test_teach_topic_helpers(self):
        pub, _ = make_pub()
        self.assertEqual(
            pub.teach_v1_question_topic(QID),
            f"animal_detector/direct_rtsp/teach/v1/question/{QID}")
        self.assertEqual(
            pub.teach_v1_meta_topic(QID),
            f"animal_detector/direct_rtsp/teach/v1/meta/{QID}")
        self.assertEqual(
            pub.teach_v1_queue_topic(),
            "animal_detector/direct_rtsp/teach/v1/queue")
        self.assertEqual(
            pub.teach_v1_answer_topic(),
            "animal_detector/direct_rtsp/teach/v1/answer/+")
        self.assertEqual(
            pub.teach_v1_ack_topic(QID),
            f"animal_detector/direct_rtsp/teach/v1/ack/{QID}")

    def test_discovery_unchanged_by_teach_opt_in(self):
        pub, _ = make_pub()
        before = pub.discovery_messages()
        pub.enable_teach(lambda topic, payload: None)
        self.assertEqual(pub.discovery_messages(), before)


class TestSubscribeLifecycle(unittest.TestCase):
    def test_subscribed_on_connect_and_resubscribed_on_reconnect(self):
        pub, client = make_pub()
        pub.enable_teach(lambda topic, payload: None)
        pub.connect()
        client.on_connect(client, None, {}, 0)
        flat = [t for batch in client.subscriptions for t, _q in batch]
        self.assertIn("animal_detector/direct_rtsp/teach/v1/answer/+",
                      flat)
        client.subscriptions.clear()
        client.on_connect(client, None, {}, 0)  # reconnect
        flat = [t for batch in client.subscriptions for t, _q in batch]
        self.assertIn("animal_detector/direct_rtsp/teach/v1/answer/+",
                      flat)

    def test_enable_after_connect_subscribes_immediately(self):
        pub, client = make_pub()
        pub.connect()
        client.on_connect(client, None, {}, 0)
        client.subscriptions.clear()
        pub.enable_teach(lambda topic, payload: None)
        flat = [t for batch in client.subscriptions for t, _q in batch]
        self.assertIn("animal_detector/direct_rtsp/teach/v1/answer/+",
                      flat)

    def test_reconnect_hook_runs_on_connect(self):
        pub, client = make_pub()
        calls = []
        pub.enable_teach(lambda topic, payload: None,
                         on_reconnect=lambda: calls.append(1))
        pub.connect()
        client.on_connect(client, None, {}, 0)
        client.on_connect(client, None, {}, 0)
        self.assertEqual(len(calls), 2)

    def test_no_teach_no_subscribe_no_hook(self):
        pub, client = make_pub()
        pub.connect()
        client.on_connect(client, None, {}, 0)
        self.assertEqual(client.subscriptions, [])


class TestDispatch(unittest.TestCase):
    def test_teach_and_v2_traffic_stay_separate(self):
        pub, client = make_pub()
        teach_got, v2_got = [], []
        pub.enable_phone_lessons(
            lambda topic, payload: v2_got.append((topic, payload)))
        pub.enable_teach(
            lambda topic, payload: teach_got.append((topic, payload)))
        pub.connect()
        client.on_connect(client, None, {}, 0)
        teach_topic = (
            f"animal_detector/direct_rtsp/teach/v1/answer/{QID}")
        client.on_message(client, None, Msg(teach_topic, b"{}"))
        client.on_message(client, None, Msg(
            f"animal_detector/direct_rtsp/learning/v2/meta/{EVENT}",
            b"{}"))
        self.assertEqual(teach_got, [(teach_topic, b"{}")])
        self.assertEqual(
            v2_got,
            [(f"animal_detector/direct_rtsp/learning/v2/meta/{EVENT}",
              b"{}")])

    def test_raising_teach_handler_does_not_kill_on_message(self):
        pub, client = make_pub()

        def boom(topic, payload):
            raise RuntimeError("handler exploded")

        pub.enable_teach(boom)
        pub.connect()
        client.on_connect(client, None, {}, 0)
        client.on_message(client, None, Msg(
            f"animal_detector/direct_rtsp/teach/v1/answer/{QID}",
            b"{}"))  # must not raise


class TestPublishShapes(unittest.TestCase):
    def setUp(self):
        self.pub, self.client = make_pub()
        self.pub.connect()

    def test_question_and_meta_retained_qos1(self):
        self.pub.publish_teach_question(QID, b"\x00\x01sealed")
        self.pub.publish_teach_meta(QID, {"type": "teach_question"})
        q, m = self.client.published[-2], self.client.published[-1]
        self.assertEqual(q[0], self.pub.teach_v1_question_topic(QID))
        self.assertEqual(q[1], b"\x00\x01sealed")
        self.assertEqual((q[2], q[3]), (1, True))
        self.assertEqual(m[0], self.pub.teach_v1_meta_topic(QID))
        self.assertEqual(json.loads(m[1]), {"type": "teach_question"})
        self.assertEqual((m[2], m[3]), (1, True))

    def test_withdraw_is_zero_byte_retained_on_both_topics(self):
        self.pub.withdraw_teach_question(QID)
        topics = {p[0] for p in self.client.published[-2:]}
        self.assertEqual(
            topics, {self.pub.teach_v1_question_topic(QID),
                     self.pub.teach_v1_meta_topic(QID)})
        for p in self.client.published[-2:]:
            self.assertEqual(p[1], b"")
            self.assertEqual((p[2], p[3]), (1, True))

    def test_queue_retained_ack_not_retained(self):
        self.pub.publish_teach_queue({"type": "teach_queue",
                                      "pushed": 3})
        self.pub.publish_teach_ack(QID, {"status": "filed"})
        q, a = self.client.published[-2], self.client.published[-1]
        self.assertEqual(q[0], self.pub.teach_v1_queue_topic())
        self.assertEqual((q[2], q[3]), (1, True))
        self.assertEqual(a[0], self.pub.teach_v1_ack_topic(QID))
        self.assertEqual(json.loads(a[1]), {"status": "filed"})
        self.assertEqual((a[2], a[3]), (1, False))


class TestTeachOnDemandWiring(unittest.TestCase):
    """Teach on demand (SPEC §14): the request topic joins the
    teach subscription only when a request handler is wired;
    dispatch keeps request/answer traffic separate; the
    request status publishes unretained at QoS 1."""

    @staticmethod
    def _flat(client):
        return [t for batch in client.subscriptions for t, _q in batch]

    def test_request_topic_helpers(self):
        pub, _ = make_pub()
        self.assertEqual(
            pub.teach_v1_request_topic(),
            "animal_detector/direct_rtsp/teach/v1/request/+")
        self.assertEqual(
            pub.teach_v1_request_status_topic("req-1"),
            "animal_detector/direct_rtsp/teach/v1/"
            "request_status/req-1")

    def test_subscribe_includes_request_only_with_handler(self):
        pub, client = make_pub()
        pub.enable_teach(lambda t, p: None,
                         request_handler=lambda t, p: None)
        pub.connect()
        client.on_connect(client, None, {}, 0)
        flat = self._flat(client)
        self.assertIn(pub.teach_v1_request_topic(), flat)
        self.assertIn(pub.teach_v1_answer_topic(), flat)
        bare, client2 = make_pub()
        bare.enable_teach(lambda t, p: None)
        bare.connect()
        client2.on_connect(client2, None, {}, 0)
        flat2 = self._flat(client2)
        self.assertNotIn(bare.teach_v1_request_topic(), flat2)
        self.assertIn(bare.teach_v1_answer_topic(), flat2)

    def test_request_dispatch_is_separate(self):
        pub, client = make_pub()
        seen = {"answer": [], "request": []}
        pub.enable_teach(
            lambda t, p: seen["answer"].append((t, p)),
            request_handler=lambda t, p: seen["request"].append((t, p)))
        pub.connect()
        pub._on_message(client, None, Msg(
            "animal_detector/direct_rtsp/teach/v1/request/req-1",
            b"{}"))
        pub._on_message(client, None, Msg(
            "animal_detector/direct_rtsp/teach/v1/answer/"
            "uncertain_20261027-120000_512345", b"{}"))
        self.assertEqual(len(seen["request"]), 1)
        self.assertEqual(len(seen["answer"]), 1)

    def test_request_status_publish_shape(self):
        pub, client = make_pub()
        pub.connect()
        pub.publish_teach_request_status(
            "req-1", {"request_id": "req-1", "status": "sent",
                      "question_id": "requested_20261027-210500"})
        (call,) = [p for p in client.published
                   if "request_status" in p[0]]
        self.assertEqual(
            call[0],
            "animal_detector/direct_rtsp/teach/v1/"
            "request_status/req-1")
        self.assertEqual((call[2], call[3]), (1, False))
        self.assertEqual(json.loads(call[1])["status"], "sent")


if __name__ == "__main__":
    unittest.main()
