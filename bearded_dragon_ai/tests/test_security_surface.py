"""Security surface by code inspection: one panel, nothing controls.

The owner's posture, as amended 2026-10-24 (twice): the add-on
serves ONE status page (app/webui.py) through Home Assistant
Ingress — the owner chose a Frigate-style sidebar page with the
tradeoff stated. First amendment (v1.5.0): the page itself exists.
Second amendment (v1.5.2, the owner's explicit choice): the page
is no longer read-only — it may edit THIS APP'S OWN SETTINGS, and
that is the only write it accepts: POST /settings carrying the
page's per-boot form token, validated server-side, written by
app/selfconfig.py through the Supervisor API for the add-on's own
options only, followed by a restart of this add-on only.

Everything else stands: no published host ports, no other
listening/server code anywhere in the app, neither the panel module
nor the view-only live-view decoder (app/liveview.py) holds a path
to any action of its own (no HA API client, no MQTT publisher, no
service calls), every Home Assistant service call stays
notify-only, detection-only toward the home is untouched, and NO
code anywhere calls a Supervisor update endpoint — an add-on
cannot update itself, so the panel only links to the app's page
in Home Assistant.
"""
import glob
import os
import sys
import unittest

ADDON = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP = os.path.join(ADDON, "app")
PANEL = os.path.join(APP, "webui.py")
LIVEVIEW = os.path.join(APP, "liveview.py")
SELFCONFIG = os.path.join(APP, "selfconfig.py")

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
                name, src, f"{name!r} found in webui.py: the panel holds "
                "no API client or publisher of its own — its one write "
                "goes through the caller's save callback (selfconfig)"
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


class TestPanelWriteSurface(unittest.TestCase):
    """The amended owner rule (v1.5.2): exactly one panel write."""

    def setUp(self):
        with open(PANEL, encoding="utf-8") as fh:
            self.panel_src = fh.read()

    def test_only_post_target_is_settings(self):
        src = self.panel_src
        self.assertIn('== "/settings"', src)  # the single POST route
        self.assertIn("do_PUT = _reject", src)
        self.assertIn("do_DELETE = _reject", src)

    def test_settings_post_is_token_guarded(self):
        src = self.panel_src
        self.assertIn("form_token", src)
        self.assertIn("compare_digest", src)  # constant-time check
        self.assertIn("403", src)

    def test_selfconfig_scope_is_own_options_restart_info(self):
        self.assertTrue(
            os.path.isfile(SELFCONFIG), "the settings writer is missing")
        with open(SELFCONFIG, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("/addons/self/options", src)
        self.assertIn("/addons/self/restart", src)
        self.assertIn("/addons/self/info", src)
        # Nothing beyond this add-on: no core API URL, no service
        # call, no other add-on's slug in a path. (Quote-prefixed:
        # the module's own docstring prose may NAME what it avoids;
        # what is forbidden is using it.)
        self.assertNotIn('"/core', src)
        self.assertNotIn("call_service(", src)
        self.assertNotIn("/addons/", src.replace("/addons/self/", ""))

    def test_no_self_update_endpoint_anywhere(self):
        # An add-on cannot update itself; the panel links out only.
        # Guard the whole app tree against anyone "fixing" that.
        for path in glob.glob(os.path.join(APP, "*.py")):
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            for pattern in ("self/update", '"/update', "'/update"):
                self.assertNotIn(
                    pattern, src, f"{pattern!r} found in {path}: no code "
                    "may call a Supervisor update endpoint"
                )


if __name__ == "__main__":
    unittest.main()
