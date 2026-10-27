"""Add-on process CPU logger (v1.12.43, main-chat scope).

Why this exists: on 2026-10-26 the Home Assistant Info page showed
the add-on at 68.9% CPU, but the add-on log itself logged no CPU
number at all, so a spike like that could not be diagnosed from
the log. The panel's existing System section (app/sysstats.py)
shows HOST CPU from /proc/stat — useful, but it is not the
add-on process, and it is only visible while the panel is open.
This module logs the ADD-ON PROCESS CPU into the add-on log
itself, in plain words, so a later log file answers "how hot
was the detector running, and when?".

Design, kept deliberately boring and cheap (the legacy test PC is a 2-core
Core 2 Duo, CPU-only detection, and the owner asked for low
credit / low overhead):

- Standard library only. No psutil — it is not in any
  requirements file, and adding a dependency just to read one
  number would be the wrong trade. The reading is /proc/self/stat
  (utime + stime, in clock ticks), exactly like every other
  /proc read in this codebase.
- The percentage is normalised to host capacity, so it reads
  the same way Home Assistant's Info page does: process CPU
  seconds consumed, divided by wall seconds, divided by the
  number of cores, times 100. A single thread burning one core
  on a 2-core box therefore logs ~50%, not 100%. The core count
  is in the log line, so the number is never ambiguous.
- Cadence is throttled, on purpose: at most one periodic line
  every 60 seconds, plus one line at startup, plus one line
  when the value crosses the spike threshold (80% by default).
  It is NOT logged every scan cycle (10 s, or 2 s in
  HTTP-JPEG mode) — that would spam the log the way the
  CozyLife debug spam does in HA core, and a CPU logger that
  itself burns CPU and disk is worse than none.
- Nothing here ever raises. An unreadable /proc, a missing
  clock tick rate, or a zero wall interval yields None, and
  the caller simply logs nothing for that tick. Nothing in
  this module acts on the number — no throttling, no pausing,
  no control of anything. This is logging only, to diagnose
  spikes; it is NOT a fix for high CPU.
"""
from __future__ import annotations

import logging
import os
import time

log = logging.getLogger("animal_detector.cpu")

# At most one periodic line per minute; spikes are logged once
# per crossing, not once per tick, so a sustained spike does
# not become a line per cycle either.
DEFAULT_INTERVAL_S = 60.0
DEFAULT_SPIKE_PCT = 80.0
# A sample needs a real wall interval to mean anything; cycles
# shorter than this are ignored (they would otherwise divide
# by a near-zero interval and invent a spike).
_MIN_WALL_S = 1.0


def _ticks_per_second() -> float:
    try:
        return float(os.sysconf("SC_CLK_TCK"))
    except (ValueError, OSError, AttributeError):
        return 100.0


def _read_process_cpu_seconds(stat_path: str) -> float | None:
    """Process CPU seconds (utime + stime) from a /proc stat file.

    The comm field (field 2) may itself contain spaces and
    parentheses, so it is skipped by finding the LAST ')'
    and parsing what follows: the first token after it is
    field 3 (state), making utime (field 14) token 11 and
    stime (field 15) token 12 of the remainder.
    """
    try:
        with open(stat_path, encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return None
    close = text.rfind(")")
    if close < 0:
        return None
    parts = text[close + 1:].split()
    if len(parts) < 13:
        return None
    try:
        utime = float(parts[11])
        stime = float(parts[12])
    except ValueError:
        return None
    ticks = _ticks_per_second()
    if ticks <= 0:
        return None
    return (utime + stime) / ticks


class ProcessCpuSampler:
    """Process CPU percent (host-capacity normalised) from /proc.

    The first sample always returns None: a percent is a delta
    between two readings, and there is no previous reading yet.
    ``stat_path`` and ``clock`` are injectable so tests run on
    fixture files and fake clocks, never on the live process.
    """

    def __init__(self, stat_path: str = "/proc/self/stat",
                 cpu_count: int | None = None,
                 clock=time.monotonic):
        self._stat_path = str(stat_path)
        self._cores = int(cpu_count) if cpu_count else (
            os.cpu_count() or 1)
        if self._cores < 1:
            self._cores = 1
        self._clock = clock
        self._prev = None  # (process_cpu_seconds, wall_monotonic)

    @property
    def cores(self) -> int:
        return self._cores

    def sample(self) -> float | None:
        """Percent since the previous sample; None on the first.

        Returns None (and keeps the previous reading) when the
        stat file is unreadable or the wall interval is too
        short to mean anything — never a guessed number.
        """
        try:
            proc_s = _read_process_cpu_seconds(self._stat_path)
            now = float(self._clock())
        except Exception:
            return None
        if proc_s is None:
            return None
        prev = self._prev
        self._prev = (proc_s, now)
        if prev is None:
            return None
        d_wall = now - prev[1]
        if d_wall < _MIN_WALL_S:
            return None
        d_proc = proc_s - prev[0]
        if d_proc < 0:
            return None
        pct = 100.0 * d_proc / (d_wall * self._cores)
        return round(min(100.0, max(0.0, pct)), 1)


class CpuLogger:
    """Throttled logger around a ProcessCpuSampler.

    ``tick()`` is cheap (one small /proc read) and is meant
    to be called once per worker cycle; it only WRITES a log
    line at startup, at most every ``interval_s``, or when
    the value crosses ``spike_pct`` upward. ``last_pct`` is
    the latest sampled value, for the panel status — it is
    updated on every successful sample, logged or not.
    """

    def __init__(self, sampler: ProcessCpuSampler | None = None,
                 interval_s: float = DEFAULT_INTERVAL_S,
                 spike_pct: float = DEFAULT_SPIKE_PCT,
                 clock=time.monotonic,
                 logger=None):
        self._sampler = sampler if sampler is not None \
            else ProcessCpuSampler(clock=clock)
        self._interval = float(interval_s)
        self._spike = float(spike_pct)
        self._clock = clock
        self._log = logger if logger is not None else log
        self.last_pct: float | None = None
        self._last_logged_at: float | None = None
        self._spike_active = False
        self._started = False

    def startup(self) -> None:
        """One line proving the logger is alive, at worker start."""
        if self._started:
            return
        self._started = True
        try:
            self._log.info(
                "CPU logger started: logging add-on process CPU "
                "at most every %.0fs, plus on spikes at/above "
                "%.0f%% (add-on log only, no CPU fix)",
                self._interval, self._spike)
        except Exception:
            pass

    def tick(self, now: float | None = None) -> float | None:
        """Sample once; log only if due, first, or a spike.

        Returns the sampled percent (or None), whether or not
        a line was written, so callers can expose it.
        """
        try:
            pct = self._sampler.sample()
        except Exception:
            return None
        if pct is None:
            return None
        self.last_pct = pct
        try:
            at = float(now) if now is not None else float(self._clock())
        except Exception:
            return pct
        was_spike = self._spike_active
        self._spike_active = pct >= self._spike
        spike_cross = self._spike_active and not was_spike
        due = (self._last_logged_at is None
               or at - self._last_logged_at >= self._interval)
        if not (due or spike_cross):
            return pct
        self._last_logged_at = at
        try:
            if spike_cross and not due:
                self._log.info(
                    "CPU spike: %.1f%% (add-on process, %d cores, "
                    "threshold %.0f%%)",
                    pct, self._sampler.cores, self._spike)
            else:
                self._log.info(
                    "CPU: %.1f%% (add-on process, %d cores)",
                    pct, self._sampler.cores)
        except Exception:
            pass
        return pct

    def snapshot(self) -> dict:
        """Plain data for status()/diagnostics; never raises."""
        try:
            return {"process_cpu_percent": self.last_pct,
                    "cores": self._sampler.cores}
        except Exception:
            return {"process_cpu_percent": None, "cores": None}
