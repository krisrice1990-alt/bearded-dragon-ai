"""Decide which camera this add-on watches.

Three source modes (v1.12.0, review's source table) — the mode
is the choice, never a fallback:

* ``direct_rtsp`` — detection reads the RTSP stream. There is
  no Home Assistant camera to resolve; the resolver is never
  called in this mode.
* ``home_assistant_camera`` — the user typed one exact entity
  id (e.g. "camera.terrarium"). It is used exactly as given;
  nothing is looked up. A blank entity means "no camera
  configured" and detection waits.
* ``home_assistant_auto`` — auto-detect is its own mode, an
  explicit opt-in, NOT a blank entity field. At startup the
  add-on asks Home Assistant for its entity list once and keeps
  only the camera ids (HomeAssistantAPI.list_camera_entities):

  - exactly one camera -> watch it;
  - several cameras -> raise CameraChoiceRequired carrying the
    full candidate list: the panel must show the candidates and
    the owner must pick one (confirm_camera_entity), which is
    then persisted as camera_entity. The first sorted id is
    NEVER silently picked (the review's P2 — auto-selection
    can pick the wrong camera);
  - no cameras -> stop with a clear message. A camera that does not
    exist is never invented.
"""
from __future__ import annotations

import logging

from ha_api import HAError

log = logging.getLogger(__name__)

#: The two Home Assistant modes — the resolver only runs for these.
HA_MODES = ("home_assistant_camera", "home_assistant_auto")


class CameraResolveError(Exception):
    """Auto-detection could not produce a camera to watch."""


class CameraChoiceRequired(CameraResolveError):
    """More than one HA camera was found — the owner must pick one.

    Carries the sorted candidate list in ``.cameras``. Still a
    CameraResolveError, so callers that only catch the base class
    still stop instead of guessing.
    """

    def __init__(self, cameras: list[str]):
        self.cameras = sorted(cameras)
        super().__init__(
            "more than one camera found in Home Assistant "
            f"({', '.join(self.cameras)}). Pick one in the panel "
            "(Camera choice) — the first one is never chosen for you."
        )


def is_auto_camera(value) -> bool:
    """True only when a camera_entity value is the word "auto".

    Kept for callers that still read the entity field; the mode
    (home_assistant_auto) is what actually opts in to
    auto-detect. A blank value is NOT auto: it means no camera
    is configured.
    """
    return str(value or "").strip().lower() == "auto"


def confirm_camera_entity(candidates, choice: str) -> str:
    """Validate a panel camera choice against the candidates.

    Returns the chosen entity id. Raises CameraResolveError when
    the choice is not one of the candidates (or is not a camera
    id at all) — an unlisted camera is never adopted.
    """
    chosen = str(choice or "").strip()
    if not chosen.startswith("camera."):
        raise CameraResolveError(
            f"camera choice must be a Home Assistant camera entity "
            f"id like 'camera.terrarium', got {choice!r}")
    if chosen not in list(candidates or []):
        raise CameraResolveError(
            f"camera {chosen} is not one of the cameras Home "
            f"Assistant found ({', '.join(candidates or [])}). "
            "Pick one of those, or type a different entity id "
            "in the Camera entity setting.")
    return chosen


def resolve_camera_entity(config: dict, ha) -> str:
    """Return the camera entity id to watch for this run.

    `ha` is a HomeAssistantAPI (anything with list_camera_entities()).
    Dispatches on source_mode: home_assistant_auto looks the
    cameras up (one -> it, several -> CameraChoiceRequired,
    none -> CameraResolveError); home_assistant_camera returns
    the configured entity untouched (blank -> CameraResolveError,
    "auto" -> CameraResolveError, it belongs to auto mode);
    direct_rtsp raises — there is no HA camera to resolve there,
    and the caller (main()) never asks in that mode.
    A config with no source_mode recorded falls back to the
    entity: "auto" means auto mode, an entity id means camera
    mode — the behaviour from before modes existed.
    """
    mode = str(config.get("source_mode") or "").strip().lower()
    configured = str(config.get("camera_entity") or "").strip()
    if not mode:
        mode = ("home_assistant_auto" if is_auto_camera(configured)
                else "home_assistant_camera")
    if mode == "direct_rtsp":
        raise CameraResolveError(
            "no Home Assistant camera to resolve in direct_rtsp "
            "mode — detection reads the RTSP stream, not Home "
            "Assistant")
    if mode == "home_assistant_auto":
        return _auto_detect(ha)
    if not configured:
        raise CameraResolveError(
            "no camera entity configured. Type the camera entity "
            "id in the Camera entity setting, or switch source_mode "
            "to home_assistant_auto to detect the camera "
            "automatically, then start the add-on again."
        )
    if is_auto_camera(configured):
        raise CameraResolveError(
            'camera_entity "auto" needs source_mode '
            "home_assistant_auto — this mode watches one exact "
            "camera, so type its entity id instead."
        )
    return configured


def _auto_detect(ha) -> str:
    """One lookup; one camera wins, several need the owner."""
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
        return cameras[0]
    # Several cameras: NEVER silently pick the first sorted id.
    # The owner must confirm one (CameraChoiceRequired carries
    # the candidates for the panel to show).
    log.warning(
        "camera auto-detect: found %d cameras (%s); waiting for "
        "the owner to pick one — none was chosen automatically.",
        len(cameras), ", ".join(sorted(cameras)),
    )
    raise CameraChoiceRequired(sorted(cameras))
