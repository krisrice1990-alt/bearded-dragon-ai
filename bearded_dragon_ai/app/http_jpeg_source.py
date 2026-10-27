"""Simple HTTP-JPEG camera source (v1.12.18 feature).

One bounded HTTP request per scan cycle to a configured JPEG URL
(go2rtc's ``frame.jpeg`` endpoint for the pet: it already owns the
camera's RTSP connection, so this add-on needs no second ffmpeg
reader and no extra stream slot on the camera).

Design rules, matching the feature request exactly:
- The URL is a normal readable ``snapshot_url`` text field. It is
  shown exactly in Settings / diagnostics / the full report —
  ordinary URLs are NEVER masked. Only a credential *inside* a
  URL (``http://user:pass@host/...``) is redacted, and only in
  routine log / error output (``redact_url_credentials``).
- One request per fetch, bounded timeout, bounded body size.
- HTTP 200 + structurally valid JPEG bytes (SOI ``FF D8 FF`` …
  EOI ``FF D9``) before any inference. Anything else is an
  error: the camera is reported unavailable and no false
  absence is published (the Worker treats it like any other
  fetch failure — see app/main.py).
- Hash + last-change tracking live here so the Worker can
  tell a frozen feed (reachable, but the identical image past
  the stale threshold) from fresh evidence.
- NO fallback: this module never touches RTSP or Home
  Assistant. The Worker dispatches on source_mode and only
  this source runs in http_jpeg mode.
"""
from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime

#: The default snapshot_url: blank (v1.12.55). No camera
#: address ships with the add-on — the user pastes their own
#: JPEG URL (e.g. a go2rtc frame endpoint) in Settings. This
#: constant is kept only so existing imports keep working;
#: nothing falls back to it as a source (a blank URL is an
#: error in HttpJpegSource.fetch / validate_config).
DEFAULT_SNAPSHOT_URL = ""

#: Bounded body: a JPEG frame from go2rtc is far below this;
#: anything larger is not a single frame and is rejected rather
#: than buffered unboundedly on a 2-core, 8 GB box.
MAX_JPEG_BYTES = 10 * 1024 * 1024


class HttpJpegError(Exception):
    """A fetch that must not be treated as a frame."""


def redact_url_credentials(url: str) -> str:
    """Redact ONLY a userinfo credential inside a URL.

    Ordinary URLs (no ``user:pass@``) are returned byte-for-byte
    unchanged — in particular the pet's go2rtc URL is never hidden.
    A URL that deliberately carries credentials keeps its scheme,
    host, port, path and query, with the userinfo replaced by
    ``***``. This is for log / error output only; Settings,
    diagnostics and the full report show the configured URL
    exactly (see Worker.source_label, which redacts only when
    credentials are actually present).
    """
    try:
        parts = urllib.parse.urlparse(str(url))
    except Exception:
        return str(url)
    if not parts.username and not parts.password:
        return str(url)
    netloc = parts.hostname or ""
    if parts.port:
        netloc += f":{parts.port}"
    rebuilt = parts._replace(netloc=f"***@{netloc}")
    return urllib.parse.urlunparse(rebuilt)


def is_http_jpeg_url(url) -> bool:
    """True for a usable http:// or https:// URL (host required)."""
    if url is None:
        return False
    text = str(url).strip()
    if not text:
        return False
    try:
        parts = urllib.parse.urlparse(text)
    except Exception:
        return False
    return parts.scheme in ("http", "https") and bool(parts.hostname)


def is_valid_jpeg(data) -> bool:
    """Structural JPEG check: non-empty, SOI … EOI.

    This is the gate before inference (the Worker's JPEG decode
    in ``_frame_array`` is the second gate for deeper corruption).
    """
    if not isinstance(data, (bytes, bytearray)) or len(data) < 4:
        return False
    body = bytes(data)
    return body.startswith(b"\xff\xd8\xff") and body.rstrip().endswith(b"\xff\xd9")


def _default_fetcher(url: str, timeout: float):
    """One bounded GET; returns (status, body). Raises on failure."""
    req = urllib.request.Request(url, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            body = resp.read(MAX_JPEG_BYTES + 1)
    except urllib.error.HTTPError as exc:
        # HTTPError still carries the status: surface it as a
        # status, not a transport failure, so the caller can
        # report "returned HTTP 500" plainly.
        return exc.code, b""
    if len(body) > MAX_JPEG_BYTES:
        raise HttpJpegError(
            f"HTTP-JPEG frame exceeds {MAX_JPEG_BYTES} bytes")
    return status, body


class HttpJpegSource:
    """Poll one HTTP/HTTPS JPEG URL, one request per fetch.

    ``fetcher`` is injectable for tests: ``fetcher(url, timeout)``
    returns ``(status, body)`` or raises. Production uses
    ``_default_fetcher`` (urllib, bounded timeout + body).
    ``clock`` is injectable (time.monotonic) for frozen tests.
    """

    def __init__(self, url: str, timeout: float = 5.0,
                 fetcher=None, clock=None):
        self.url = str(url or "").strip()
        self.timeout = float(timeout)
        self._fetcher = fetcher or _default_fetcher
        self._clock = clock or time.monotonic
        self.last_success_at: str | None = None
        self.last_error: str | None = None
        self.last_hash: str | None = None
        self.last_change_mono: float | None = None
        self.fetch_count = 0

    def fetch(self) -> bytes:
        """Fetch one frame. Raises HttpJpegError on any bad fetch.

        On success the hash / last-change trackers update; on
        failure ``last_error`` records the (credential-redacted)
        reason and the exception propagates — the caller reports
        the camera unavailable and publishes nothing.
        """
        if not is_http_jpeg_url(self.url):
            raise HttpJpegError(
                "snapshot_url must be an http:// or https:// URL, "
                f"got {redact_url_credentials(self.url)!r}")
        self.fetch_count += 1
        shown = redact_url_credentials(self.url)
        try:
            status, body = self._fetcher(self.url, self.timeout)
        except HttpJpegError:
            raise
        except Exception as exc:
            self.last_error = (
                f"HTTP-JPEG source {shown} request failed: {exc}")
            raise HttpJpegError(self.last_error) from exc
        if status != 200:
            self.last_error = (
                f"HTTP-JPEG source {shown} returned HTTP {status}")
            raise HttpJpegError(self.last_error)
        if not is_valid_jpeg(body):
            self.last_error = (
                f"HTTP-JPEG source {shown} did not return a valid "
                "JPEG image")
            raise HttpJpegError(self.last_error)
        import hashlib

        digest = hashlib.sha256(body).hexdigest()
        now_mono = self._clock()
        if digest != self.last_hash:
            self.last_hash = digest
            self.last_change_mono = now_mono
        self.last_success_at = datetime.now().astimezone().isoformat()
        self.last_error = None
        return bytes(body)

    def frame_age_seconds(self) -> float | None:
        """Seconds since the last successful frame, or None."""
        if self.last_success_at is None:
            return None
        try:
            when = datetime.fromisoformat(self.last_success_at)
            return max(0.0, (datetime.now().astimezone() - when).total_seconds())
        except Exception:
            return None

    def is_frozen(self, threshold_seconds: float) -> bool:
        """True when the image has been unchanged past threshold.

        ``threshold_seconds <= 0`` disables the frozen check
        (never frozen). No successful frame yet is not frozen —
        that is 'no frame', a different state.
        """
        if threshold_seconds is None or float(threshold_seconds) <= 0:
            return False
        if self.last_hash is None or self.last_change_mono is None:
            return False
        return (self._clock() - self.last_change_mono) >= float(threshold_seconds)
