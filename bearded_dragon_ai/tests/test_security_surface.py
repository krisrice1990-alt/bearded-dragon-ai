"""Security surface by code inspection: one read-only panel, nothing controls.

The owner's posture, as amended 2026-10-24: the add-on serves ONE
read-only status page (app/webui.py) through Home Assistant Ingress —
the owner chose a Frigate-style sidebar page with the tradeoff stated.
Everything else stands: no published host ports, no other
listening/server code anywhere in the app, neither the panel module
nor the view-only live-view decoder (app/liveview.py) has a path to
any action (no HA API client, no MQTT publisher, no service calls),
and every Home Assistant service call stays notify-only.
"""
import glob
import os
import sys
import unittest

ADDON = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP = os.path.join(ADDON, "app")
PANEL = os.path.join(APP, "webui.py")
LIVEVIEW = os.path.join(APP, "liveview.py")

FORBIDDEN_PATTERNS = (
    ".bind(",
    ".listen(",
    "socket.socket",
    "socketserver",
    "http.server",
    "HTTPServer",
    "flask",
    "uvicorn",
    "gunicorn",
    "serve_forever",
)

# The panel is handed plain data only, and the live-view decoder
# only decodes frames. If any of these names ever appears in
# webui.py or liveview.py, a view has grown a path to action.
PANEL_FORBIDDEN = (
    "ha_api",
    "mqtt_pub",
    "call_service",
    "HomeAssistantAPI",
    "PresencePublisher",
)


class TestNoListeningSurface(unittest.TestCase):
    def test_server_code_only_in_webui(self):
        self.assertTrue(
            os.path.isfile(PANEL), "the sanctioned panel module is missing")
        checked = 0
        for path in glob.glob(os.path.join(APP, "*.py")):
            if os.path.abspath(path) == os.path.abspath(PANEL):
                continue
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            checked += 1
            for pattern in FORBIDDEN_PATTERNS:
                self.assertNotIn(
                    pattern, src, f"{pattern!r} found in {path}: listening "
                    "surface is forbidden outside app/webui.py"
                )
        self.assertGreater(checked, 0)

    def test_panel_has_no_path_to_actions(self):
        with open(PANEL, encoding="utf-8") as fh:
            src = fh.read()
        for name in PANEL_FORBIDDEN:
            self.assertNotIn(
                name, src, f"{name!r} found in webui.py: the panel must "
                "stay read-only data with no path to any action"
            )

    def test_liveview_has_no_path_to_actions(self):
        self.assertTrue(
            os.path.isfile(LIVEVIEW), "the live-view module is missing")
        with open(LIVEVIEW, encoding="utf-8") as fh:
            src = fh.read()
        for name in PANEL_FORBIDDEN:
            self.assertNotIn(
                name, src, f"{name!r} found in liveview.py: the live "
                "view must stay a view-only frame decoder with no "
                "path to any action"
            )

    def test_manifest_ingress_but_no_ports(self):
        text = open(os.path.join(ADDON, "config.yaml"), encoding="utf-8").read()
        self.assertNotIn("ports:", text)
        self.assertIn("ingress: true", text)
        self.assertIn("ingress_port: 8099", text)

    def test_service_calls_notify_only(self):
        sys.path.insert(0, APP)
        import ha_api

        self.assertEqual(ha_api.ALLOWED_SERVICE_DOMAINS, ("notify",))
        api = ha_api.HomeAssistantAPI(token="x")
        with self.assertRaises(ha_api.ForbiddenServiceCall):
            api.call_service("light", "turn_on")
        with self.assertRaises(ha_api.ForbiddenServiceCall):
            api.call_service("switch", "turn_off")


if __name__ == "__main__":
    unittest.main()
