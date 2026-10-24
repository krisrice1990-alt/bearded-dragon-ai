"""Decide which camera this add-on watches.

Two ways, chosen by the camera_entity option:

* Explicit — the user typed an entity id (e.g. "camera.terrarium").
  It is used exactly as given; nothing is looked up.
* Auto — the option is blank or "auto". At startup the add-on asks
  Home Assistant for its entity list once and keeps only the camera
  ids (HomeAssistantAPI.list_camera_entities):

  - exactly one camera -> watch it;
  - several cameras -> watch the first in sorted order, and log the
    full list plus how to override the choice;
  - no cameras -> stop with a clear message. A camera that does not
    exist is never invented.
"""
from __future__ import annotations

import logging

from ha_api import HAError

log = logging.getLogger(__name__)


class CameraResolveError(Exception):
    """Auto-detection could not produce a camera to watch."""


def is_auto_camera(value) -> bool:
    """True when a camera_entity value means 'detect it automatically'."""
    return str(value or "").strip().lower() in ("", "auto")


def resolve_camera_entity(config: dict, ha) -> str:
    """Return the camera entity id to watch for this run.

    `ha` is a HomeAssistantAPI (anything with list_camera_entities()).
    Raises CameraResolveError when auto-detection cannot produce one.
    """
    configured = str(config.get("camera_entity") or "").strip()
    if not is_auto_camera(configured):
        return configured
    try:
        cameras = ha.list_camera_entities()
    except HAError as exc:
        raise CameraResolveError(
            f"could not ask Home Assistant which cameras it has: {exc}. "
            "Check that Home Assistant is running, or type the camera "
            "entity id in the Camera entity setting instead."
        ) from exc
    if not cameras:
        raise CameraResolveError(
            "no camera found in Home Assistant. Add a camera to Home "
            "Assistant first, or type its entity id in the Camera entity "
            "setting, then start the add-on again."
        )
    if len(cameras) == 1:
        log.info(
            "camera auto-detect: watching the only camera in Home "
            "Assistant: %s",
            cameras[0],
        )
    else:
        log.warning(
            "camera auto-detect: found %d cameras (%s); watching %s. "
            "To choose a different one, type its entity id in the "
            "Camera entity setting.",
            len(cameras), ", ".join(cameras), cameras[0],
        )
    return cameras[0]
