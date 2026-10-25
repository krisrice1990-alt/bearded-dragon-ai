"""Camera auto-detect: config forms, the resolver, and the states filter.

Behaviour under test (app/camera_resolve.py, v1.12.0):
- three source modes: direct_rtsp (default), home_assistant_camera
  (one exact entity id), home_assistant_auto (auto-detect is its
  own mode — an explicit opt-in, full-review finding #3, not a
  blank entity field and not a magic word in camera mode);
- camera_entity blank -> NO camera configured (detection waits);
- "auto" as the entity only auto-detects in auto mode; in
  home_assistant_camera mode it is rejected, and an exact entity
  in auto mode is rejected (pick the mode that matches);
- auto with one camera in Home Assistant -> watch it;
- auto with several -> CameraChoiceRequired (the panel shows
  the candidates and the owner picks one — NEVER the first
  sorted id, silently);
- auto with none -> stop with a clear message (never invent
  a camera);
- an explicit entity id always wins and triggers no lookup.
"""
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from camera_resolve import (  # noqa: E402
    CameraChoiceRequired,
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
    def test_missing_option_means_no_camera(self):
        # v1.12.0: a missing/blank entity is "no camera
        # configured", never an auto-detect.
        cfg = load_with({})
        self.assertEqual(cfg["camera_entity"], "")
        self.assertFalse(cfg["camera_auto"])

    def test_blank_means_no_camera(self):
        cfg = load_with({"camera_entity": ""})
        self.assertFalse(cfg["camera_auto"])

    def test_auto_mode_means_auto(self):
        # v1.12.0 (review's source table): auto-detect is its
        # own mode. The word "auto" as the entity is only
        # meaningful in that mode.
        cfg = load_with({"source_mode": "home_assistant_auto"})
        self.assertTrue(cfg["camera_auto"])
        for value in ("auto", "Auto", " AUTO "):
            cfg = load_with({"source_mode": "home_assistant_auto",
                             "camera_entity": value})
            self.assertTrue(cfg["camera_auto"], value)
            self.assertEqual(cfg["camera_entity"], "auto")

    def test_auto_word_in_camera_mode_rejected(self):
        # "auto" in home_assistant_camera mode is a
        # contradiction — that mode watches one exact camera.
        with self.assertRaises(ConfigError):
            load_with({"source_mode": "home_assistant_camera",
                       "camera_entity": "auto"})

    def test_entity_in_auto_mode_rejected(self):
        # An exact entity in auto mode is a contradiction —
        # switch to home_assistant_camera to watch it.
        with self.assertRaises(ConfigError):
            load_with({"source_mode": "home_assistant_auto",
                       "camera_entity": "camera.terrarium"})

    def test_explicit_entity_kept(self):
        cfg = load_with({"camera_entity": "camera.terrarium"})
        self.assertFalse(cfg["camera_auto"])
        self.assertEqual(cfg["camera_entity"], "camera.terrarium")

    def test_non_camera_entity_rejected(self):
        with self.assertRaises(ConfigError):
            load_with({"camera_entity": "light.kitchen"})

    def test_is_auto_camera(self):
        # Only the literal word "auto" (case/space-insensitive)
        # opts in. Blank and None are "no camera configured".
        for value in ("auto", " AUTO "):
            self.assertTrue(is_auto_camera(value), repr(value))
        for value in ("", None):
            self.assertFalse(is_auto_camera(value), repr(value))
        self.assertFalse(is_auto_camera("camera.terrarium"))


class TestResolver(unittest.TestCase):
    def test_explicit_wins_without_lookup(self):
        ha = FakeHA(error=CameraError("must not be called"))
        result = resolve_camera_entity(
            {"camera_entity": "camera.porch"}, ha)
        self.assertEqual(result, "camera.porch")
        self.assertEqual(ha.calls, 0)

    def test_explicit_wins_in_camera_mode(self):
        ha = FakeHA(error=CameraError("must not be called"))
        result = resolve_camera_entity(
            {"source_mode": "home_assistant_camera",
             "camera_entity": "camera.porch"}, ha)
        self.assertEqual(result, "camera.porch")
        self.assertEqual(ha.calls, 0)

    def test_rtsp_mode_never_resolves(self):
        ha = FakeHA(cameras=["camera.terrarium"])
        with self.assertRaises(CameraResolveError):
            resolve_camera_entity(
                {"source_mode": "direct_rtsp",
                 "camera_entity": "camera.terrarium"}, ha)
        self.assertEqual(ha.calls, 0)

    def test_auto_word_in_camera_mode_refused(self):
        ha = FakeHA(cameras=["camera.terrarium"])
        with self.assertRaises(CameraResolveError):
            resolve_camera_entity(
                {"source_mode": "home_assistant_camera",
                 "camera_entity": "auto"}, ha)
        self.assertEqual(ha.calls, 0)

    def test_single_camera(self):
        ha = FakeHA(cameras=["camera.terrarium"])
        result = resolve_camera_entity(
            {"source_mode": "home_assistant_auto"}, ha)
        self.assertEqual(result, "camera.terrarium")
        self.assertEqual(ha.calls, 1)

    def test_several_cameras_raise_choice_required(self):
        # v1.12.0: several cameras are never silently resolved
        # to the first sorted id — the caller must ask the
        # owner to pick one (CameraChoiceRequired carries the
        # sorted candidates).
        ha = FakeHA(cameras=["camera.attic", "camera.barn"])
        with self.assertRaises(CameraChoiceRequired) as ctx:
            resolve_camera_entity({"source_mode": "home_assistant_auto",
                                 "camera_entity": "auto"}, ha)
        self.assertEqual(ctx.exception.cameras,
                         ["camera.attic", "camera.barn"])
        self.assertIsInstance(ctx.exception, CameraResolveError)

    def test_no_cameras_stops_with_message(self):
        ha = FakeHA(cameras=[])
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"source_mode": "home_assistant_auto",
                                 "camera_entity": "auto"}, ha)
        self.assertIn("no camera found", str(ctx.exception).lower())

    def test_lookup_failure_stops_with_message(self):
        ha = FakeHA(error=CameraError("connection refused"))
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"source_mode": "home_assistant_auto",
                                 "camera_entity": "auto"}, ha)
        self.assertIn("could not ask home assistant",
                      str(ctx.exception).lower())

    def test_blank_refuses_without_lookup(self):
        # v1.12.0: blank is "no camera configured" — the
        # resolver refuses without asking Home Assistant.
        ha = FakeHA(cameras=["camera.terrarium"])
        with self.assertRaises(CameraResolveError) as ctx:
            resolve_camera_entity({"camera_entity": ""}, ha)
        self.assertIn("no camera", str(ctx.exception).lower())
        self.assertEqual(ha.calls, 0)


class TestListCameraEntities(unittest.TestCase):
    def make_api(self, status, response_payload):
        api = HomeAssistantAPI(token="<redacted>")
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


class TestHaChainRestored(unittest.TestCase):
    """fetch_snapshot + open_camera_stream are BACK (v1.12.0).

    They were removed in v1.11.0 (RTSP-only) and restored for
    Home Assistant camera mode only: the methods exist on the
    client, but the Worker calls them only when source_mode
    is home_assistant_camera — never in RTSP mode, and never
    as a fallback between sources.
    """

    def test_fetch_snapshot_method_exists(self):
        self.assertTrue(hasattr(HomeAssistantAPI, "fetch_snapshot"))

    def test_open_camera_stream_method_exists(self):
        self.assertTrue(hasattr(HomeAssistantAPI, "open_camera_stream"))


if __name__ == "__main__":
    unittest.main()
