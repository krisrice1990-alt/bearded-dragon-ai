"""Dragon Learner download spot (Settings) tests.

Owner ask: "Can we make it so u can download it in ha app
if u want to use it and put it under settings", with the
placement pinned: between Notifications and System.

The spot is a SETTINGS_GROUPS entry with NO keys ("Get
the Dragon Learner app") whose content is rendered
server-side like the pairing group's: a download button
for the companion Android app. It is not a setting — no
config key, no form controls — so a settings save can
never see or touch it, and the add-on works exactly as
before without the phone app.

The button's target is resolved from the phone app's own
update feed (the same update.json the phone's in-app
updater reads), cached for a TTL with the last good pair
kept; on ANY feed failure the pinned fallback pair (the
current release at build time) is used, so the button
never renders broken or points nowhere. The version
label always comes from the same pair as the URL, so the
version shown is the version downloaded.

Pinned here:
- the resolver: feed pair used + cached, refetch after
  the TTL, last good kept on failure, pinned fallback
  when nothing good is known, retry backoff so a dead
  feed cannot stall page renders;
- the raw fetch's validation (plain x.y.z version, this
  project's own release-asset URL — anything else is
  treated as a broken feed);
- the section HTML from a sample feed pair and from the
  fallback;
- the served page: placeholder substituted, group order
  Notifications -> Get the Dragon Learner app -> System;
- a settings save round-trip is unaffected by the spot.
"""

import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request
from unittest import mock

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import learner_download  # noqa: E402
import main as worker_main  # noqa: E402
from learner_download import (  # noqa: E402
    LEARNER_FALLBACK_URL,
    LEARNER_FALLBACK_VERSION,
    LEARNER_FEED_RETRY_SECONDS,
    LEARNER_FEED_TTL_SECONDS,
    learner_download_info,
)
from selfconfig import settings_fields  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

SAMPLE_VERSION = "9.9.9"
SAMPLE_URL = (
    "https://github.com/krisrice1990-alt/bearded-dragon-ai/"
    "releases/download/learning-v9.9.9/DragonLearning-v9.9.9.apk")
SAMPLE_FEED = json.dumps({
    "version_name": SAMPLE_VERSION, "apk_url": SAMPLE_URL,
    "version_code": 99, "sha256": "0" * 64}).encode("utf-8")


class CacheCase(unittest.TestCase):
    def setUp(self):
        self._cache = dict(learner_download._LEARNER_FEED_CACHE)
        learner_download._LEARNER_FEED_CACHE.update(
            at=0.0, attempt_at=0.0, version=None, url=None)
        self.addCleanup(
            lambda: learner_download._LEARNER_FEED_CACHE.update(self._cache))


class ResolverTest(CacheCase):
    def test_feed_pair_used_and_cached_for_the_ttl(self):
        calls = []

        def fetch():
            calls.append(1)
            return SAMPLE_VERSION, SAMPLE_URL

        pair = learner_download_info(now=10_000.0, fetch=fetch)
        self.assertEqual(pair, (SAMPLE_VERSION, SAMPLE_URL))
        pair = learner_download_info(
            now=10_000.0 + LEARNER_FEED_TTL_SECONDS - 1, fetch=fetch)
        self.assertEqual(pair, (SAMPLE_VERSION, SAMPLE_URL))
        self.assertEqual(len(calls), 1)

    def test_refetch_after_the_ttl(self):
        calls = []

        def fetch():
            calls.append(1)
            return SAMPLE_VERSION, SAMPLE_URL

        learner_download_info(now=10_000.0, fetch=fetch)
        learner_download_info(
            now=10_000.0 + LEARNER_FEED_TTL_SECONDS + 1, fetch=fetch)
        self.assertEqual(len(calls), 2)

    def test_failure_without_cache_uses_the_pinned_fallback(self):
        def fetch():
            raise RuntimeError("feed down")

        pair = learner_download_info(now=10_000.0, fetch=fetch)
        self.assertEqual(
            pair, (LEARNER_FALLBACK_VERSION, LEARNER_FALLBACK_URL))
        # The pinned fallback is the current release at build
        # time, a well-formed asset URL for it.
        self.assertEqual(LEARNER_FALLBACK_VERSION, "0.3.0")
        self.assertIn("learning-v0.3.0", LEARNER_FALLBACK_URL)
        self.assertTrue(LEARNER_FALLBACK_URL.endswith(".apk"))

    def test_failure_keeps_the_last_good_pair(self):
        state = {"fail": False}

        def fetch():
            if state["fail"]:
                raise RuntimeError("feed down")
            return SAMPLE_VERSION, SAMPLE_URL

        learner_download_info(now=10_000.0, fetch=fetch)
        state["fail"] = True
        pair = learner_download_info(
            now=10_000.0 + LEARNER_FEED_TTL_SECONDS + 1, fetch=fetch)
        self.assertEqual(pair, (SAMPLE_VERSION, SAMPLE_URL))

    def test_failed_attempt_backs_off(self):
        calls = []

        def fetch():
            calls.append(1)
            raise RuntimeError("feed down")

        learner_download_info(now=10_000.0, fetch=fetch)
        pair = learner_download_info(
            now=10_000.0 + LEARNER_FEED_RETRY_SECONDS - 1, fetch=fetch)
        self.assertEqual(
            pair, (LEARNER_FALLBACK_VERSION, LEARNER_FALLBACK_URL))
        self.assertEqual(len(calls), 1)
        learner_download_info(
            now=10_000.0 + LEARNER_FEED_RETRY_SECONDS + 1, fetch=fetch)
        self.assertEqual(len(calls), 2)

    def test_recadence_is_fifteen_minutes(self):
        # Owner's call (2026-10-27): re-check the feed every
        # 15 minutes — at the original 6 hours the card
        # served a stale phone version for an evening. The
        # failure retry must also never exceed the TTL: the
        # backoff check reads the attempt stamp that a
        # successful fetch sets too, so retry > TTL silently
        # swallows the TTL-expired refetch (with TTL at
        # 15 min and retry left at 30 min,
        # test_refetch_after_the_ttl fails — the feed is
        # not re-read at TTL+1).
        self.assertEqual(LEARNER_FEED_TTL_SECONDS, 15 * 60)
        self.assertLessEqual(
            LEARNER_FEED_RETRY_SECONDS, LEARNER_FEED_TTL_SECONDS)

    def test_failed_refresh_after_the_ttl_also_backs_off(self):
        calls = []
        state = {"fail": False}

        def fetch():
            calls.append(1)
            if state["fail"]:
                raise RuntimeError("feed down")
            return SAMPLE_VERSION, SAMPLE_URL

        learner_download_info(now=10_000.0, fetch=fetch)
        state["fail"] = True
        # At TTL+1 a real refresh is attempted (the backoff
        # does not swallow it), it fails, and the last good
        # pair is what the button keeps offering.
        pair = learner_download_info(
            now=10_000.0 + LEARNER_FEED_TTL_SECONDS + 1, fetch=fetch)
        self.assertEqual(pair, (SAMPLE_VERSION, SAMPLE_URL))
        self.assertEqual(len(calls), 2)
        # That failed attempt starts its own backoff: no
        # third attempt until the retry interval passes.
        pair = learner_download_info(
            now=10_000.0 + LEARNER_FEED_TTL_SECONDS + 1
            + LEARNER_FEED_RETRY_SECONDS - 1, fetch=fetch)
        self.assertEqual(pair, (SAMPLE_VERSION, SAMPLE_URL))
        self.assertEqual(len(calls), 2)


class _Resp:
    def __init__(self, body):
        self._body = body

    def read(self, _n=-1):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FetchValidationTest(CacheCase):
    def _fetch_with_body(self, body):
        with mock.patch(
                "urllib.request.urlopen",
                return_value=_Resp(body)) as urlopen:
            pair = learner_download._fetch_learner_feed()
        self.assertTrue(
            urlopen.call_args[0][0].full_url.startswith(
                "https://raw.githubusercontent.com/"))
        return pair

    def test_real_feed_shape_parses(self):
        self.assertEqual(
            self._fetch_with_body(SAMPLE_FEED),
            (SAMPLE_VERSION, SAMPLE_URL))

    def test_garbage_feed_is_a_failure(self):
        for body in (b"not json", b"[1, 2]", b"{}",
                     json.dumps({"version_name": "banana",
                                 "apk_url": SAMPLE_URL}).encode(),
                     json.dumps({"version_name": SAMPLE_VERSION,
                                 "apk_url": "https://example.com/"
                                            "DragonLearning.apk"}).encode(),
                     json.dumps({"version_name": SAMPLE_VERSION,
                                 "apk_url": SAMPLE_URL + ".zip"}).encode()):
            with self.assertRaises(Exception):
                self._fetch_with_body(body)


class PanelCase(CacheCase):
    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain)
        self._orig_fetch = learner_download._fetch_learner_feed
        self.addCleanup(self._restore_fetch)

    def _restore_fetch(self):
        learner_download._fetch_learner_feed = self._orig_fetch

    def use_fetch(self, fn):
        learner_download._fetch_learner_feed = fn


class SectionTest(PanelCase):
    def test_section_from_the_feed_pair(self):
        self.use_fetch(lambda: (SAMPLE_VERSION, SAMPLE_URL))
        html = self.state.learner_section_html()
        self.assertIn('id="sec-learner"', html)
        self.assertIn('href="' + SAMPLE_URL + '"', html)
        self.assertIn("Version " + SAMPLE_VERSION, html)
        self.assertIn("Download Dragon Learner", html)
        self.assertIn("Android", html)

    def test_section_falls_back_and_still_renders(self):
        def dead():
            raise RuntimeError("feed down")

        self.use_fetch(dead)
        html = self.state.learner_section_html()
        self.assertIn('href="' + LEARNER_FALLBACK_URL + '"', html)
        self.assertIn(
            "Version " + LEARNER_FALLBACK_VERSION, html)
        self.assertIn("Download Dragon Learner", html)


class HttpCase(PanelCase):
    def setUp(self):
        super().setUp()
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()


class ServedPageTest(HttpCase):
    def test_page_has_the_spot_filled_from_the_feed(self):
        self.use_fetch(lambda: (SAMPLE_VERSION, SAMPLE_URL))
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertNotIn(b"__LEARNER_SECTION__", body)
        self.assertIn(SAMPLE_URL.encode(), body)
        self.assertIn(b"dl-learner-slot", body)
        text = body.decode("utf-8")
        start = text.index("const SETTINGS_GROUPS")
        positions = [
            text.index(f'"{title}"', start) for title in (
                "Notifications", "Get the Dragon Learner app",
                "System")]
        self.assertEqual(positions, sorted(positions))

    def test_page_falls_back_when_the_feed_is_dead(self):
        def dead():
            raise RuntimeError("feed down")

        self.use_fetch(dead)
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertNotIn(b"__LEARNER_SECTION__", body)
        self.assertIn(LEARNER_FALLBACK_URL.encode(), body)


def _form_values(fields):
    """A plausible submitted value for every field, by kind
    (mirrors test_panel's helper, incl. its fences)."""
    values = {}
    for field in fields:
        if field["key"].startswith("learn_"):
            continue
        kind = field["kind"]
        if kind == "bool":
            if field["key"] == "audio_enabled":
                continue
            values[field["key"]] = "on"
        elif kind in ("int", "port"):
            values[field["key"]] = "10"
        elif kind == "float":
            values[field["key"]] = "0.5"
        elif kind == "zone":
            values[field["key"]] = "0.1,0.1,0.9,0.9"
        elif kind == "zones_json":
            values[field["key"]] = ""
        elif kind == "strlist":
            values[field["key"]] = "crash, camera_offline"
        elif kind == "log_level":
            values[field["key"]] = "info"
        elif kind == "source_mode":
            values[field["key"]] = "direct_rtsp"
        elif kind == "model_version":
            values[field["key"]] = "v1"
        elif kind == "decode_mode":
            values[field["key"]] = "auto"
        elif kind == "password":
            values[field["key"]] = ""
        elif field["key"] == "snapshot_url":
            values[field["key"]] = (
                "http://192.0.2.3:1984/api/frame.jpeg?src=testcam")
        elif field["key"] in ("quiet_hours_start", "quiet_hours_end"):
            values[field["key"]] = ""
        else:
            values[field["key"]] = "x"
    return values


class SaveRoundTripTest(HttpCase):
    def test_settings_save_is_unaffected_by_the_spot(self):
        self.use_fetch(lambda: (SAMPLE_VERSION, SAMPLE_URL))
        saved = []

        def on_save(submitted):
            saved.append(submitted)
            return True, "Settings saved."

        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(
                {"mqtt_password": "real-secret",
                 "scan_interval": 10}),
            settings_fields=settings_fields(),
            on_save=on_save)
        self.server.stop()
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

        values = _form_values(settings_fields())
        values["token"] = self.state.form_token
        body = urllib.parse.urlencode(values).encode("utf-8")
        code, resp = self.fetch("/settings", method="POST", data=body)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(resp)["ok"])
        self.assertEqual(len(saved), 1)
        submitted = saved[0]
        # Known values round-trip typed, as before...
        self.assertEqual(submitted["scan_interval"], 10)
        # ...and the download spot contributes nothing: no
        # key for it exists in what a save carries.
        for key in submitted:
            self.assertNotIn("learner", key)
            self.assertNotIn("download", key)


if __name__ == "__main__":
    unittest.main()
