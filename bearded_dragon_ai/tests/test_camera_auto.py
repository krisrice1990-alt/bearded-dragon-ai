"""Camera auto-detect: config forms, the resolver, and the states filter.

Behaviour under test (app/camera_resolve.py):
- camera_entity blank or "auto" -> auto-detect at startup;
- one camera in Home Assistant -> watch it;
- several -> watch the first in sorted order;
- none -> stop with a clear message (never invent a camera);
- an explicit entity id always wins and triggers no lookup.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from camera_resolve import (  # noqa: E402
    CameraResolveError,
    is_auto_camera,
    resolve_camera_entity,
)
from config import ConfigError, load_config  # noqa: E402
from ha_api import CameraError, CameraUnavailable, HomeAssistantAPI  # noqa: E402


def load_with(options):
    with tempfile.NamedTemporaryFile(
        "w", suffix=".json", delete=False
    ) as fh:
        json.dump(options, fh)
        path = fh.name
    try:
        return load_config(path)
    finally:
        os.unlink(path)


class FakeHA:
    def __init__(self, cameras=None, error=None):
        self.cameras = cameras or []
        self.error = error
        self.calls = 0

    def list_camera_entities(self):
        self.calls += 1
        if self.error is not None:
            raise self.error
        return list(self.cameras)


class TestConfigForms(unittest.TestCase):
    def test_missing_option_means_auto(self):
        cfg = load_with({})
        self.assertEqual(cfg["camera_entity"], "")
        self.assertTrue(cfg["camera_auto"])

    def test_blank_means_auto(self):
        cfg = load_with({"camera_entity": ""})
        self.assertTrue(cfg["camera_auto"])

    def test_auto_word_means_auto(self):
        for value in ("auto", "Auto", " AUTO "):
            cfg = load_with({"camera_entity": value})
            self.assertTrue(cfg["camera_auto"], value)
            self.assertEqual(cfg["camera_entity"], "")

    def test_explicit_entity_kept(self):
        cfg = load_with({"camera_entity": "camera.terrarium"})
        self.assertFalse(cfg["camera_auto"])
        self.assertEqual(cfg["camera_entity"], "camera.terrarium")

    def test_non_camera_entity_rejected(self):
        with self.assertRaises(ConfigError):
            load_with({"camera_entity": "light.kitchen"})

    def test_is_auto_camera(self):
        for value in ("", "auto", " AUTO ", None):
            self.assertTrue(is_auto_camera(value), repr(value))
        self.assertFalse(is_auto_camera("camera.terrarium"))


class TestResolver(unittest.TestCase):
    def test_explicit_wins_without_lookup(self):
        ha = FakeHA(error=CameraError("must not be called"))
        result = resolve_camera_entity(
            {"camera_entity": "camera.porch"}, ha)
        self.assertEqual(result, "camera.porch")
        self.assertEqual(ha.calls, 0)

    def test_single_camera(self):
        ha = FakeHA(cameras=["camera.terrarium"])
        result = resolve_camera_entity({"camera_entity": ""}, ha)
        self.assertEqual(result, "camera.terrarium")
        self.assertEqual(ha.calls, 1)

    def test_several_cameras_sorted_first(self):
        ha = FakeHA(cameras=["camera.attic", "camera.barn"])
        result = resolve_camera_entity({"camera_entity": "auto"}, ha)
        self.assertEqual(result, "camera.attic")

    def test_no_cameras_stops_with_message(self):
        ha = FakeHA(cameras=[])
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"camera_entity": ""}, ha)
        self.assertIn("no camera found", str(ctx.exception).lower())

    def test_lookup_failure_stops_with_message(self):
        ha = FakeHA(error=CameraError("connection refused"))
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"camera_entity": ""}, ha)
        self.assertIn("could not ask home assistant",
                      str(ctx.exception).lower())


class TestListCameraEntities(unittest.TestCase):
    def make_api(self, status, response_payload):
        api = HomeAssistantAPI(token="test-token")
        seen = {}

        def fake_request(method, path, payload=None):
            seen["method"] = method
            seen["path"] = path
            if isinstance(response_payload, bytes):
                body = response_payload
            elif response_payload is not None:
                body = json.dumps(response_payload).encode("utf-8")
            else:
                body = b""
            return status, body

        api._request = fake_request
        return api, seen

    def test_filters_sorts_and_dedupes(self):
        states = [
            {"entity_id": "camera.barn"},
            {"entity_id": "sensor.temperature"},
            {"entity_id": "camera.attic"},
            {"entity_id": "camera.barn"},
            {"entity_id": "light.kitchen"},
            {"state": "on"},
            "not-a-dict",
        ]
        api, seen = self.make_api(200, states)
        self.assertEqual(
            api.list_camera_entities(), ["camera.attic", "camera.barn"])
        self.assertEqual(seen["method"], "GET")
        self.assertEqual(seen["path"], "/core/api/states")

    def test_http_error_raises(self):
        api, _seen = self.make_api(500, None)
        with self.assertRaises(CameraError):
            api.list_camera_entities()

    def test_non_list_payload_raises(self):
        api, _seen = self.make_api(200, {"unexpected": True})
        with self.assertRaises(CameraError):
            api.list_camera_entities()


class TestFetchSnapshotRetry(unittest.TestCase):
    """fetch_snapshot retries once on a 5xx (v1.9.3).

    Home Assistant's camera proxy fails flakily — the owner's
    camera recovered on its own twice in one evening — so one
    retry after a short pause turns a flaky cycle into a good
    frame instead of a counted failure. A 404 stays immediate:
    a missing entity does not appear in two seconds.
    """
    JPEG = b"\xff\xd8" + b"x" * 200

    def make_api(self, script):
        api = HomeAssistantAPI(token="<redacted>")
        calls = []

        def fake_request(method, path, payload=None):
            calls.append(path)
            return script.pop(0)

        api._request = fake_request
        return api, calls

    def test_retries_once_on_500_then_succeeds(self):
        api, calls = self.make_api([(500, b""), (200, self.JPEG)])
        sleeps = []
        out = api.fetch_snapshot(
            "camera.terrarium", _sleep=sleeps.append)
        self.assertEqual(out, self.JPEG)
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [2.0])

    def test_gives_up_after_retry(self):
        api, calls = self.make_api([(500, b""), (500, b"")])
        sleeps = []
        with self.assertRaises(CameraError):
            api.fetch_snapshot(
                "camera.terrarium", _sleep=sleeps.append)
        self.assertEqual(len(calls), 2)
        self.assertEqual(sleeps, [2.0])

    def test_no_retry_on_404(self):
        api, calls = self.make_api([(404, b"")])
        sleeps = []
        with self.assertRaises(CameraUnavailable):
            api.fetch_snapshot(
                "camera.terrarium", _sleep=sleeps.append)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_no_retry_or_sleep_on_success(self):
        api, calls = self.make_api([(200, self.JPEG)])
        sleeps = []
        out = api.fetch_snapshot(
            "camera.terrarium", _sleep=sleeps.append)
        self.assertEqual(out, self.JPEG)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])


if __name__ == "__main__":
    unittest.main()
