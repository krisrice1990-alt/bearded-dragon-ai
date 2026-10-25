"""Frigate frame source (v1.9.5; Frigate-only detection v1.9.9).

Frigate already holds one RTSP stream open for the camera it
watches, and serves the newest frame from it at
``GET {base}/api/{camera}/latest.jpg`` — no new connection to
the camera at all. That endpoint is Frigate's documented
snapshot endpoint (the Home Assistant Frigate integration's
image entities fetch from it too), current in the Frigate
0.14 the project supports. Detection uses Frigate ONLY:
since v1.9.9 the worker never falls back to a Home Assistant
snapshot or MJPEG stream — when Frigate cannot serve a valid
frame, the cycle counts as a camera failure and the panel
says so, instead of silently showing another camera's picture
as Spike. A bad answer is an error, never a faked frame:
non-200, a transport failure, or bytes that are not a JPEG
all raise FrigateError (with a ``kind`` so the worker can
report the failure plainly: unavailable, invalid frame,
auth, or camera not found).

Auto-detect (v1.9.9): when no camera name is configured, the
add-on discovers Frigate itself — GET {base}/api/config on
the known Frigate add-on addresses, in order, and adopts the
camera automatically when Frigate has exactly one. With
several cameras, match_camera() matches the Frigate names
against the Home Assistant enclosure camera's entity id and
friendly name; exactly one credible match is adopted, and
several matches are never guessed. No Frigate answering:
detection waits and keeps retrying discovery.

No authentication: Frigate's API serves latest.jpg without a
login on the local network by design, and this module talks to
no host but the configured Frigate base URL or the fixed
candidate add-on addresses below. No credentials are ever
read, logged, or sent.
"""
from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

log = logging.getLogger("animal_detector.frigate")

#: Frigate's address when it runs as the Home Assistant add-on
#: (the container's internal hostname on the add-on network).
#: Used when frigate_camera is set but frigate_url is blank.
DEFAULT_BASE_URL = "http://ccab4aaf-frigate:5000"

#: The Frigate add-on addresses auto-detect probes, in order
#: (v1.9.9): the standard add-on first, then the old-CPU
#: variant the owner's host needs (no AVX), then the
#: full-access / beta variants. Fixed hostnames only — a
#: probe never follows a redirect or a configured value to
#: any other host.
CANDIDATE_BASE_URLS = (
    "http://ccab4aaf-frigate:5000",
    "http://ccab4aaf-frigate-oldcpu:5000",
    "http://ccab4aaf-frigate-fa:5000",
    "http://ccab4aaf-frigate-beta:5000",
    "http://ccab4aaf-frigate-fa-beta:5000",
)


class FrigateError(Exception):
    """Frigate did not return a usable frame.

    ``kind`` names the failure so the worker can report it
    plainly instead of guessing from the message text:
    "unavailable" (no answer, timeout, or an HTTP 5xx/other
    non-200), "invalid_frame" (bytes that are not a JPEG),
    "auth" (HTTP 401/403 — Frigate refusing the request),
    "not_found" (HTTP 404 — no such camera in Frigate).
    """

    def __init__(self, message: str, kind: str = "unavailable"):
        super().__init__(message)
        self.kind = kind


def fetch_latest_jpeg(base_url: str, camera: str,
                      timeout: int = 15) -> bytes:
    """GET {base_url}/api/{camera}/latest.jpg -> JPEG bytes.

    Raises FrigateError on any non-200 answer, transport
    failure, or bytes that are not a JPEG image (same bar as
    app/ha_api.py fetch_snapshot: at least 100 bytes starting
    with the JPEG start marker).
    """
    base = str(base_url or "").strip().rstrip("/")
    name = str(camera or "").strip()
    if not base or not name:
        raise FrigateError("Frigate needs a base URL and a camera name")
    url = base + "/api/" + urllib.parse.quote(name, safe="") + "/latest.jpg"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            body = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise FrigateError(
                f"Frigate latest.jpg for {name!r} returned HTTP "
                f"{exc.code} (not allowed)",
                kind="auth") from exc
        if exc.code == 404:
            raise FrigateError(
                f"Frigate has no camera {name!r} (HTTP 404)",
                kind="not_found") from exc
        raise FrigateError(
            f"Frigate latest.jpg for {name!r} returned HTTP {exc.code}"
        ) from exc
    except Exception as exc:  # URLError, timeout, connection reset, ...
        raise FrigateError(
            f"Frigate request for {name!r} failed: {exc}") from exc
    if status == 401 or status == 403:
        raise FrigateError(
            f"Frigate latest.jpg for {name!r} returned HTTP {status} "
            "(not allowed)", kind="auth")
    if status == 404:
        raise FrigateError(
            f"Frigate has no camera {name!r} (HTTP 404)",
            kind="not_found")
    if status != 200:
        raise FrigateError(
            f"Frigate latest.jpg for {name!r} returned HTTP {status}")
    if len(body) < 100 or not body.startswith(b"\xff\xd8"):
        raise FrigateError(
            f"Frigate latest.jpg for {name!r} did not return a JPEG image",
            kind="invalid_frame")
    return body


def discover_cameras(base_url: str, timeout: int = 3) -> list[str]:
    """Camera names from a Frigate instance's /api/config.

    Returns the keys of the config's "cameras" object, in the
    order Frigate lists them. Raises FrigateError on any
    failure: no answer, a non-200 status, a body that is not
    JSON, or a config without a "cameras" object. The names
    are Frigate's own — plain identifiers, never paths — and
    are returned as-is for the caller to display or adopt.
    """
    base = str(base_url or "").strip().rstrip("/")
    if not base:
        raise FrigateError("Frigate discovery needs a base URL")
    url = base + "/api/config"
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = resp.status
            body = resp.read()
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise FrigateError(
                f"Frigate config at {base!r} returned HTTP {exc.code} "
                "(not allowed)", kind="auth") from exc
        raise FrigateError(
            f"Frigate config at {base!r} returned HTTP {exc.code}"
        ) from exc
    except Exception as exc:  # URLError, timeout, connection reset, ...
        raise FrigateError(
            f"Frigate config at {base!r} failed: {exc}") from exc
    if status != 200:
        raise FrigateError(
            f"Frigate config at {base!r} returned HTTP {status}")
    try:
        config = json.loads(body.decode("utf-8"))
    except Exception as exc:
        raise FrigateError(
            f"Frigate config at {base!r} is not JSON: {exc}") from exc
    cameras = config.get("cameras") if isinstance(config, dict) else None
    if not isinstance(cameras, dict):
        raise FrigateError(
            f"Frigate config at {base!r} has no cameras object")
    names = [str(name) for name in cameras.keys() if str(name).strip()]
    return names


def auto_detect(configured_url: str | None = None,
                timeout: int = 3) -> tuple[str | None, list[str]]:
    """Find a Frigate instance and its cameras, if any.

    Tries the configured URL first (when one is given), then
    each of CANDIDATE_BASE_URLS in order, skipping a
    candidate that duplicates the configured URL. Returns
    (base_url, [camera names]) for the FIRST Frigate that
    answers its /api/config — even when it lists no cameras —
    or (None, []) when nothing answers. Never raises: a
    Frigate that does not answer is simply not there yet
    (it may be installed later), and the caller decides what
    "no Frigate" means. Only the fixed candidate hosts and
    the configured URL are ever contacted.
    """
    tried: list[str] = []
    for base in [configured_url] + list(CANDIDATE_BASE_URLS):
        if not base:
            continue
        base = str(base).strip().rstrip("/")
        if not base or base in tried:
            continue
        tried.append(base)
        try:
            return base, discover_cameras(base, timeout=timeout)
        except FrigateError:
            continue
    return None, []


def _normalize_name(value: str) -> str:
    """A camera name reduced to lowercase letters and digits.

    "camera.terrarium", "Terrarium", "terrarium_hd" and
    "Terrarium Cam" all reduce to comparable forms, so a
    Frigate camera name can be matched against a Home
    Assistant entity id or friendly name without assuming
    the two systems spell it the same way. An entity id is
    NEVER assumed to equal a Frigate camera name — this is
    only a comparison, and a match still has to be unique.
    """
    return "".join(ch for ch in str(value or "").lower()
                   if ch.isalnum())


def match_camera(names: list[str],
                 entity_labels: list[tuple[str, str | None]]
                 ) -> tuple[str | None, list[str]]:
    """Match Frigate camera names to the enclosure camera.

    ``names`` are the cameras Frigate lists; ``entity_labels``
    are (entity_id, friendly_name) pairs for the Home
    Assistant cameras, best-effort (a missing friendly name
    is None). Returns (matched_name, matched_names):

    - a STRONG match is a Frigate name whose normalized form
      equals the normalized entity slug (the part after
      "camera.") or the normalized friendly name. Exactly one
      strong match is adopted; several strong matches are
      ambiguous and none is adopted.
    - with no strong match, a WEAK match is a name where one
      normalized form contains the other (the shorter side at
      least 4 characters, so "cam" cannot match everything).
      Exactly one weak match is adopted; several are
      ambiguous.
    - no match at all returns (None, []) — the caller then
      shows every discovered name and asks for a pick.

    Never raises, never guesses: ambiguity always returns
    None with the list of names that matched, so the panel
    can ask instead of the worker picking a wrong camera.
    """
    labels: set[str] = set()
    for entity_id, friendly in entity_labels or []:
        slug = str(entity_id or "").split(".", 1)[-1]
        for value in (slug, friendly):
            norm = _normalize_name(value)
            if len(norm) >= 3:
                labels.add(norm)
    if not labels:
        return None, []
    strong: list[str] = []
    weak: list[str] = []
    for name in names or []:
        norm = _normalize_name(name)
        if not norm:
            continue
        if norm in labels:
            strong.append(name)
            continue
        for label in labels:
            shorter = min(len(norm), len(label))
            if shorter >= 4 and (norm in label or label in norm):
                weak.append(name)
                break
    if len(strong) == 1:
        return strong[0], strong
    if len(strong) > 1:
        return None, strong
    if len(weak) == 1:
        return weak[0], weak
    return None, weak



def test_connection(base_url: str, camera: str,
                    timeout: int = 5) -> dict:
    """Test one Frigate connection, without adopting anything.

    Returns {"ok": bool, "detail": str, "cameras": [...]}.
    Steps: (1) GET /api/config — Frigate reachable? which cameras
    does it list? (2) when a camera name is given, GET its
    latest.jpg — does it return a JPEG? A failure at either step
    says plainly which step failed and why; nothing is adopted,
    no state changes, no frame source switches. The panel's
    "Test Connection" button calls this through the worker.
    """
    base = str(base_url or "").strip().rstrip("/")
    name = str(camera or "").strip()
    if not base:
        return {"ok": False, "detail": "No Frigate URL is configured.",
                "cameras": []}
    try:
        cameras = discover_cameras(base, timeout=timeout)
    except FrigateError as exc:
        return {"ok": False,
                "detail": f"Frigate did not answer at {base}: {exc}",
                "cameras": []}
    if not name:
        return {"ok": True,
                "detail": f"Frigate answered at {base} and lists "
                          f"{len(cameras)} camera(s) ({', '.join(cameras) or 'none'}). "
                          "No camera name was given, so no frame was fetched.",
                "cameras": cameras}
    if name not in cameras:
        return {"ok": False,
                "detail": f"Frigate answered at {base} but has no camera "
                          f"named {name!r} (it lists: "
                          f"{', '.join(cameras) or 'none'}).",
                "cameras": cameras}
    try:
        fetch_latest_jpeg(base, name, timeout=timeout)
    except FrigateError as exc:
        return {"ok": False,
                "detail": f"Frigate answered at {base} and lists camera "
                          f"{name!r}, but its latest.jpg failed: {exc}",
                "cameras": cameras}
    return {"ok": True,
            "detail": f"Frigate at {base}, camera {name!r}: config "
                      "answered and latest.jpg returned a JPEG image.",
            "cameras": cameras}


# A frame counts as "live" if one arrived within this window
# (the same freshness rule as app/liveview.py and
# app/hastream.py).
_FRESH_SECONDS = 10.0


class FrigateLive:
    """Viewer-gated live view from Frigate's latest.jpg (v1.9.9).

    Frigate already holds the camera's stream open, so polling
    its latest.jpg about every 2 seconds costs the camera
    nothing — that is what makes it the live view when the
    worker has adopted Frigate, instead of the Home Assistant
    stream that keeps dying as the Tapo C200's stream slots
    are taken. Duck-type compatible with HaCameraStream for
    the panel: ``latest()`` -> (newest JPEG bytes, sequence),
    ``ok()``, ``failed()``, ``available()``, plus the viewer
    gate ``acquire()`` / ``release()`` and ``source_kind``
    "frigate". The poll thread runs ONLY while a viewer is
    watching; a failed poll marks the source failed (with a
    cooldown, like HaCameraStream) and the poller keeps
    retrying, so a recovered Frigate clears the failure on
    the next good picture. ``fetcher`` is injectable (same
    call shape as fetch_latest_jpeg) so tests never need a
    real Frigate.
    """

    source_kind = "frigate"

    def __init__(self, base_url: str, camera: str,
                 poll_seconds: float = 2.0, fetch_timeout: int = 5,
                 retry_after: float = 30.0,
                 clock=time.monotonic, fetcher=None):
        self._base_url = str(base_url or "").strip().rstrip("/")
        self._camera = str(camera or "").strip()
        self._poll_seconds = float(poll_seconds)
        self._fetch_timeout = int(fetch_timeout)
        self._retry_after = float(retry_after)
        self._clock = clock
        self._fetcher = fetcher or fetch_latest_jpeg
        self._cond = threading.Condition()
        self._frame: bytes | None = None
        self._seq = 0
        self._last_frame_at = 0.0  # monotonic (self._clock)
        self._viewers = 0
        self._failed = False
        self._failed_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- viewer gate --------------------------------------------------

    def acquire(self) -> bool:
        """Register one viewer; start polling on the first.

        Returns False (and starts nothing) while a recent
        failure is still inside its cooldown — the caller
        then answers with the honest fallback instead of
        hammering a Frigate that just refused.
        """
        with self._cond:
            if self._failed and \
                    (self._clock() - self._failed_at) < self._retry_after:
                return False
            self._viewers += 1
            if self._thread is not None and self._thread.is_alive():
                return True
            self._thread = None  # a finished (failed/ended) poller
            self._failed = False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="frigate-live", daemon=True)
            self._thread.start()
            return True

    def release(self) -> None:
        """Unregister one viewer; the last one stops polling."""
        thread = None
        with self._cond:
            if self._viewers > 0:
                self._viewers -= 1
            if self._viewers == 0 and self._thread is not None:
                self._stop.set()
                thread = self._thread
                self._thread = None
        if thread is not None:
            thread.join(timeout=2.0)

    def stop(self) -> None:
        """Stop everything, whatever the viewer count (shutdown)."""
        with self._cond:
            self._viewers = 0
        self.release()

    def viewers(self) -> int:
        with self._cond:
            return self._viewers

    # -- reads (panel side) -------------------------------------------

    def latest(self) -> tuple[bytes | None, int]:
        with self._cond:
            return self._frame, self._seq

    def ok(self) -> bool:
        """True while frames are actually arriving (fresh window)."""
        with self._cond:
            return (
                self._frame is not None
                and not self._failed
                and (self._clock() - self._last_frame_at) <= _FRESH_SECONDS
            )

    def failed(self) -> bool:
        with self._cond:
            return self._failed

    def available(self) -> bool:
        """Should the panel offer the stream right now?

        True when polling or not yet tried, and again once a
        failure's cooldown has passed (so the page re-offers
        the stream and a recovered Frigate returns). False
        while a fresh failure stands — the panel shows
        labelled stills.
        """
        with self._cond:
            if not self._failed:
                return True
            return (self._clock() - self._failed_at) >= self._retry_after

    # -- poll thread ----------------------------------------------------

    def _mark_failed(self, reason: str) -> None:
        with self._cond:
            already = self._failed
            self._failed = True
            self._failed_at = self._clock()
            # The last good frame is NOT wiped: a failed poll
            # is usually transient (Frigate restarting, one
            # bad answer), and the frame simply goes stale by
            # the freshness clock while the poller retries
            # below. ok() is False while failed, so the panel
            # still falls back to labelled stills.
            self._cond.notify_all()
        if not already:
            # The camera name is Frigate's own identifier, never
            # a credential; the reason carries no URL or secret.
            log.warning("live view through Frigate: %s", reason)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                jpeg = self._fetcher(
                    self._base_url, self._camera,
                    timeout=self._fetch_timeout)
            except Exception:
                # One bad poll is not a dead source: mark it
                # failed (the panel falls back to stills) and
                # keep polling — a recovered Frigate clears
                # the failure on the next good picture.
                if not self._stop.is_set():
                    self._mark_failed(
                        "Frigate's latest picture didn't answer")
            else:
                with self._cond:
                    self._frame = jpeg
                    self._seq += 1
                    self._last_frame_at = self._clock()
                    self._failed = False
                    self._cond.notify_all()
            if self._stop.wait(self._poll_seconds):
                break
