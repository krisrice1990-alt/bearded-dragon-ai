"""Frigate frame source (v1.9.5).

Frigate already holds one RTSP stream open for the camera it
watches, and serves the newest frame from it at
``GET {base}/api/{camera}/latest.jpg`` — no new connection to
the camera at all. That is exactly what the owner's Tapo C200
needs: the camera allows only 2 concurrent streams, and every
Home Assistant snapshot opens another stream session, so the
proxy 500s once the slots are taken. A Frigate frame costs the
camera nothing — that is why it is the FIRST frame source
when frigate_camera is configured, ahead of the held-open
stream and the camera_proxy snapshot (app/main.py
Worker._fetch_frame). A blank frigate_url means the Home
Assistant add-on default, app/config.py. A bad answer is an
error, never a faked frame: non-200, a transport failure, or
bytes that are not a JPEG all raise FrigateError and the cycle
counts as a camera failure, exactly like a failed snapshot.

No authentication: Frigate's API serves latest.jpg without a
login on the local network by design, and this module talks to
no host but the configured Frigate base URL. No credentials
are ever read, logged, or sent.
"""
from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request

#: Frigate's address when it runs as the Home Assistant add-on
#: (the container's internal hostname on the add-on network).
#: Used when frigate_camera is set but frigate_url is blank.
DEFAULT_BASE_URL = "http://ccab4aaf-frigate:5000"


class FrigateError(Exception):
    """Frigate did not return a usable frame."""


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
        raise FrigateError(
            f"Frigate latest.jpg for {name!r} returned HTTP {exc.code}"
        ) from exc
    except Exception as exc:  # URLError, timeout, connection reset, ...
        raise FrigateError(
            f"Frigate request for {name!r} failed: {exc}") from exc
    if status != 200:
        raise FrigateError(
            f"Frigate latest.jpg for {name!r} returned HTTP {status}")
    if len(body) < 100 or not body.startswith(b"\xff\xd8"):
        raise FrigateError(
            f"Frigate latest.jpg for {name!r} did not return a JPEG image")
    return body
