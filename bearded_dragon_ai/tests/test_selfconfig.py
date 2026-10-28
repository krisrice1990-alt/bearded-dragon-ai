"""Panel settings writer + update checker (app/selfconfig.py).

Everything runs on a fake Supervisor transport — no network. The
pins: a save writes the COMPLETE option set (current values merged
with the form's), blank password fields keep the current secret,
validation runs before anything is written, the restart is
DEFERRED (v1.5.5: the save returns before the restart fires, so
the panel's response reaches the browser first; a refusal at
fire time is logged honestly), no option VALUE ever reaches the
log, and the update checker only reports a banner when the
Supervisor's own info plainly shows a newer version (an add-on
cannot update itself; the panel only links).
"""
import json
import os
import re
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from config import DEFAULTS, LOG_LEVELS  # noqa: E402
from selfconfig import (  # noqa: E402
    OPTION_KINDS, RESTART_DELAY_SECONDS, SelfConfigWriter,
    UpdateChecker, merge_options, settings_fields, version_newer)

ADDON = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

CURRENT = dict(DEFAULTS)
CURRENT.update({
    "camera_entity": "camera.terrarium",
    "mqtt_password": "old-secret",
    "live_stream_url": "rtsp://user:oldpass@192.0.2.10/stream",
    "scan_interval": 10,
})

NEW_RTSP = "rtsp://user:newpass@192.0.2.11/stream"


class FakeTransport:
    """Records calls; answers per-path from a status map."""

    def __init__(self, statuses=None, info_body=b"{}", raises=()):
        self.calls = []
        self.statuses = statuses or {}
        self.info_body = info_body
        self.raises = set(raises)

    def __call__(self, method, path, payload):
        self.calls.append((method, path, payload))
        if path in self.raises:
            raise OSError("connection refused")
        if path.endswith("/info"):
            return self.statuses.get(path, 200), self.info_body
        return self.statuses.get(path, 200), b"{}"

    def paths(self):
        return [path for _m, path, _p in self.calls]


class TestMergeOptions(unittest.TestCase):
    def test_blank_passwords_keep_current(self):
        merged = merge_options(
            CURRENT, {"mqtt_password": "", "live_stream_url": ""})
        self.assertEqual(merged["mqtt_password"], "old-secret")
        self.assertEqual(
            merged["live_stream_url"],
            "rtsp://user:oldpass@192.0.2.10/stream")

    def test_new_password_replaces(self):
        merged = merge_options(CURRENT, {"live_stream_url": NEW_RTSP})
        self.assertEqual(merged["live_stream_url"], NEW_RTSP)

    def test_unknown_keys_dropped_and_set_is_complete(self):
        merged = merge_options(
            CURRENT, {"evil_key": 1, "camera_auto": False,
                      "scan_interval": 30})
        self.assertNotIn("evil_key", merged)
        self.assertNotIn("camera_auto", merged)
        self.assertEqual(set(merged), set(OPTION_KINDS))
        self.assertEqual(merged["scan_interval"], 30)
        self.assertEqual(merged["camera_entity"], "camera.terrarium")


class CaptureScheduler:
    """Fake restart scheduler: records (delay, fn); fire() runs."""

    def __init__(self):
        self.jobs = []

    def __call__(self, delay, fn):
        self.jobs.append((delay, fn))

    def fire(self):
        jobs, self.jobs = self.jobs, []
        for _delay, fn in jobs:
            fn()


class TestWriterSave(unittest.TestCase):
    def make_writer(self, transport):
        self.scheduler = CaptureScheduler()
        return SelfConfigWriter(
            CURRENT, transport=transport,
            restart_scheduler=self.scheduler)

    def test_save_writes_full_set_and_schedules_restart(self):
        transport = FakeTransport()
        ok, message = self.make_writer(transport).save(
            {"scan_interval": 30})
        self.assertTrue(ok)
        self.assertIn("restarting", message)
        # The write happened; the restart did NOT — it is only
        # scheduled (v1.5.5 deferred restart).
        self.assertEqual(transport.paths(), ["/addons/self/options"])
        method, _path, payload = transport.calls[0]
        self.assertEqual(method, "POST")
        options = payload["options"]
        self.assertEqual(set(options), set(OPTION_KINDS))
        self.assertEqual(options["scan_interval"], 30)
        self.assertEqual(options["mqtt_password"], "old-secret")
        # Firing the scheduled job performs the restart call.
        self.scheduler.fire()
        self.assertEqual(
            transport.paths(),
            ["/addons/self/options", "/addons/self/restart"])
        self.assertEqual(transport.calls[1][0], "POST")

    def test_restart_deferred_with_the_configured_delay(self):
        # The whole point of the hotfix: save() RETURNS before
        # the restart callback fires, so the panel's 200 response
        # reaches the browser before the app goes down.
        transport = FakeTransport()
        writer = self.make_writer(transport)
        ok, _message = writer.save({"scan_interval": 30})
        self.assertTrue(ok)
        self.assertEqual(len(self.scheduler.jobs), 1)
        delay, _fn = self.scheduler.jobs[0]
        self.assertEqual(delay, RESTART_DELAY_SECONDS)
        self.assertNotIn("/addons/self/restart", transport.paths())

    def test_validation_error_writes_nothing(self):
        transport = FakeTransport()
        ok, message = self.make_writer(transport).save(
            {"basking_zone": [0.9, 0.9, 0.1, 0.1]})  # x2 < x1
        self.assertFalse(ok)
        self.assertIn("not saved", message.lower())
        self.assertEqual(transport.calls, [])

    def test_options_refused_no_restart(self):
        transport = FakeTransport(statuses={"/addons/self/options": 500})
        ok, message = self.make_writer(transport).save({"scan_interval": 5})
        self.assertFalse(ok)
        self.assertIn("500", message)
        self.assertEqual(transport.paths(), ["/addons/self/options"])

    def test_options_unreachable(self):
        transport = FakeTransport(raises={"/addons/self/options"})
        ok, _message = self.make_writer(transport).save({"scan_interval": 5})
        self.assertFalse(ok)

    def test_restart_refused_at_fire_time_is_logged(self):
        # Deferred (v1.5.5): the save already returned success
        # before the restart fires, so a refusal can only be an
        # honest log line — the call itself still happened.
        transport = FakeTransport(statuses={"/addons/self/restart": 500})
        ok, message = self.make_writer(transport).save({"scan_interval": 5})
        self.assertTrue(ok)
        self.assertIn("restarting", message)
        with self.assertLogs("animal_detector.selfconfig",
                             level="ERROR") as cm:
            self.scheduler.fire()
        self.assertEqual(
            transport.paths(),
            ["/addons/self/options", "/addons/self/restart"])
        self.assertTrue(any("refused" in line for line in cm.output))

    def test_restart_exception_at_fire_time_is_logged_not_raised(self):
        transport = FakeTransport(raises={"/addons/self/restart"})
        ok, _message = self.make_writer(transport).save({"scan_interval": 5})
        self.assertTrue(ok)
        with self.assertLogs("animal_detector.selfconfig",
                             level="ERROR") as cm:
            self.scheduler.fire()  # must not raise
        self.assertTrue(any("failed" in line for line in cm.output))

    def test_unschedulable_restart_reports_restart_by_hand(self):
        def broken_scheduler(delay, fn):
            raise RuntimeError("no timers today")

        transport = FakeTransport()
        writer = SelfConfigWriter(
            CURRENT, transport=transport,
            restart_scheduler=broken_scheduler)
        ok, message = writer.save({"scan_interval": 5})
        self.assertTrue(ok)
        self.assertEqual(message, "Saved — restart the app to apply.")
        self.assertEqual(transport.paths(), ["/addons/self/options"])

    def test_values_never_logged(self):
        transport = FakeTransport()
        writer = self.make_writer(transport)
        with self.assertLogs("animal_detector.selfconfig",
                             level="INFO") as cm:
            ok, _ = writer.save(
                {"live_stream_url": NEW_RTSP, "scan_interval": 45})
        self.assertTrue(ok)
        joined = "\n".join(cm.output)
        self.assertIn("scan_interval", joined)  # changed KEYS are fine
        self.assertNotIn("newpass", joined)
        self.assertNotIn(NEW_RTSP, joined)
        self.assertNotIn("old-secret", joined)


class TestFieldsMatchSchema(unittest.TestCase):
    def test_option_kinds_equal_config_yaml_schema(self):
        text = open(os.path.join(ADDON, "config.yaml"),
                    encoding="utf-8").read()
        schema = text.split("schema:", 1)[1]
        keys = re.findall(r"(?m)^  ([a-z_0-9]+):", schema)
        self.assertEqual(set(keys), set(OPTION_KINDS))
        self.assertEqual(len(keys), len(OPTION_KINDS))

    def test_fields_descriptors(self):
        fields = settings_fields()
        self.assertEqual([f["key"] for f in fields], list(OPTION_KINDS))
        by_key = {f["key"]: f for f in fields}
        self.assertEqual(by_key["log_level"]["choices"], list(LOG_LEVELS))
        self.assertEqual(by_key["mqtt_password"]["kind"], "password")
        self.assertEqual(by_key["live_stream_url"]["kind"], "password")
        self.assertEqual(by_key["learn_kaggle_api_key"]["kind"], "password")
        self.assertEqual(by_key["mqtt_port"]["kind"], "port")
        self.assertEqual(by_key["basking_zone"]["kind"], "zone")
        self.assertEqual(by_key["zones_json"]["kind"], "zones_json")
        # 43 upstream options + 9 Learn options (including backend).
        self.assertEqual(len(OPTION_KINDS), 64)


class TestZonesJsonSync(unittest.TestCase):
    """Zones v2 (v1.7.0) at the writer: a save carrying
    zones_json writes it canonically AND keeps the three
    classic options in sync (bounding rect per classic, []
    when removed); a malformed zones_json writes nothing;
    a save without zones_json leaves the zones untouched."""

    ZONES = [
        {"id": "basking", "name": "Basking", "classic": "basking",
         "shape": "poly",
         "points": [[0.50, 0.10], [0.90, 0.05], [0.95, 0.40]]},
        {"id": "custom-1", "name": "Supply tub", "classic": None,
         "shape": "rect", "points": [[0.40, 0.60], [0.60, 0.95]]},
    ]

    def make_writer(self, transport):
        self.scheduler = CaptureScheduler()
        return SelfConfigWriter(
            CURRENT, transport=transport,
            restart_scheduler=self.scheduler)

    def written(self, transport):
        calls = [p for _m, path, p in transport.calls
                 if path.endswith("/options")]
        self.assertEqual(len(calls), 1)
        return calls[0]["options"]

    def test_zones_json_save_syncs_classics(self):
        import json as _json

        transport = FakeTransport()
        ok, _msg = self.make_writer(transport).save(
            {"zones_json": _json.dumps(self.ZONES)})
        self.assertTrue(ok)
        options = self.written(transport)
        # Polygon classic -> its bounding rect for the tracker.
        self.assertEqual(options["basking_zone"], [0.50, 0.05, 0.95, 0.40])
        # Classics absent from the list are removed: [].
        self.assertEqual(options["hide_zone"], [])
        self.assertEqual(options["feed_zone"], [])
        saved = _json.loads(options["zones_json"])
        self.assertEqual([z["name"] for z in saved],
                         ["Basking", "Supply tub"])

    def test_malformed_zones_json_writes_nothing(self):
        transport = FakeTransport()
        ok, message = self.make_writer(transport).save(
            {"zones_json": "[{bad json"})
        self.assertFalse(ok)
        self.assertIn("not saved", message.lower())
        self.assertEqual(transport.calls, [])

    def test_save_without_zones_json_leaves_zones_untouched(self):
        transport = FakeTransport()
        ok, _msg = self.make_writer(transport).save({"scan_interval": 30})
        self.assertTrue(ok)
        options = self.written(transport)
        self.assertEqual(options["zones_json"], CURRENT["zones_json"])
        self.assertEqual(options["basking_zone"], CURRENT["basking_zone"])


def info_body(current="1.5.1", latest="1.5.2",
              slug="abc_bearded_dragon_ai", envelope=True):
    data = {"version": current, "slug": slug}
    if latest is not None:
        data["version_latest"] = latest
    payload = {"result": "ok", "data": data} if envelope else data
    return json.dumps(payload).encode("utf-8")


class TestUpdateChecker(unittest.TestCase):
    def make_checker(self, transport, **kw):
        kw.setdefault("clock", lambda: 1000.0)
        return UpdateChecker(transport=transport, **kw)

    def test_newer_version_reported(self):
        transport = FakeTransport(info_body=info_body())
        update = self.make_checker(transport).update_available()
        self.assertEqual(
            update, {"current": "1.5.1", "latest": "1.5.2",
                     "slug": "abc_bearded_dragon_ai"})
        self.assertEqual(transport.paths(), ["/addons/self/info"])
        self.assertEqual(transport.calls[0][0], "GET")

    def test_equal_and_older_are_no_banner(self):
        for latest in ("1.5.1", "1.5.0", "1.4.9"):
            transport = FakeTransport(info_body=info_body(latest=latest))
            self.assertIsNone(
                self.make_checker(transport).update_available())

    def test_missing_latest_field_is_no_banner(self):
        transport = FakeTransport(info_body=info_body(latest=None))
        self.assertIsNone(self.make_checker(transport).update_available())

    def test_top_level_shape_without_envelope(self):
        transport = FakeTransport(info_body=info_body(envelope=False))
        self.assertIsNotNone(
            self.make_checker(transport).update_available())

    def test_failures_are_no_banner(self):
        for transport in (
                FakeTransport(statuses={"/addons/self/info": 500}),
                FakeTransport(raises={"/addons/self/info"}),
                FakeTransport(info_body=b"not json")):
            self.assertIsNone(
                self.make_checker(transport).update_available())

    def test_checks_are_cached_for_the_window(self):
        now = [1000.0]
        transport = FakeTransport(info_body=info_body())
        checker = UpdateChecker(
            transport=transport, clock=lambda: now[0],
            cache_seconds=600.0)
        checker.update_available()
        checker.update_available()
        self.assertEqual(len(transport.calls), 1)
        now[0] += 601.0
        checker.update_available()
        self.assertEqual(len(transport.calls), 2)


class TestVersionNewer(unittest.TestCase):
    def test_cases(self):
        self.assertTrue(version_newer("1.5.2", "1.5.1"))
        self.assertFalse(version_newer("1.5.1", "1.5.2"))
        self.assertTrue(version_newer("1.10.0", "1.9.9"))
        self.assertFalse(version_newer("1.5", "1.5.0"))
        self.assertFalse(version_newer("1.5.0", "1.5"))
        self.assertTrue(version_newer("2.0.0", "1.99.9"))
        self.assertFalse(version_newer("abc", "1.0.0"))
        self.assertFalse(version_newer("1.0.0", ""))
        self.assertFalse(version_newer("", ""))


if __name__ == "__main__":
    unittest.main()
