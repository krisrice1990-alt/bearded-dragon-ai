"""Talk to Home Assistant through the Supervisor-proxied Core API.

Uses only documented endpoints:
  GET  /core/api/states/<entity_id>          entity state (camera status)
  GET  /core/api/states                      entity list — startup camera
                                             auto-detect only; the list is
                                             filtered immediately and only
                                             camera.* entity ids are kept
  GET  /core/api/camera_proxy/<entity_id>    one JPEG frame, no stream needed
                                             (v1.12.0: HA mode only — see
                                             below; never used in RTSP mode)
  GET  /core/api/camera_proxy_stream/<entity_id>
                                             the camera's MJPEG stream
                                             (v1.8.0: opened ONLY by
                                             app/hastream.py for the
                                             panel's live view, through
                                             the pinned method below;
                                             v1.12.0: HA mode only)
  POST /core/api/services/<domain>/<svc>     service calls (notify ONLY)
  GET  /services/mqtt                        MQTT broker credentials (optional)

v1.12.0 (explicit inference-source choice): frames come from
ONE source, chosen by the source_mode option. In
direct_rtsp mode (the default) frames and audio come straight
from the camera's RTSP stream (app/rtsp_source.py) and the
fetch_snapshot / open_camera_stream methods below are NEVER
called. In home_assistant_camera mode they ARE the frame
chain (app/main.py + app/hastream.py): one held-open MJPEG
stream, then camera_proxy snapshots, with the v1.10.3 Tapo
rules (no retry on 5xx, other cameras only on 404). Home
Assistant is otherwise used for entity state, the camera
list, MQTT credentials, and notify — nothing else.

Authentication is the Supervisor token injected as SUPERVISOR_TOKEN. Nothing
is hard-coded: no tokens, passwords or URLs live in this file.

SAFETY: call_service() refuses every service domain except "notify". This
add-on must never be able to touch heaters, lights, UVB lamps, plugs,
thermostats or any other control domain, and there is a unit test that
enforces this (tests/test_security_surface.py).
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
import urllib.error
import urllib.parse
import urllib.request

SUPERVISOR_BASE = "http://supervisor"

#: The ONLY Home Assistant service domain this add-on may ever call.
#: Everything else raises ForbiddenServiceCall.
ALLOWED_SERVICE_DOMAINS = ("notify",)


class HAError(Exception):
    """Base class for Home Assistant communication errors."""


class CameraUnavailable(HAError):
    """The camera entity does not exist or Home Assistant reports a problem."""


class CameraError(HAError):
    """Transport-level failure while talking to Home Assistant / the camera."""


class ForbiddenServiceCall(HAError):
    """Blocked attempt to call a service outside the allow-list."""


class HomeAssistantAPI:
    def __init__(self, token: str | None = None,
                 base: str = SUPERVISOR_BASE, timeout: int = 15):
        self.base = base.rstrip("/")
        self.timeout = timeout
        if token is None:
            token = os.environ.get("SUPERVISOR_TOKEN", "")
        self.token = token

    # -- low level ------------------------------------------------------
    def _request(self, method: str, path: str, payload: dict | None = None,
                 timeout: float | None = None):
        """Returns (status_code, body_bytes). Raises HAError on transport failure."""
        url = self.base + path
        data = json.dumps(payload).encode("utf-8") if payload is not None else None
        req = urllib.request.Request(url, data=data, method=method)
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        try:
            with urllib.request.urlopen(
                    req, timeout=self.timeout if timeout is None else timeout) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read()
            except Exception:
                body = b""
            return exc.code, body
        except Exception as exc:  # URLError, timeout, connection reset, ...
            raise CameraError(f"request to {path} failed: {exc}") from exc

    # -- camera ---------------------------------------------------------
    def get_state(self, entity_id: str) -> dict | None:
        """Return the entity's state dict, or None if Home Assistant has none."""
        status, body = self._request("GET", f"/core/api/states/{entity_id}")
        if status == 404:
            return None
        if status != 200:
            raise CameraError(f"states API returned HTTP {status}")
        try:
            return json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise CameraError(f"states API returned invalid JSON: {exc}") from exc

    def presence_history(self, entity_id: str, class_name: str,
                         *, hours: int = 24) -> list[dict]:
        """Return durable recorder transitions for one MQTT presence entity.

        The sidebar must not invent a history from its process lifetime.  Core's
        recorder is the authority: it survives detector/app restarts and only
        changes when the binary sensor itself changes state.
        """
        entity = str(entity_id or "").strip()
        if (not entity.startswith("binary_sensor.") or
                any(ch in entity for ch in "/?#@\\") or ".." in entity):
            raise CameraError("presence history needs a plain binary_sensor id")
        since = datetime.now(timezone.utc) - timedelta(
            hours=max(1, min(168, int(hours))))
        stamp = since.isoformat(timespec="seconds").replace("+00:00", "Z")
        query = urllib.parse.urlencode({"filter_entity_id": entity})
        status, body = self._request(
            "GET", f"/core/api/history/period/{stamp}?{query}", timeout=8.0)
        if status != 200:
            raise CameraError(f"recorder history returned HTTP {status}")
        try:
            groups = json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise CameraError(f"recorder history returned invalid JSON: {exc}") from exc
        states = groups[0] if isinstance(groups, list) and groups else []
        rows = []
        previous = None
        for item in states if isinstance(states, list) else []:
            if not isinstance(item, dict):
                continue
            changed = item.get("last_changed") or item.get("last_updated")
            state = str(item.get("state") or "").lower()
            if not changed or state not in ("on", "off"):
                continue
            present = state == "on"
            # MQTT discovery re-announces the retained ON/OFF state after an
            # add-on restart.  That is not a new presence transition, so
            # collapse adjacent duplicate states after ignoring temporary
            # unavailable/unknown recorder rows.
            if previous is None or present != previous:
                rows.append({"at": str(changed), "class": str(class_name),
                             "present": present})
            previous = present
        return rows

    def list_camera_entities(self) -> list[str]:
        """Return the sorted entity ids of every camera in Home Assistant.

        Used once at startup when camera_entity is blank ("auto"). The
        full states list is filtered here: only camera.* entity ids are
        returned; nothing else in the list is read or stored.
        """
        status, body = self._request("GET", "/core/api/states")
        if status != 200:
            raise CameraError(f"states API returned HTTP {status}")
        try:
            states = json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise CameraError(f"states API returned invalid JSON: {exc}") from exc
        if not isinstance(states, list):
            raise CameraError("states API returned an unexpected payload")
        cameras = {
            str(item.get("entity_id"))
            for item in states
            if isinstance(item, dict)
            and str(item.get("entity_id", "")).startswith("camera.")
        }
        return sorted(cameras)

    def fetch_snapshot(self, entity_id: str, _sleep=None) -> bytes:
        """Fetch one JPEG frame via camera_proxy. No stream is opened.

        HA mode only (v1.12.0) — never called in direct_rtsp mode.
        No retry on a 5xx (v1.10.3 — the v1.9.3 retry is gone):
        under the saturation the owner's Tapo camera actually
        has, a retry only opens another doomed session into a
        camera that allows 2 concurrent streams — the retry
        itself is part of the load that keeps the camera full.
        A 5xx fails at once and the worker's cycle backoff
        spaces the next attempt instead. A 404 stays
        immediate: a missing entity does not appear in two
        seconds — and it is reported plainly as "camera not
        found in Home Assistant" (v1.12.0), never as a generic
        failure. `_sleep` is kept for the test interface; it
        is no longer called.
        """
        status, body = self._request("GET", f"/core/api/camera_proxy/{entity_id}")
        if status == 404:
            raise CameraUnavailable(
                f"camera not found in Home Assistant: {entity_id} "
                "(HTTP 404). Check camera_entity in the add-on "
                "configuration."
            )
        if status != 200:
            raise CameraError(
                f"camera_proxy for {entity_id} returned HTTP {status}"
            )
        if len(body) < 100 or not body.startswith(b"\xff\xd8"):
            raise CameraError(
                f"camera_proxy for {entity_id} did not return a JPEG image"
            )
        return body

    def take_blink_snapshot(self, entity_id: str) -> None:
        """Ask Blink Live for a fresh thumbnail for one configured camera."""
        entity = str(entity_id or "").strip()
        if not entity.startswith("camera.") or any(ch in entity for ch in "/?#@\\"):
            raise CameraError("Blink snapshot needs a plain camera entity id")
        # Blink Live does not merely acknowledge this service: it waits for
        # the camera command and commits the newly captured JPEG into its
        # cache before it returns.  Its own documented upper bound is 120 s.
        # A two-second client timeout turns one valid capture into a pile of
        # overlapping requests and makes a still dragon look like a stale
        # image, so give this one camera-scoped operation its real budget.
        status, body = self._request(
            "POST", "/core/api/services/blink_live/take_snapshot",
            payload={"entity_id": entity}, timeout=125.0)
        if status not in (200, 201):
            detail = ""
            try:
                message = json.loads(body).get("message", "")
                if isinstance(message, str):
                    detail = ": " + message[:240]
            except (ValueError, AttributeError):
                pass
            raise CameraError(f"blink_live.take_snapshot returned HTTP {status}{detail}")

    def capture_blink_snapshot(self, entity_id: str) -> bytes:
        """Issue one camera command and read its committed image through the local API."""
        state = self.get_state(entity_id)
        if not state or state.get("state") in ("unavailable", "unknown"):
            raise CameraUnavailable(f"Blink camera is not ready: {entity_id}")
        self.take_blink_snapshot(entity_id)
        state = self.get_state(entity_id)
        url = (state or {}).get("attributes", {}).get("snapshot_url", "")
        parts = urllib.parse.urlsplit(url) if isinstance(url, str) else None
        if parts and parts.path.startswith("/api/blink_live/snapshot/"):
            # Resolve the integration's camera-scoped path through Supervisor.
            # Its advertised hostname may be external or a placeholder.
            path = "/core" + parts.path + ("?" + parts.query if parts.query else "")
            try:
                status, body = self._request("GET", path)
            except HAError as error:
                raise CameraError("Blink snapshot JPEG endpoint transport failed") from error
            if status == 200 and len(body) >= 100 and body.startswith(b"\xff\xd8"):
                return body
            if status not in (404, 503):
                raise CameraError(f"Blink snapshot JPEG endpoint returned HTTP {status}")
        # Older Blink Live versions expose only camera_proxy.
        return self.fetch_snapshot(entity_id)

    def open_camera_stream(self, entity_id: str):
        """Open the camera's MJPEG stream via camera_proxy_stream.

        HA mode only (v1.12.0) — never called in direct_rtsp mode.
        Returns the live response object (status 200): the caller
        reads JPEG frames from it incrementally and MUST close it.
        This is the pinned stream path — the entity id is validated
        to a plain camera.* id with no path characters, so nothing
        but the one documented stream endpoint for that one camera
        can ever be requested through here. Same Supervisor base
        and token as every other call in this module; no new host,
        no new credential. Used only by app/hastream.py (the
        panel's viewer-gated live view + detection's held stream);
        detection never streams anywhere else.
        """
        entity = str(entity_id or "").strip()
        if not entity.startswith("camera.") or any(
                ch in entity for ch in "/?#@\\") or ".." in entity \
                or any(ch.isspace() for ch in entity):
            raise CameraError(
                f"camera stream needs a plain camera entity id, "
                f"got {entity_id!r}")
        path = f"/core/api/camera_proxy_stream/{entity}"
        req = urllib.request.Request(self.base + path, method="GET")
        if self.token:
            req.add_header("Authorization", "Bearer " + self.token)
        try:
            resp = urllib.request.urlopen(req, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            try:
                exc.read()
            except Exception:
                pass
            if exc.code == 404:
                raise CameraUnavailable(
                    f"camera not found in Home Assistant: {entity} "
                    "(HTTP 404). Check camera_entity in the add-on "
                    "configuration."
                ) from exc
            raise CameraError(
                f"camera_proxy_stream for {entity} returned "
                f"HTTP {exc.code}") from exc
        except Exception as exc:  # URLError, timeout, reset, ...
            raise CameraError(
                f"camera stream request for {entity} failed: {exc}"
            ) from exc
        if getattr(resp, "status", 200) != 200:
            status = resp.status
            try:
                resp.close()
            except Exception:
                pass
            raise CameraError(
                f"camera_proxy_stream for {entity} returned HTTP {status}")
        return resp

    # -- services (notify only) ------------------------------------------
    def call_service(self, domain: str, service: str, data: dict | None = None) -> None:
        """Call a Home Assistant service. Only the 'notify' domain is allowed."""
        if domain not in ALLOWED_SERVICE_DOMAINS:
            raise ForbiddenServiceCall(
                f"refusing to call service domain {domain!r}: this add-on may "
                f"only call {ALLOWED_SERVICE_DOMAINS}. It must never control "
                "heaters, lights, plugs or thermostats."
            )
        status, _body = self._request(
            "POST", f"/core/api/services/{domain}/{service}", payload=data or {}
        )
        if status not in (200, 201):
            raise HAError(f"service {domain}.{service} returned HTTP {status}")

    def notify(self, notify_service: str, title: str, message: str) -> None:
        """Send a notification via e.g. 'notify.mobile_app_phone'."""
        if "." not in notify_service:
            raise HAError(f"invalid notify service {notify_service!r}")
        domain, service = notify_service.split(".", 1)
        self.call_service(domain, service, {"title": title, "message": message})

    # -- supervisor services ---------------------------------------------
    def get_mqtt_service(self) -> dict | None:
        """Return MQTT broker credentials from the Supervisor, if configured."""
        status, body = self._request("GET", "/services/mqtt")
        if status == 404:
            return None
        if status != 200:
            raise HAError(f"supervisor MQTT service lookup returned HTTP {status}")
        try:
            info = json.loads(body.decode("utf-8"))
        except ValueError as exc:
            raise HAError(f"invalid MQTT service JSON: {exc}") from exc
        if not info.get("host"):
            return None
        return info
