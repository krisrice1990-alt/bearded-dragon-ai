"""Automatic GPU check, run at startup inside the container.

This replaces the manual step the owner used to be asked for:
run ``ls -l /dev/dri`` and ``lspci -k`` in the HA Terminal and
send the output back. Nobody should have to do that, and for
the case that matters (a host that DOES have a GPU, e.g. the
owner's R7 240) nobody has to: the container can see exactly
what it needs to know, by itself, at startup.

What this check proves, from inside the container, with no
host access, no terminal, and no user-sent output:

* every render node visible to this container
  (``/dev/dri/renderD*``, in numeric order, never assuming
  renderD128), plus card* entries listed for information only;
* whether this ffmpeg lists vaapi among its hwaccels;
* the VA-API driver name and whether an H.264 decode profile
  is present, when ``vainfo`` is available. ``vainfo`` is
  added to the image by this change (see Dockerfile): without
  it the driver/H.264 fields are honestly "unknown", never
  guessed. As a fallback, a Mesa VA driver file on disk
  (``*_drv_video.so``) is reported as the driver hint.
* the plain-word verdict the panel and diagnostics show.

What it deliberately cannot prove, and why (honest limit,
see docs/GPU_DECODE.md):

* the host PCI model name (e.g. "R7 240") and which kernel
  driver the host bound to it (e.g. amdgpu). That is what
  ``lspci -k`` on the host showed. Inside a container there
  is no host ``/sys/bus/pci``, no ``lspci`` binary, and no
  host /proc — and getting them would need privileged /
  host_pid / a host /sys mapping, which this add-on refuses
  to use. The VA-API driver name (e.g. radeonsi) is the
  in-container proxy: it proves the Mesa backend that will
  actually decode, which is the part decode depends on.
  It does not prove the marketing name of the card.

Install-time limit, stated plainly (this check cannot fix
it from inside, because it never gets to run):

* The GPU build's manifest declares
  ``devices: [/dev/dri:/dev/dri]``. Supervisor passes that
  to Docker as a device mapping. If the host has no
  ``/dev/dri`` at all, Docker refuses to create the
  container — "error gathering device information while
  adding custom device "/dev/dri": no such file or
  directory" — so the add-on never starts and this check
  never runs. That is a Docker/Supervisor fact, not an
  app bug, and no in-app code can work around it.
* What the check DOES make automatic, for every host where
  the container starts (including a host with /dev/dri but
  no usable render node, a node but no VA-API, or a node
  whose H.264 profile is missing): CPU fallback with a
  plain-word panel message, no loop, no feed blackout, no
  wasted VA-API attempt, and no manual terminal step.
* The only fully-automatic route for a host with NO GPU
  at all is: do not install the GPU build — install the
  CPU build, which has no devices mapping and always
  starts. The store description for the GPU build must
  say that in plain words (no terminal command in it).
  Two Supervisor mechanisms that LOOK like they could
  make the mapping optional are UNVERIFIED for DRI and
  are NOT relied on here: ``video: true`` ("all video
  devices" — the docs do not say whether that covers
  /dev/dri/renderD* or only /dev/video*) and a user-picked
  ``device(...)`` options dropdown (documented for
  serial/TTY devices; DRI/subsystem=drm coverage is
  unproven). Either is a candidate for a real-Supervisor
  verification test, not a claim in this change.

This module never raises, never logs a URL, and never
touches the network, the camera, or Home Assistant.
"""
from __future__ import annotations

import glob
import os
import subprocess

#: Plain-word verdicts. The panel shows ``message`` verbatim;
#: diagnostics carry the whole dict. Keep the wording stable:
#: tests and the panel both assert on these strings.
GPU_FOUND_MESSAGE = (
    "GPU found: {node}, driver {driver}, H.264 VA-API {h264} "
    "— decoding on the GPU"
)
GPU_NOT_FOUND_MESSAGE = (
    "GPU build installed but no GPU found — running on CPU, "
    "you can switch to the CPU build"
)
GPU_FOUND_NO_H264_MESSAGE = (
    "GPU found: {node}, driver {driver}, but no H.264 VA-API "
    "profile — running on CPU"
)
GPU_DISABLED_MESSAGE = "GPU decode off — running on CPU"


def _driver_hint_from_disk() -> str | None:
    """A Mesa VA driver file on disk, e.g. radeonsi, or None.

    Only a hint, used when vainfo is absent: the file proves
    a driver backend is installed, not that this render node
    can use it. The vainfo result, when available, wins.
    """
    for pattern in ("/usr/lib/*/dri/*_drv_video.so",
                    "/usr/lib/dri/*_drv_video.so"):
        for path in sorted(glob.glob(pattern)):
            base = os.path.basename(path)
            if base.endswith("_drv_video.so"):
                return base[: -len("_drv_video.so")]
    return None


def check_gpu(dri_dir: str = "/dev/dri", ffmpeg: str = "ffmpeg",
              vainfo: str = "vainfo") -> dict:
    """Run the automatic GPU check. Returns a plain dict.

    Keys: ``nodes`` (render nodes, [] when none),
    ``card_nodes`` (card* entries, information only),
    ``node`` (first render node or None), ``driver``
    (vainfo driver, disk hint, or None), ``h264_capable``
    (True/False/None=unknown), ``ffmpeg_vaapi`` (bool),
    ``usable`` (True only when a node + ffmpeg vaapi +
    H.264 not disproven), ``status`` (one of
    "gpu" / "no_gpu" / "gpu_no_h264" / "unknown"),
    ``message`` (plain words for the panel).
    """
    try:
        names = os.listdir(dri_dir)
    except Exception:
        names = []
    nodes = sorted(
        (os.path.join(dri_dir, n) for n in names
         if n.startswith("renderD") and n[len("renderD"):].isdigit()),
        key=lambda p: int(p.rsplit("renderD", 1)[1]),
    )
    cards = sorted(os.path.join(dri_dir, n) for n in names
                   if n.startswith("card"))
    if not nodes:
        return {
            "nodes": [], "card_nodes": cards, "node": None,
            "driver": None, "h264_capable": None,
            "ffmpeg_vaapi": False, "usable": False,
            "status": "no_gpu", "message": GPU_NOT_FOUND_MESSAGE,
        }
    node = nodes[0]
    ffmpeg_vaapi = False
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-hwaccels"],
            capture_output=True, text=True, timeout=10)
        ffmpeg_vaapi = "vaapi" in (proc.stdout + proc.stderr).lower()
    except Exception:
        ffmpeg_vaapi = False
    driver = None
    h264 = None
    try:
        proc = subprocess.run(
            [vainfo, "--display", "drm", "--device", node],
            capture_output=True, text=True, timeout=10)
        text = proc.stdout + proc.stderr
        for line in text.splitlines():
            low = line.lower()
            if "radeonsi" in low:
                driver = "radeonsi"
                break
            if "libva driver" in low or "driver version" in low:
                driver = line.strip() or None
                break
        if "VAProfileH264" in text:
            h264 = True
        elif "VAProfile" in text:
            h264 = False
    except Exception:
        driver = None
        h264 = None
    if driver is None:
        driver = _driver_hint_from_disk()
    if not ffmpeg_vaapi or h264 is False:
        status = "gpu_no_h264" if h264 is False else "no_gpu"
        message = (GPU_FOUND_NO_H264_MESSAGE.format(
            node=node, driver=driver or "unknown")
            if h264 is False else GPU_NOT_FOUND_MESSAGE)
        return {
            "nodes": nodes, "card_nodes": cards, "node": node,
            "driver": driver, "h264_capable": h264,
            "ffmpeg_vaapi": ffmpeg_vaapi, "usable": False,
            "status": status, "message": message,
        }
    return {
        "nodes": nodes, "card_nodes": cards, "node": node,
        "driver": driver, "h264_capable": h264,
        "ffmpeg_vaapi": ffmpeg_vaapi, "usable": True,
        "status": "gpu",
        "message": GPU_FOUND_MESSAGE.format(
            node=node, driver=driver or "unknown",
            h264="yes" if h264 is True else "unknown"),
    }


def gpu_message(check: dict | None, use_vaapi: bool,
                hwaccel: str, fallback: bool = False,
                codec_gate_cpu: bool = False,
                stream_codec: str | None = None) -> str:
    """The one plain-word line the panel/diagnostics show.

    Precedence: toggle off > codec gate > VA-API failure
    fallback > the startup check's own message. A no-GPU
    startup check is never overwritten by a generic
    "CPU decode" line: the user must see WHY it is CPU.
    """
    if not use_vaapi:
        return GPU_DISABLED_MESSAGE
    if codec_gate_cpu:
        return ("Stream is %s, not H.264 — CPU decode by design"
                % (stream_codec or "?"))
    if fallback:
        return "VA-API failed, fell back to CPU — feed kept running"
    if check is not None:
        return str(check.get("message") or "")
    return "VA-API (GPU)" if hwaccel == "vaapi" else "CPU decode"
