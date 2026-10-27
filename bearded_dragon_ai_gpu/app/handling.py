"""Loud noise + presence change = a *possible* handling (v1.11.0).

Sound alone cannot prove a handling happened — any loud room
noise trips a bare loudness threshold. So this correlator only
ever labels an event "possible handling", and only when BOTH
hold around the same time:

- a loudness spike (from app/audio_listener.py: RMS at/above
  the owner's threshold), and
- the pet's presence changing and STAYING changed (not seen ->
  seen when put back in, seen -> not seen when taken out).

A loudness spike with no presence change is logged as "heard a
noise", never as a handling. A presence change with no loud
noise is not a handling either — it is just the pet appearing or
disappearing, which the panel already shows.

Timing, because a handling is not instant: the noise happens
while hands are in the cage; the presence change lands when
the pet is actually in or out, which can be a minute or two
later. So a spike counts if it falls in the correlation
window BEFORE the presence change is first seen, and a spike
up to a minute AFTER a confirmed change still completes it
(detection can lag the real moment). Presence must hold in
its new state for `stable_seconds` first, so one flickering
frame cannot fake a handling — a hand passing in front of
the camera for a second is not the pet leaving.

Pure data, no I/O, no clock of its own — the caller passes
datetimes, so tests can drive it exactly.
"""
from __future__ import annotations

from datetime import datetime

#: Spikes this close together belong to one noise bout (one
#: clatter, one lid, one handling) instead of many events.
BOUT_GAP_SECONDS = 10.0


def _iso(ts: datetime) -> str:
    return ts.isoformat()


class HandlingCorrelator:
    """Correlate loudness spikes with debounced presence changes."""

    def __init__(self, correlation_seconds: float = 180.0,
                 stable_seconds: float = 30.0,
                 late_spike_seconds: float = 60.0,
                 cooldown_seconds: float = 600.0):
        self.correlation_seconds = float(correlation_seconds)
        self.stable_seconds = float(stable_seconds)
        self.late_spike_seconds = float(late_spike_seconds)
        self.cooldown_seconds = float(cooldown_seconds)
        # Stable (debounced) presence; None until the first sighting.
        self._stable: bool | None = None
        # A change in progress: (new state, first seen at).
        self._pending: bool | None = None
        self._pending_since: datetime | None = None
        # Noise bouts: {start, end, max_rms, count, consumed}.
        self._bouts: list[dict] = []
        # Last confirmed presence change, for late spikes.
        self._last_change: dict | None = None
        self._last_handling_at: datetime | None = None

    # -- inputs ---------------------------------------------------------

    def note_spike(self, ts: datetime, rms: float) -> list[dict]:
        """Record a loudness spike; returns any handling it completes."""
        self._add_to_bout(ts, float(rms))
        change = self._last_change
        if change is None or change.get("handling_emitted"):
            return []
        # A spike shortly AFTER a confirmed change still belongs
        # to it (detection lagged the real moment).
        if change["ts"] <= ts and (
                ts - change["ts"]).total_seconds() <= self.late_spike_seconds:
            return self._emit_handling(
                ts, change["direction"], change["ts"], float(rms),
                spike_at=ts)
        return []

    def note_presence(self, ts: datetime, present: bool) -> list[dict]:
        """Record one scan's presence; returns any handling confirmed."""
        present = bool(present)
        if self._stable is None:
            # First sighting is the baseline, never an event.
            self._stable = present
            return []
        if present == self._stable:
            self._pending = None
            self._pending_since = None
            return []
        if self._pending is None or self._pending != present:
            self._pending = present
            self._pending_since = ts
            if self.stable_seconds <= 0:
                # No hold required: a new state is confirmed
                # the moment it is first seen.
                return self._confirm_change(ts, present)
            return []
        elapsed = (ts - self._pending_since).total_seconds()
        if elapsed < self.stable_seconds:
            return []  # still flickering / not held long enough
        return self._confirm_change(ts, present)

    def sweep(self, now: datetime) -> list[dict]:
        """Noise bouts whose window has passed with no handling.

        One "heard a noise" event per bout, never per window:
        a loud minute would otherwise log hundreds of events.
        """
        events: list[dict] = []
        cutoff = now.timestamp() - self.correlation_seconds
        for bout in self._bouts:
            if bout["consumed"]:
                continue
            if bout["end"].timestamp() >= cutoff:
                continue
            bout["consumed"] = True
            duration = (bout["end"] - bout["start"]).total_seconds()
            events.append({
                "type": "noise_heard",
                "direction": None,
                "at": _iso(bout["end"]),
                "rms": bout["max_rms"],
                "spike_at": _iso(bout["start"]),
                "spikes": bout["count"],
                "detail": (
                    f"Heard a loud noise (loudest RMS "
                    f"{bout['max_rms']:.2f}, {bout['count']} loud "
                    f"window(s) over {duration:.0f}s) with no "
                    f"presence change — heard, not a handling. "
                    f"Sound alone cannot prove what made the noise."
                ),
            })
        self._prune(now)
        return events

    # -- internals ------------------------------------------------------

    def _add_to_bout(self, ts: datetime, rms: float) -> dict:
        if self._bouts:
            last = self._bouts[-1]
            if (ts - last["end"]).total_seconds() <= BOUT_GAP_SECONDS:
                last["end"] = ts
                last["max_rms"] = max(last["max_rms"], rms)
                last["count"] += 1
                return last
        bout = {"start": ts, "end": ts, "max_rms": rms, "count": 1,
                "consumed": False}
        self._bouts.append(bout)
        return bout

    def _confirm_change(self, ts: datetime, present: bool) -> list[dict]:
        direction = "put_in" if present else "taken_out"
        pending_since = self._pending_since or ts
        self._stable = present
        self._pending = None
        self._pending_since = None
        # Spikes in the window before the change was first seen.
        window_start = pending_since.timestamp() - self.correlation_seconds
        bout = None
        for candidate in self._bouts:
            if candidate["consumed"]:
                continue
            if candidate["start"].timestamp() < window_start:
                continue
            if candidate["end"].timestamp() > ts.timestamp():
                continue
            if bout is None or candidate["max_rms"] > bout["max_rms"]:
                bout = candidate
        self._last_change = {
            "ts": pending_since,
            "direction": direction,
            "handling_emitted": False,
        }
        if bout is None:
            return []
        return self._emit_handling(
            ts, direction, pending_since, bout["max_rms"],
            spike_at=bout["start"], spikes=bout["count"], bout=bout)

    def _emit_handling(self, ts: datetime, direction: str,
                       change_ts: datetime, rms: float,
                       spike_at: datetime, spikes: int = 1,
                       bout: dict | None = None) -> list[dict]:
        if self._last_handling_at is not None and (
                ts - self._last_handling_at).total_seconds() \
                < self.cooldown_seconds:
            if self._last_change is not None:
                self._last_change["handling_emitted"] = True
            return []
        if bout is not None:
            bout["consumed"] = True
        if self._last_change is not None:
            self._last_change["handling_emitted"] = True
        self._last_handling_at = ts
        if direction == "put_in":
            what = "put back in the cage"
            seen = "reappearing"
        else:
            what = "taken out of the cage"
            seen = "disappearing"
        seconds = abs((ts - spike_at).total_seconds())
        event = {
            "type": "handling_possible",
            "direction": direction,
            "at": _iso(ts),
            "rms": rms,
            "spike_at": _iso(spike_at),
            "spikes": spikes,
            "detail": (
                f"Possible handling: the pet {what} — loud noise "
                f"(RMS {rms:.2f}) within {seconds:.0f}s of the pet "
                f"{seen}. Sound alone cannot prove a handling "
                f"happened — this is a loud noise plus a presence "
                f"change at about the same time."
            ),
        }
        return [event]

    def _prune(self, now: datetime) -> None:
        horizon = (now.timestamp() - self.correlation_seconds
                   - self.late_spike_seconds - 3600.0)
        self._bouts = [b for b in self._bouts
                       if not b["consumed"]
                       or b["end"].timestamp() >= horizon]
