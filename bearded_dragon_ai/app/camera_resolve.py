"""Decide which camera this add-on watches.

Two source modes (v1.12.2 — auto-detect was removed):
the owner finds the camera themselves, there is no
auto-detection anywhere.

* ``direct_rtsp`` — detection reads the RTSP stream. There is
  no Home Assistant camera to resolve; the resolver is never
  called in this mode.
* ``home_assistant_camera`` — the owner typed one exact entity
  id (e.g. "camera.terrarium"). It is used exactly as given;
  nothing is looked up. A blank entity means "no camera
  configured" and detection waits.

A config still set to the removed ``home_assistant_auto``
mode is NEVER silently resolved or switched: the resolver
raises CameraResolveError with the plain removal message,
and the worker waits (see app/main.py) so the panel can
say so. The owner then picks the camera themselves — the
RTSP URL or the entity id — in Settings.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)

#: The plain message for a stale auto config, used word-for-
#: word by the resolver, the worker, and the panel help text
#: — the owner reads the same sentence everywhere.
AUTO_REMOVED_MESSAGE = (
    "Auto-detect was removed — find the camera yourself: "
    "paste the RTSP URL in Settings (Camera & scanning) for "
    "Direct RTSP, or type the camera entity id for Home "
    "Assistant camera. Detection is waiting until you pick one."
)

#: The plain message for Home Assistant camera mode with no
#: entity typed yet — the worker's camera_status and the
#: panel's plain-status sets share this exact string.
NO_CAMERA_MESSAGE = (
    "No camera chosen yet — type the entity id "
    "in Settings (Camera & scanning)")



class CameraResolveError(Exception):
    """A camera could not be decided — detection waits."""


def resolve_camera_entity(config: dict, ha) -> str:
    """Return the camera entity id to watch for this run.

    `ha` is kept in the signature for callers that pass
    their HomeAssistantAPI, but it is never used: nothing
    is looked up any more. Dispatches on source_mode:
    home_assistant_camera returns the configured entity
    untouched (blank -> CameraResolveError, "auto" ->
    CameraResolveError — auto-detect was removed);
    direct_rtsp raises — there is no HA camera to resolve
    there, and the caller (main()) never asks in that mode.
    home_assistant_auto raises the plain removal message.
    A config with no source_mode recorded falls back to the
    entity: an entity id means camera mode, blank means no
    camera configured.
    """
    mode = str(config.get("source_mode") or "").strip().lower()
    configured = str(config.get("camera_entity") or "").strip()
    if not mode:
        mode = "home_assistant_camera"
    if mode == "home_assistant_auto":
        raise CameraResolveError(AUTO_REMOVED_MESSAGE)
    if mode == "direct_rtsp":
        raise CameraResolveError(
            "no Home Assistant camera to resolve in direct_rtsp "
            "mode — detection reads the RTSP stream, not Home "
            "Assistant")
    if not configured:
        raise CameraResolveError(
            "no camera entity configured. Type the camera entity "
            "id in the Camera entity setting, then start the "
            "add-on again."
        )
    if configured.lower() == "auto":
        raise CameraResolveError(AUTO_REMOVED_MESSAGE)
    return configured
