"""Best-effort host health numbers for the sidebar panel.

The panel's System section shows how the PC running Home Assistant
is doing (v1.5.2): CPU use, CPU temperature, memory use, load, and
GPU use where the host exposes it. Everything here is a read of
/proc or /sys, standard library only — and everything is
best-effort in the strongest sense:

- Nothing in this module ever raises. An unreadable or absent
  sensor yields None, and the panel renders None as "not
  available". A number is only ever shown when it was actually
  read from the host; nothing is estimated or invented.
- The reads are display-only. Nothing in the app acts on these
  numbers — no throttling, no pausing, no control of the PC —
  they exist so the owner can SEE how the machine is doing.

The sampler is stateful only for CPU percent, which is a delta
between two /proc/stat reads — the first sample therefore returns
None. Proc/sys roots are injectable so tests run on fixture trees.
"""
from __future__ import annotations

import glob
import logging
import os

log = logging.getLogger("animal_detector.sysstats")

# A plausible CPU die temperature; readings outside this window are
# some other sensor (or a bogus value) and are ignored.
_TEMP_MIN_C = 15.0
_TEMP_MAX_C = 120.0

# Substrings that mark a thermal/hwmon label as CPU-related; such
# sensors win over ambient/board sensors when both are readable.
_CPU_LABEL_HINTS = (
    "coretemp", "k10temp", "zenpower", "cpu_thermal", "x86_pkg_temp",
    "acpitz", "pkg_temp", "package", "core", "cpu",
)


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:
        return None


def _read_float(path):
    text = _read_text(path)
    if text is None:
        return None
    try:
        return float(text.strip().split()[0])
    except (ValueError, IndexError):
        return None


def _label_score(text):
    if not text:
        return 0
    lowered = text.lower()
    return sum(1 for hint in _CPU_LABEL_HINTS if hint in lowered)


class SysStats:
    """Host health sampler over injectable /proc and /sys roots."""

    def __init__(self, proc_root="/proc", sys_root="/sys"):
        self._proc = str(proc_root)
        self._sys = str(sys_root)
        self._cpu_prev = None  # (idle_jiffies, total_jiffies)

    # -- individual readings (None when unreadable) -------------------

    def _cpu_times(self):
        text = _read_text(os.path.join(self._proc, "stat"))
        if not text:
            return None
        for line in text.splitlines():
            parts = line.split()
            if parts and parts[0] == "cpu":
                try:
                    vals = [int(v) for v in parts[1:]]
                except ValueError:
                    return None
                if len(vals) < 4:
                    return None
                idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
                return idle, sum(vals)
        return None

    def cpu_percent(self):
        """CPU busy percent since the previous sample; None first."""
        now = self._cpu_times()
        if now is None:
            return None
        prev, self._cpu_prev = self._cpu_prev, now
        if prev is None:
            return None
        d_total = now[1] - prev[1]
        d_idle = now[0] - prev[0]
        if d_total <= 0:
            return None
        pct = 100.0 * (1.0 - d_idle / d_total)
        return round(min(100.0, max(0.0, pct)), 1)

    def cpu_temp_c(self):
        """CPU temperature in °C, or None when no sensor is readable.

        Scans the thermal zones and hwmon sensors. CPU-labelled
        sensors win; within the winning group the highest plausible
        reading is used (the package sensor is the conservative one
        for heat decisions).
        """
        candidates = []  # (label_score, temp_c)
        tdir = os.path.join(self._sys, "class", "thermal")
        for zone in sorted(glob.glob(os.path.join(tdir, "thermal_zone*"))):
            raw = _read_float(os.path.join(zone, "temp"))
            if raw is None:
                continue
            temp = raw / 1000.0
            if not (_TEMP_MIN_C <= temp <= _TEMP_MAX_C):
                continue
            ztype = (_read_text(os.path.join(zone, "type")) or "")
            candidates.append((_label_score(ztype), temp))
        hdir = os.path.join(self._sys, "class", "hwmon")
        for hw in sorted(glob.glob(os.path.join(hdir, "hwmon*"))):
            name = (_read_text(os.path.join(hw, "name")) or "")
            for sensor in sorted(glob.glob(os.path.join(hw, "temp*_input"))):
                raw = _read_float(sensor)
                if raw is None:
                    continue
                temp = raw / 1000.0
                if not (_TEMP_MIN_C <= temp <= _TEMP_MAX_C):
                    continue
                label = (_read_text(sensor[:-len("_input")] + "_label")
                         or "")
                candidates.append((_label_score(name + " " + label), temp))
        if not candidates:
            return None
        best = max(score for score, _temp in candidates)
        return round(max(t for s, t in candidates if s == best), 1)

    def mem_percent(self):
        """Used memory percent from /proc/meminfo."""
        text = _read_text(os.path.join(self._proc, "meminfo"))
        if not text:
            return None
        info = {}
        for line in text.splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                try:
                    info[parts[0][:-1]] = float(parts[1])
                except ValueError:
                    pass
        total = info.get("MemTotal")
        if not total:
            return None
        avail = info.get("MemAvailable")
        if avail is None:
            avail = (info.get("MemFree", 0.0) + info.get("Buffers", 0.0)
                     + info.get("Cached", 0.0))
        pct = 100.0 * (total - avail) / total
        return round(min(100.0, max(0.0, pct)), 1)

    def load1(self):
        """1-minute load average."""
        text = _read_text(os.path.join(self._proc, "loadavg"))
        if text:
            try:
                return round(float(text.split()[0]), 2)
            except (ValueError, IndexError):
                pass
        try:
            return round(float(os.getloadavg()[0]), 2)
        except (OSError, AttributeError, IndexError):
            return None

    def gpu_percent(self):
        """GPU busy percent where the kernel exposes it (amdgpu's
        gpu_busy_percent), else None. This add-on never uses the
        GPU; the number is the host's, shown only when readable."""
        pattern = os.path.join(
            self._sys, "class", "drm", "card*", "device",
            "gpu_busy_percent")
        for path in sorted(glob.glob(pattern)):
            val = _read_float(path)
            if val is not None and 0.0 <= val <= 100.0:
                return round(val, 1)
        return None

    # -- the panel's bundle -------------------------------------------

    def collect(self) -> dict:
        """All readings at once; never raises, None = unavailable."""
        return {
            "cpu_percent": self._safe(self.cpu_percent),
            "cpu_temp_c": self._safe(self.cpu_temp_c),
            "mem_percent": self._safe(self.mem_percent),
            "load1": self._safe(self.load1),
            "gpu_percent": self._safe(self.gpu_percent),
        }

    @staticmethod
    def _safe(fn):
        try:
            return fn()
        except Exception:  # a health readout must never hurt the app
            return None
