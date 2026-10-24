"""Security surface by code inspection: nothing listens, nothing controls.

the owner's principle: no door to knock on. These tests scan the add-on source
for any listening-socket / server pattern, check the Supervisor manifest
declares no ports and no Ingress, and pin the notify-only service guard.
"""
import glob
import os
import sys
import unittest

ADDON = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP = os.path.join(ADDON, "app")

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


class TestNoListeningSurface(unittest.TestCase):
    def test_no_server_code_in_app(self):
        checked = 0
        for path in glob.glob(os.path.join(APP, "*.py")):
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            checked += 1
            for pattern in FORBIDDEN_PATTERNS:
                self.assertNotIn(
                    pattern, src, f"{pattern!r} found in {path}: listening "
                    "surface is forbidden in this add-on"
                )
        self.assertGreater(checked, 0)

    def test_manifest_declares_no_ports_no_ingress(self):
        text = open(os.path.join(ADDON, "config.yaml"), encoding="utf-8").read()
        self.assertNotIn("ports:", text)
        self.assertNotIn("ingress", text)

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
