"""Panel pairing (v1.12.59, Dragon Learning contract v2).

The Settings "Connect Dragon Learner" group's content is
rendered server-side from an injected pairing provider (main.py
builds the payload from the REAL runtime broker settings; the
panel's own settings copy has the broker password masked).

Pinned here:
- no broker -> the section shows the provider's plain reason
  and NO payload, link or QR anywhere;
- with a payload -> the Connect button carries the deep link
  (base64url payload, phone-parseable), the QR image is served
  from the token-gated GET /pairing/qr, and a copy-link fallback
  and Reset pairing form are present;
- the payload NEVER appears in /api/status or in the
  diagnostics bundle, and the bundle's scrub list covers the
  pairing secret and the broker password it carries;
- POST /pairing/rotate is 403 without the form token, and after
  a rotate the old pairing secret is rejected by the lesson
  handler while the new one is accepted;
- main.py's payload builder + pairing-file path.
"""
import base64
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import main as worker_main  # noqa: E402
import phone_lessons  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

PT_OLD = "pairing-secret-old-" + "ab" * 16
PT_NEW = "pairing-secret-new-" + "cd" * 16
PW = "broker-password-value"
NO_BROKER_REASON = ("No MQTT broker is set up — the detector "
                    "needs one before a phone can connect.")
EVENT = "12345678-1234-1234-1234-1234567890ab"


def make_payload(current):
    return {
        "v": 2,
        "kind": "dragon_learning_pairing",
        "ha_label": "Home Assistant · Bearded Dragon Detector",
        "mqtt": {"host": "192.0.2.10", "port": 1883, "tls": False,
                 "username": "addons", "password": PW},
        "node": "direct_rtsp",
        "pairing_token": current["value"],
        "pet_name": "",
    }


class PairingCase(unittest.TestCase):
    broker_ok = True

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.current = {"value": PT_OLD}
        self.broker_ok = True

        def provider():
            if not self.broker_ok:
                return None, NO_BROKER_REASON
            return make_payload(self.current), None

        def rotator():
            self.current["value"] = PT_NEW
            return self.current["value"]

        self.state = PanelState(
            "camera.example", "model", self.snaps, self.uncertain,
            pairing_provider=provider,
            pairing_rotator=rotator,
            phone_lesson_stats=lambda: {"filed_count": 2,
                                        "last_filed_at": None})
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read(), resp.headers
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read(), exc.headers

    def post_rotate(self, form_fields):
        data = urllib.parse.urlencode(form_fields).encode()
        return self.fetch("/pairing/rotate", method="POST", data=data)


class TestNoBroker(PairingCase):
    def test_section_shows_plain_reason_and_no_payload(self):
        self.broker_ok = False
        code, body, _headers = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertIn(NO_BROKER_REASON.encode(), body)
        self.assertNotIn(b"dragonlearning://", body)
        self.assertNotIn(b"pairing/qr", body)
        self.assertNotIn(PT_OLD.encode(), body)
        self.assertNotIn(PW.encode(), body)

    def test_section_html_directly(self):
        self.broker_ok = False
        html = self.state.pairing_section_html()
        self.assertIn(NO_BROKER_REASON, html)
        self.assertNotIn("dragonlearning://", html)

    def test_group_listed_even_without_broker(self):
        self.broker_ok = False
        _code, body, _headers = self.fetch("/")
        self.assertIn(
            b'{title: "Connect Dragon Learner", keys: []}', body)
        self.assertIn(NO_BROKER_REASON.encode(), body)

    def test_qr_route_404_without_payload(self):
        self.broker_ok = False
        code, _body, _h = self.fetch(
            "/pairing/qr?token=" + self.state.form_token)
        self.assertEqual(code, 404)


class TestWithPayload(PairingCase):
    def test_page_carries_button_qr_and_copy_fallback(self):
        code, body, _headers = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertIn(b"Connect the Dragon Learner app", body)
        self.assertIn(b"dragonlearning://pair?d=", body)
        self.assertIn(b"pairing/qr?token=", body)
        self.assertIn(b"Copy pairing link", body)
        self.assertIn(b"Reset pairing", body)

    def test_pairing_lives_in_settings_group_not_teach(self):
        # Placement (owner's ruling): pairing is a group
        # inside Settings — a SETTINGS_GROUPS entry with no
        # setting keys — not a Teach-tab section. The
        # server-rendered content waits in its hidden source
        # div for the pairing script to move it into the
        # group's slot inside the settings form.
        _code, body, _headers = self.fetch("/")
        self.assertIn(
            b'{title: "Connect Dragon Learner", keys: []}', body)
        self.assertLess(body.index(b'id="dl-pairing-source"'),
                        body.index(b'id="sec-pairing"'))
        teach = body[body.index(b'id="tab-teach"'):
                     body.index(b'id="tab-zones"')]
        self.assertNotIn(b"sec-pairing", teach)
        self.assertNotIn(b"pairinglink", teach)
        # Scoped-form discipline: the pairing content carries
        # no form and no named controls, so sitting inside
        # the settings form it can never leak pairing state
        # into a settings save (and it carries no settings
        # fields for a pairing action to clobber either).
        start = body.index(b'id="sec-pairing"')
        section = body[start:body.index(b"</section>", start)]
        self.assertNotIn(b"<form", section)
        self.assertNotIn(b" name=", section)
        self.assertIn(b"Phone lessons filed so far: 2.", body)
        self.assertNotIn(b"__PAIRING_SECTION__", body)

    def test_deep_link_decodes_to_the_payload(self):
        link = self.state.pairing_link()
        self.assertTrue(link.startswith("dragonlearning://pair?d="))
        body = link.split("?d=", 1)[1]
        decoded = json.loads(base64.urlsafe_b64decode(
            body + "=" * (-len(body) % 4)))
        self.assertEqual(decoded, make_payload(self.current))

    def test_payload_absent_from_status(self):
        code, body, _headers = self.fetch("/api/status")
        self.assertEqual(code, 200)
        self.assertNotIn(PT_OLD.encode(), body)
        self.assertNotIn(PW.encode(), body)
        self.assertNotIn(b"dragonlearning", body)

    def test_payload_absent_from_diagnostics_bundle_and_scrubbed(self):
        # Even if a report section somehow quoted the secrets,
        # the bundle's final scrub pass must remove them.
        self.state.learning_report = lambda: (
            "leak " + PT_OLD + " and " + PW + "\n")
        text, _meta = self.state.diagnostics_bundle()
        self.assertNotIn(PT_OLD, text)
        self.assertNotIn(PW, text)
        self.assertNotIn("dragonlearning://", text)
        self.assertEqual(
            set(self.state._pairing_secret_values()), {PT_OLD, PW})

    def test_qr_route_requires_the_form_token(self):
        code, _b, _h = self.fetch("/pairing/qr")
        self.assertEqual(code, 403)
        code, _b, _h = self.fetch("/pairing/qr?token=wrong")
        self.assertEqual(code, 403)

    def test_qr_route_serves_an_svg(self):
        code, body, headers = self.fetch(
            "/pairing/qr?token=" + self.state.form_token)
        self.assertEqual(code, 200)
        self.assertEqual(headers.get_content_type(), "image/svg+xml")
        self.assertTrue(body.startswith(b"<svg"))
        self.assertIn(b"</svg>", body)


class TestRotate(PairingCase):
    def test_rotate_is_403_without_the_form_token(self):
        # A form with no token field, and one with a wrong token:
        # both refused by _token_ok, neither rotates anything.
        # (A literally empty body is refused even earlier, with
        # the shared _read_form 400 every panel POST gives.)
        code, body, _h = self.post_rotate({"unrelated": "1"})
        self.assertEqual(code, 403)
        self.assertEqual(self.current["value"], PT_OLD)
        code, body, _h = self.post_rotate({"token": "wrong"})
        self.assertEqual(code, 403)
        self.assertEqual(self.current["value"], PT_OLD)
        code, body, _h = self.post_rotate({})
        self.assertEqual(code, 400)
        self.assertEqual(self.current["value"], PT_OLD)

    def test_rotate_with_token_and_old_secret_rejected_after(self):
        code, body, _h = self.post_rotate(
            {"token": self.state.form_token})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(self.current["value"], PT_NEW)

        # The lesson handler reads the secret live through its
        # provider: the old secret now fails, the new one passes.
        root = os.path.join(self._tmp.name, "feedback")
        handler = phone_lessons.PhoneLessonHandler(
            root, lambda: self.current["value"])
        acks = []

        def ack(event_id, payload):
            acks.append(payload)

        def test_meta(secret):
            meta = {
                "event_id": "test-" + EVENT,
                "type": "phone_lesson",
                "version": 2,
                "pairing_token": secret,
                "captured_at": "2026-10-27T03:00:00Z",
                "box": None,
                "camera_id": "phone_camera",
                "source": "out_of_cage",
                "test": True,
            }
            return json.dumps(meta).encode()

        topic = ("animal_detector/direct_rtsp/learning/v2/meta/test-"
                 + EVENT)
        handler.handle(topic, test_meta(PT_OLD), ack)
        self.assertEqual(acks[-1]["status"], "error")
        self.assertTrue(acks[-1]["reason"].startswith("pairing"))
        handler.handle(topic, test_meta(PT_NEW), ack)
        self.assertEqual(acks[-1]["test"], "ok")
        self.assertFalse(acks[-1]["filed"])
        self.assertFalse(os.path.exists(root))

    def test_rotate_unavailable_without_rotator(self):
        plain = PanelState("camera.example", "model",
                           self.snaps, self.uncertain)
        ok, _message = plain.rotate_pairing()
        self.assertFalse(ok)


class TestMainPayloadBuilder(unittest.TestCase):
    def test_payload_from_config_options(self):
        config = {
            "mqtt_host": "192.0.2.10",
            "mqtt_port": 1883,
            "mqtt_username": "addons",
            "mqtt_password": PW,
            "pet_name": "",
        }
        payload, reason = worker_main.build_pairing_payload(
            config, None, "direct_rtsp", PT_OLD)
        self.assertIsNone(reason)
        self.assertEqual(payload["v"], 2)
        self.assertEqual(payload["kind"], "dragon_learning_pairing")
        self.assertEqual(payload["node"], "direct_rtsp")
        self.assertEqual(payload["pairing_token"], PT_OLD)
        self.assertEqual(payload["mqtt"]["host"], "192.0.2.10")
        self.assertEqual(payload["mqtt"]["port"], 1883)
        self.assertFalse(payload["mqtt"]["tls"])
        self.assertEqual(payload["mqtt"]["password"], PW)

    def test_no_broker_gives_plain_reason(self):
        payload, reason = worker_main.build_pairing_payload(
            {}, None, "direct_rtsp", PT_OLD)
        self.assertIsNone(payload)
        self.assertTrue(reason.startswith("No MQTT broker is set up"))

    def test_pairing_file_path_beside_feedback(self):
        path = worker_main.pairing_file_path(
            {"feedback_root": "/share/animal_detector/feedback"})
        self.assertEqual(path, "/share/animal_detector/pairing.json")


if __name__ == "__main__":
    unittest.main()
