"""Dragon Learner download target (panel Settings).

The Settings "Get the Dragon Learner app" group's download
button offers the companion Android app. Its target is
resolved here — NOT in the panel module, which holds no
URLs (the same separation as model_download.py): the
target comes from the phone app's own update feed (the
same update.json the phone's in-app updater reads), so
the button always offers the newest release. The feed is
fetched at most once per TTL and the last good answer is
kept; on ANY failure the pinned constants below are used,
so the button never renders broken or points nowhere.
Outbound-only posture: a plain GET of a public file;
nothing listens, and no setting exists for any of this.
"""

import json
import re
import time
import urllib.request

# The Settings "Get the Dragon Learner app" group carries a
# download button for the companion Android app. The target is
# resolved from the phone app's own update feed (the same file
# the phone's in-app updater reads), so the button always
# offers the newest release; the feed is fetched at most once
# per TTL and the last good answer is kept. On ANY failure
# the pinned constants below are used, so the button never
# renders broken or points nowhere. Outbound-only posture: a
# plain GET of a public file; nothing new listens, and no
# setting exists for any of this.
LEARNER_FEED_URL = (
    "https://raw.githubusercontent.com/krisrice1990-alt/"
    "bearded-dragon-ai/feature/learning-app/learning-app/"
    "update.json")
LEARNER_FALLBACK_VERSION = "0.3.0"
LEARNER_FALLBACK_URL = (
    "https://github.com/krisrice1990-alt/bearded-dragon-ai/"
    "releases/download/learning-v0.3.0/"
    "DragonLearning-v0.3.0.apk")
# Recheck cadence (owner's call, 2026-10-27): the card
# re-reads the feed every 15 minutes — at 6 hours it served
# a stale phone version for an evening. The failure retry
# is the SAME 15 minutes on purpose: the backoff check in
# learner_download_info() reads the attempt stamp that a
# successful fetch also sets, so a retry LONGER than the
# TTL would swallow the TTL-expired refetch (the backoff
# branch would hand back the cache at TTL+1 and the feed
# would only really be re-read at the retry interval).
# Retry must never exceed TTL; test_app_download pins it.
LEARNER_FEED_TTL_SECONDS = 15 * 60
LEARNER_FEED_RETRY_SECONDS = 15 * 60
_LEARNER_FEED_CACHE = {"at": 0.0, "attempt_at": 0.0,
                       "version": None, "url": None}
_LEARNER_VERSION_RE = re.compile(r"^\d+\.\d+\.\d+$")
_LEARNER_URL_PREFIX = (
    "https://github.com/krisrice1990-alt/bearded-dragon-ai/"
    "releases/download/learning-v")


def _fetch_learner_feed():
    """One update-feed fetch -> (version, apk_url), validated.

    Raises on any problem (network, HTTP, JSON, shape) — the
    caller decides what a failure means. The version must be
    a plain x.y.z and the URL must be one of this project's
    own learning-* release assets: a feed that says anything
    else is treated as broken, never trusted."""
    req = urllib.request.Request(
        LEARNER_FEED_URL,
        headers={"User-Agent": "AnimalDetectorPanel/1"})
    with urllib.request.urlopen(req, timeout=5) as resp:
        raw = resp.read(65536)
    data = json.loads(raw.decode("utf-8"))
    if not isinstance(data, dict):
        raise ValueError("learner feed is not an object")
    version = data.get("version_name")
    url = data.get("apk_url")
    if not isinstance(version, str) or \
            not _LEARNER_VERSION_RE.match(version.strip()):
        raise ValueError("learner feed version is unusable")
    if not isinstance(url, str) or \
            not url.startswith(_LEARNER_URL_PREFIX) or \
            not url.endswith(".apk"):
        raise ValueError("learner feed apk_url is unusable")
    return version.strip(), url


def learner_download_info(now=None, fetch=None):
    """The (version, apk_url) the download button offers.

    The feed's pair when the feed answers; the cached last
    good pair while it is fresh (TTL) or when a refresh
    fails; the pinned fallback pair when nothing good is
    known. A failed attempt backs off for
    LEARNER_FEED_RETRY_SECONDS so a dead feed cannot stall
    page renders. The version label and the download target
    always come from the same pair, so the version shown is
    the version the button downloads."""
    if now is None:
        now = time.time()
    if fetch is None:
        fetch = _fetch_learner_feed
    cache = _LEARNER_FEED_CACHE
    if cache["version"] is not None and \
            now - cache["at"] < LEARNER_FEED_TTL_SECONDS:
        return cache["version"], cache["url"]
    if cache["attempt_at"] > 0 and \
            now - cache["attempt_at"] < LEARNER_FEED_RETRY_SECONDS:
        if cache["version"] is not None:
            return cache["version"], cache["url"]
        return LEARNER_FALLBACK_VERSION, LEARNER_FALLBACK_URL
    cache["attempt_at"] = now
    try:
        version, url = fetch()
    except Exception:
        if cache["version"] is not None:
            return cache["version"], cache["url"]
        return LEARNER_FALLBACK_VERSION, LEARNER_FALLBACK_URL
    cache.update(at=now, attempt_at=now, version=version, url=url)
    return version, url


