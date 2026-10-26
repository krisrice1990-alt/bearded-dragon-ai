"""Automatic GPU decode switch: one clear mode, default AUTO.

Modes (the single switch the owner sees, in Settings):
- "auto" (default, recommended): at startup the app runs the
  automatic GPU check (app/gpu_check.py). If a usable render
  node + H.264 VA-API profile is found, decode switches to
  the GPU automatically; otherwise it switches to CPU
  automatically. No build choice, no toggle flip, no terminal.
- "off": CPU decode only. No probe of any kind runs, no
  device is ever created. The recovery switch.
- "on": force VA-API (the old use_vaapi ON behaviour): probe
  once, VA-API first, fall back to CPU once on failure.

Legacy: the old boolean use_vaapi (True = on, False = off)
maps to "on"/"off" in load_config when no decode_mode was
saved. A saved decode_mode always wins over use_vaapi.

Install-time limit, stated here so it is never hidden by
the switch: a GPU build whose manifest declares
devices: [/dev/dri:/dev/dri] will not start at all on a
host with no /dev/dri (Docker refuses the device mapping),
so the in-app switch cannot rescue a container that never
starts. For that host the automatic route is: install the
CPU build (one tap in the store, no devices mapping, always
starts). See docs/GPU_DECODE.md. No privileged/full_access,
chmod, or hardcoding is used to work around this.
"""
from __future__ import annotations

DECODE_MODES = ("auto", "off", "on")

def resolve_decode_mode(raw: dict) -> str:
    """Resolve the switch mode from a raw options dict.

    decode_mode, when present and non-empty, wins. A bool
    True/False maps to on/off. Otherwise the legacy
    use_vaapi bool maps to on/off. Otherwise "auto".
    Raises ValueError on an unknown string mode.
    """
    if isinstance(raw, dict):
        v = raw.get("decode_mode")
        if v is not None and str(v).strip() != "":
            if isinstance(v, bool):
                return "on" if v else "off"
            s = str(v).strip().lower()
            if s in DECODE_MODES:
                return s
            raise ValueError(f"decode_mode must be auto, off or on, got {v!r}")
        uv = raw.get("use_vaapi")
        if isinstance(uv, bool):
            return "on" if uv else "off"
    return "auto"

def decode_message(mode: str, hwaccel: str, check: dict | None,
                   fallback: bool = False, codec_gate_cpu: bool = False,
                   stream_codec: str | None = None) -> str:
    """One plain-word line: switch position + actual decode + why."""
    mode = (mode or "auto").lower()
    node = (check or {}).get("node") if isinstance(check, dict) else None
    driver = (check or {}).get("driver") if isinstance(check, dict) else None
    detail = ""
    if node:
        detail = f" — {node}" + (f", driver {driver}" if driver else "")
    if mode == "off":
        return "Decode: CPU (manual OFF)"
    if codec_gate_cpu:
        return (f"Decode: CPU ({'manual ON' if mode == 'on' else 'auto'})"
                f" — stream is {stream_codec or '?'}, not H.264, switched automatically")
    if fallback:
        return (f"Decode: CPU ({'manual ON' if mode == 'on' else 'auto'})"
                " — VA-API failed, fell back to CPU once, feed kept running")
    if hwaccel == "vaapi":
        label = "manual ON" if mode == "on" else "auto"
        return f"Decode: GPU ({label}){detail}, H.264 VA-API yes"
    # CPU actually in use
    if mode == "on":
        return "Decode: CPU (manual ON, GPU not usable)"
    if isinstance(check, dict):
        status = check.get("status")
        if status == "no_gpu":
            return "Decode: CPU (auto) — no GPU found, switched automatically"
        if status == "gpu_no_h264":
            return ("Decode: CPU (auto) — GPU found but no H.264 VA-API "
                    "profile, switched automatically")
        if check.get("message"):
            return f"Decode: CPU (auto) — {check['message']}"
    return "Decode: CPU (auto)"
