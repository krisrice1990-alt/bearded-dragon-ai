"""Zone / session activity tracking for the Bearded Dragon Detector add-on.

This module turns the detector's per-scan results into *zone-time
estimates*: how long the animal spent in a configured basking, feed,
or hide zone, how much it moved, and how that compares with its recent
routine. It is deliberately honest about what it is:

- A zone visit is a bounding-box centre inside a rectangle the user
  configured. It is an estimate of time-in-area, NOT behaviour
  recognition, NOT a body-temperature reading, and NOT a health check.
- Time when the animal is not detected, or the camera is down, is
  counted as ``unknown`` — never as basking, hiding, or absence.
- The "activity_unusual" flag is a simple pattern comparison against
  the animal's own recent routine. It means "worth a look", never
  "something is wrong with the animal".

Accounting model (per class, per local day):

- Detections arrive via :meth:`ActivityTracker.observe` with an
  explicit timestamp. Time is credited lazily in segments: everything
  before a per-class ``seg_start`` timestamp has been credited to the
  day's counters, and a segment is credited once its nature is known
  (confirmed zone, or unknown).
- A *session* is continuous time in one confirmed zone. Entering the
  basking zone is only confirmed after the centre stays there for
  ``basking_settle_seconds`` (a walk-through never counts); entering
  hide/elsewhere confirms immediately. A session closes when a
  different zone is confirmed (close time = first detection in the new
  zone, located at the last-seen timestamp if a detection gap came
  first), when a detection gap exceeds ``activity_gap_seconds``
  (closed at the last-seen timestamp), or at day rollover (midnight).
- Missed detections leave the session open in a pending state. If the
  animal reappears in the same zone within the gap, the session
  continues and the missed interval counts as unknown time.
- Camera failure counts as unknown time and never opens or closes a
  session by itself; the gap clock keeps running on wall time and is
  evaluated at the next camera-OK observation.
- Movement: between consecutive detections (interval <= gap), a centre
  shift below ``moving_motion_threshold`` counts the interval as rest,
  otherwise as active.

Storage is stdlib sqlite3 only: a ``sessions`` table (one row per
closed session) and a ``daily_summaries`` table (one row per class per
day, upserted as counters change). Retention:
sessions are pruned after ``retention_days_observations``, summaries
after ``retention_days_summaries``. :meth:`ActivityTracker.export_all`
writes both tables to CSV and :meth:`ActivityTracker.backup_db`
keeps a small rolling set of database copies.
"""
from __future__ import annotations

import csv
import functools
import glob
import json
import logging
import math
import os
import shutil
import sqlite3
import statistics
import threading
from datetime import datetime, time as dtime, timedelta

log = logging.getLogger(__name__)

ZONE_BASKING = "basking"
ZONE_HIDE = "hide"
ZONE_FEED = "feed"
ZONE_ELSEWHERE = "elsewhere"
ZONE_UNKNOWN = "unknown"

DEFAULT_DB_PATH = "/share/animal_detector/activity.db"
DEFAULT_EXPORT_DIR = "/share/animal_detector/exports"
DEFAULT_BACKUP_DIR = "/share/animal_detector/backups"
MAX_BACKUPS = 7

_COUNTER_COLS = (
    "basking_s",
    "hide_s",
    "feed_s",
    "elsewhere_s",
    "unknown_s",
    "active_s",
    "rest_s",
)


class _ClassState:
    """Mutable per-class accounting state for one local day."""

    def __init__(self, date_str: str, start: datetime):
        self.date = date_str
        self.class_name = ""
        self.counters = {col: 0.0 for col in _COUNTER_COLS}
        self.basking_visits = 0
        self.first_seen: str | None = None
        self.last_seen: str | None = None
        # Confirmed session.
        self.zone: str | None = None
        self.session_start: datetime | None = None
        # Unconfirmed basking candidate.
        self.candidate_since: datetime | None = None
        self.candidate_missed_s = 0.0
        # Detection bookkeeping.
        self.last_det_time: datetime | None = None
        self.last_center: tuple[float, float] | None = None
        self.in_gap = False  # non-detection observations since last det
        self.gap_camera_only = True  # current gap is purely camera-down
        # Lazy segment crediting: time < seg_start is already counted.
        self.seg_start: datetime | None = start
        self.last_obs_time: datetime | None = start
        # hiding_long bout tracking.
        self.hide_fired = False
        self.nodetect_active = False
        self.nodetect_s = 0.0
        self.nodetect_last_time: datetime | None = None
        self.nodetect_fired = False
        # v1.10.0 feeding: continuous feed-zone dwell this visit.
        self.feed_since: datetime | None = None
        self.feed_fired_for_visit = False
        self.feed_confidence: float | None = None
        # activity_unusual: local date string it last fired for.
        self.unusual_fired_date: str | None = None


def _db_locked(fn):
    """Run a tracker method under its DB lock (see __init__).

    The tracker is built in the worker thread, but check-now
    runs run_once() from the panel HTTP thread, and panel
    reports call today_snapshot()/timeline() from that thread
    too. Without this, sqlite3 raises ProgrammingError
    ("objects created in a thread can only be used in that
    same thread") on every check-now scan that touches the
    activity database — exactly the 22:31 live failure.
    RLock, so internal calls (observe -> _rollover) nest.
    """

    @functools.wraps(fn)
    def wrapper(self, *args, **kwargs):
        lock = getattr(self, "_db_lock", None)
        if lock is None:
            return fn(self, *args, **kwargs)
        with lock:
            return fn(self, *args, **kwargs)

    return wrapper


class ActivityTracker:
    """Per-class zone/session tracker with sqlite persistence."""

    def __init__(self, config: dict, db_path: str | None = None):
        # Created before any DB use; see _db_locked above.
        self._db_lock = threading.RLock()
        self.config = dict(config or {})
        self.basking_zone = self._zone(self.config.get("basking_zone"),
                                        [0.55, 0.05, 0.95, 0.45])
        self.hide_zone = self._zone(self.config.get("hide_zone"),
                                    [0.02, 0.55, 0.30, 0.95])
        # The feed zone is active only when the config actually
        # provides one. load_config() always fills it from DEFAULTS
        # (production default [0.40, 0.60, 0.60, 0.95]); a hand-built
        # config without feed_zone simply has no feed zone.
        feed_value = self.config.get("feed_zone")
        self.feed_zone = (
            self._zone(feed_value, [0.40, 0.60, 0.60, 0.95])
            if feed_value is not None else None
        )
        self.settle_s = float(self.config.get("basking_settle_seconds", 120))
        self.hide_timeout_s = float(
            self.config.get("hide_timeout_minutes", 30)) * 60.0
        self.move_threshold = float(
            self.config.get("moving_motion_threshold", 0.02))
        self.gap_s = float(self.config.get("activity_gap_seconds", 300))
        self.retention_observations = int(
            self.config.get("retention_days_observations", 14))
        self.retention_summaries = int(
            self.config.get("retention_days_summaries", 365))
        # v1.10.0: a feed-zone visit only counts as a POSSIBLE
        # feeding event after this much continuous dwell.
        self.feeding_settle_s = float(
            self.config.get("feeding_settle_seconds", 60))
        self.db_path = (
            db_path
            or self.config.get("activity_db_path")
            or DEFAULT_DB_PATH
        )
        self.export_dir = self.config.get("export_dir") or DEFAULT_EXPORT_DIR
        self.backup_dir = self.config.get("backup_dir") or DEFAULT_BACKUP_DIR
        # Local date (isoformat) of the most recent day finalized by
        # _rollover(); the Worker watches this to trigger CSV export +
        # database backup once per finished day.
        self.last_rollover_date: str | None = None
        directory = os.path.dirname(os.path.abspath(self.db_path))
        os.makedirs(directory, exist_ok=True)
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS sessions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                class TEXT,
                zone TEXT,
                start_ts REAL,
                end_ts REAL,
                duration_s REAL,
                end_reason TEXT
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_summaries (
                date TEXT,
                class TEXT,
                basking_s REAL DEFAULT 0,
                hide_s REAL DEFAULT 0,
                feed_s REAL DEFAULT 0,
                elsewhere_s REAL DEFAULT 0,
                unknown_s REAL DEFAULT 0,
                active_s REAL DEFAULT 0,
                rest_s REAL DEFAULT 0,
                basking_visits INTEGER DEFAULT 0,
                first_seen TEXT,
                last_seen TEXT,
                PRIMARY KEY (date, class)
            )
            """
        )
        # Databases created by 1.5.2 and earlier carry extra
        # temp_*/humidity_* columns in daily_summaries (the removed
        # enclosure-sensor sampling). CREATE TABLE IF NOT EXISTS
        # leaves an existing table untouched, those columns simply
        # stay unused, and every statement below names its columns
        # explicitly — so an existing database opens and updates
        # with no migration and nothing is destroyed.
        # Migrate databases created before the feed zone existed:
        # daily_summaries gains a feed_s column (existing rows get 0).
        summary_cols = [
            row[1] for row in
            self._db.execute("PRAGMA table_info(daily_summaries)")
        ]
        if summary_cols and "feed_s" not in summary_cols:
            self._db.execute(
                "ALTER TABLE daily_summaries"
                " ADD COLUMN feed_s REAL DEFAULT 0")
        # v1.10.0 tables (CREATE IF NOT EXISTS — an old database
        # opens unchanged, the new tables simply appear empty):
        # hourly_buckets: zone-time per hour, so the panel can show
        # activity by hour without re-deriving it from sessions.
        # events: timestamped timeline entries (zone enter/exit,
        # possible feeding, track lost) with an owner verdict.
        # (The v1.10.0 manual feeding-log table is no longer
        # created — the manual log was removed in v1.12.65; a
        # table left by an older version stays in the file,
        # unused, and nothing in it is deleted.)
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS hourly_buckets (
                date TEXT,
                class TEXT,
                hour INTEGER,
                basking_s REAL DEFAULT 0,
                hide_s REAL DEFAULT 0,
                feed_s REAL DEFAULT 0,
                elsewhere_s REAL DEFAULT 0,
                unknown_s REAL DEFAULT 0,
                active_s REAL DEFAULT 0,
                rest_s REAL DEFAULT 0,
                PRIMARY KEY (date, class, hour)
            )
            """
        )
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts TEXT,
                class TEXT,
                type TEXT,
                zone TEXT,
                detail TEXT,
                confidence REAL,
                snapshot TEXT,
                verdict TEXT DEFAULT ''
            )
            """
        )
        # The day's totals alone are not enough to resume an open zone
        # session.  Persist the small in-progress state separately so an app
        # restart cannot turn one continuous basking stay into another visit.
        self._db.execute(
            """
            CREATE TABLE IF NOT EXISTS active_states (
                class TEXT PRIMARY KEY,
                date TEXT NOT NULL,
                state_json TEXT NOT NULL
            )
            """
        )
        self._db.commit()
        self._states: dict[str, _ClassState] = {}
        self._prune(datetime.now().astimezone())

    # -- construction helpers -------------------------------------------
    @staticmethod
    def _zone(value, default):
        # [] is a zone the owner removed in the Zones section
        # (v1.7.0, zones_json sync in app/config.py): it means
        # "no such zone", never the default rectangle.
        if isinstance(value, (list, tuple)) and len(value) == 0:
            return None
        try:
            vals = [float(v) for v in value]
            if len(vals) != 4:
                raise ValueError
            return vals
        except (TypeError, ValueError):
            return list(default)

    @_db_locked
    def close(self) -> None:
        try:
            self._db.commit()
            self._db.close()
        except Exception:
            pass

    # -- zone lookup ------------------------------------------------------
    def zone_of(self, center: tuple[float, float]) -> str:
        # Overlap priority: basking > feed > hide > elsewhere.
        # A removed zone (None, v1.7.0) simply never matches.
        x, y = float(center[0]), float(center[1])
        if self.basking_zone is not None:
            bx1, by1, bx2, by2 = self.basking_zone
            if bx1 <= x <= bx2 and by1 <= y <= by2:
                return ZONE_BASKING
        if self.feed_zone is not None:
            fx1, fy1, fx2, fy2 = self.feed_zone
            if fx1 <= x <= fx2 and fy1 <= y <= fy2:
                return ZONE_FEED
        if self.hide_zone is not None:
            hx1, hy1, hx2, hy2 = self.hide_zone
            if hx1 <= x <= hx2 and hy1 <= y <= hy2:
                return ZONE_HIDE
        return ZONE_ELSEWHERE

    # -- internal accounting ---------------------------------------------
    def _state_for(self, class_name: str, now: datetime) -> _ClassState:
        st = self._states.get(class_name)
        if st is None:
            st = _ClassState(now.date().isoformat(), now)
            self._states[class_name] = st
            self._hydrate_state(st, class_name)
        st.class_name = class_name
        return st

    def _hydrate_state(self, st: _ClassState, class_name: str) -> None:
        """Seed a fresh in-memory day state from its stored row.

        v1.12.65: daily_summaries is upserted FROM these counters
        on every scan, so a process restart used to reset the day
        back to zero in everything the owner sees — even though
        the database still held the day's real totals (and the
        hourly buckets, which are additive in the database, kept
        them, so the two views disagreed). Loading the row for
        the state's own date at first touch makes a restart
        invisible in the totals. Only that exact date's row is
        loaded — yesterday's numbers never leak into today.
        An open session is resumed from ``active_states``.  The interval while
        the app was not running is conservatively treated as unknown on the
        first post-restart observation, never as confirmed zone time.
        """
        try:
            row = self._db.execute(
                "SELECT basking_s, hide_s, feed_s, elsewhere_s,"
                " unknown_s, active_s, rest_s, basking_visits,"
                " first_seen, last_seen FROM daily_summaries"
                " WHERE date = ? AND class = ?",
                (st.date, class_name)).fetchone()
        except sqlite3.Error:
            log.exception("activity summary hydration failed")
            return
        if row is None:
            return
        for i, col in enumerate(_COUNTER_COLS):
            st.counters[col] = float(row[i] or 0.0)
        st.basking_visits = int(row[7] or 0)
        st.first_seen = row[8]
        st.last_seen = row[9]
        try:
            active = self._db.execute(
                "SELECT state_json FROM active_states"
                " WHERE class = ? AND date = ?",
                (class_name, st.date)).fetchone()
            if active is None:
                return
            data = json.loads(active[0])
            def _time(key):
                value = data.get(key)
                return datetime.fromisoformat(value) if value else None
            st.zone = data.get("zone") or None
            st.session_start = _time("session_start")
            st.candidate_since = _time("candidate_since")
            st.candidate_missed_s = float(data.get("candidate_missed_s") or 0)
            st.last_det_time = _time("last_det_time")
            center = data.get("last_center")
            if isinstance(center, list) and len(center) == 2:
                st.last_center = (float(center[0]), float(center[1]))
            st.seg_start = _time("seg_start") or st.seg_start
            st.last_obs_time = _time("last_obs_time") or st.last_obs_time
            st.hide_fired = bool(data.get("hide_fired"))
            st.feed_since = _time("feed_since")
            st.feed_fired_for_visit = bool(data.get("feed_fired_for_visit"))
            st.feed_confidence = data.get("feed_confidence")
            st.unusual_fired_date = data.get("unusual_fired_date")
            # We cannot know what happened while the app was stopped.  Make
            # the first return an unknown gap, while retaining the session so
            # it cannot create a spurious extra basking visit.
            st.in_gap = True
            st.gap_camera_only = True
        except (TypeError, ValueError, json.JSONDecodeError, sqlite3.Error):
            log.exception("activity active-state hydration failed")

    @staticmethod
    def _active_state_json(st: _ClassState) -> str:
        def _iso(value):
            return value.isoformat() if value is not None else None
        return json.dumps({
            "zone": st.zone,
            "session_start": _iso(st.session_start),
            "candidate_since": _iso(st.candidate_since),
            "candidate_missed_s": st.candidate_missed_s,
            "last_det_time": _iso(st.last_det_time),
            "last_center": list(st.last_center) if st.last_center else None,
            "seg_start": _iso(st.seg_start),
            "last_obs_time": _iso(st.last_obs_time),
            "hide_fired": st.hide_fired,
            "feed_since": _iso(st.feed_since),
            "feed_fired_for_visit": st.feed_fired_for_visit,
            "feed_confidence": st.feed_confidence,
            "unusual_fired_date": st.unusual_fired_date,
        }, separators=(",", ":"))

    def _credit(self, st: _ClassState, upto: datetime, kind: str) -> None:
        """Credit [st.seg_start, upto) to one day counter."""
        if st.seg_start is None:
            st.seg_start = upto
            return
        seconds = (upto - st.seg_start).total_seconds()
        if seconds > 0:
            col = f"{kind}_s" if kind != ZONE_UNKNOWN else "unknown_s"
            st.counters[col] += seconds
            # v1.10.0: the same segment, split at hour boundaries,
            # lands in the hourly buckets for this class/day.
            self._credit_hourly(st, st.seg_start, upto, col)
        st.seg_start = upto

    def _credit_hourly(self, st: _ClassState, start: datetime,
                       end: datetime, col: str) -> None:
        """Credit [start, end) to hourly_buckets, split per hour."""
        if col not in _COUNTER_COLS or end <= start:
            return
        cursor = start
        while cursor < end:
            next_hour = cursor.replace(minute=0, second=0,
                                      microsecond=0) + timedelta(hours=1)
            chunk_end = min(end, next_hour)
            seconds = (chunk_end - cursor).total_seconds()
            if seconds > 0:
                self._db.execute(
                    f"INSERT INTO hourly_buckets (date, class, hour,"
                    f" {col}) VALUES (?, ?, ?, ?)"
                    f" ON CONFLICT(date, class, hour) DO UPDATE SET"
                    f" {col} = hourly_buckets.{col} + excluded.{col}",
                    (st.date, getattr(st, "class_name", ""),
                     cursor.hour, seconds),
                )
            cursor = chunk_end

    @_db_locked
    def record_event(self, ts: datetime, class_name: str, type_: str,
                     zone: str | None = None, detail: str = "",
                     confidence: float | None = None,
                     snapshot: str | None = None) -> int | None:
        """Write one timeline event; returns its id (or None on failure)."""
        try:
            cur = self._db.execute(
                "INSERT INTO events (ts, class, type, zone, detail,"
                " confidence, snapshot) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (ts.isoformat(), class_name, type_, zone or "",
                 detail, confidence, snapshot),
            )
            self._db.commit()
            return cur.lastrowid
        except Exception:
            log.exception("activity event record failed")
            return None

    @_db_locked
    def confirm_event(self, event_id: int, verdict: str) -> bool:
        """Owner confirm/correct on a timeline event.

        verdict is "yes" (that is what happened) or "no" (it was
        not that). Returns False for an unknown id/verdict.
        The verdict is stored on the event itself — that is the
        whole record of the owner's answer.
        """
        verdict = str(verdict or "").strip().lower()
        if verdict not in ("yes", "no"):
            return False
        cur = self._db.execute(
            "UPDATE events SET verdict = ? WHERE id = ?",
            (verdict, int(event_id)),
        )
        self._db.commit()
        if cur.rowcount == 0:
            return False
        return True

    @_db_locked
    def timeline(self, class_name: str, limit: int = 50) -> list[dict]:
        rows = self._db.execute(
            "SELECT id, ts, class, type, zone, detail, confidence,"
            " snapshot, verdict FROM events WHERE class = ?"
            " ORDER BY ts DESC LIMIT ?", (class_name, int(limit)),
        ).fetchall()
        return [{"id": r[0], "ts": r[1], "class": r[2], "type": r[3],
                 "zone": r[4], "detail": r[5], "confidence": r[6],
                 "snapshot": r[7], "verdict": r[8]} for r in rows]

    @_db_locked
    def hourly_summary(self, class_name: str,
                       date: str | None = None) -> list[dict]:
        """Hourly zone-time buckets for one day (default: today)."""
        if date is None:
            date = datetime.now().astimezone().date().isoformat()
        rows = self._db.execute(
            "SELECT hour, basking_s, hide_s, feed_s, elsewhere_s,"
            " unknown_s, active_s, rest_s FROM hourly_buckets"
            " WHERE date = ? AND class = ? ORDER BY hour",
            (date, class_name)).fetchall()
        cols = ("basking_s", "hide_s", "feed_s", "elsewhere_s",
                "unknown_s", "active_s", "rest_s")
        out = []
        for r in rows:
            entry = {"hour": r[0]}
            for i, col in enumerate(cols):
                entry[col] = float(r[i + 1])
            out.append(entry)
        return out

    @_db_locked
    def daily_trend(self, class_name: str, days: int = 7) -> list[dict]:
        """One row per recent day from daily_summaries, oldest first."""
        rows = self._db.execute(
            "SELECT date, basking_s, hide_s, feed_s, elsewhere_s,"
            " unknown_s, active_s, rest_s, basking_visits"
            " FROM daily_summaries WHERE class = ?"
            " ORDER BY date DESC LIMIT ?",
            (class_name, int(days))).fetchall()
        cols = ("basking_s", "hide_s", "feed_s", "elsewhere_s",
                "unknown_s", "active_s", "rest_s")
        out = []
        for r in reversed(rows):
            entry = {"date": r[0]}
            for i, col in enumerate(cols):
                entry[col] = float(r[i + 1])
            entry["basking_visits"] = int(r[8])
            out.append(entry)
        return out

    @_db_locked
    def presence_window_summary(self, class_name: str,
                                hours: int = 24) -> dict:
        """Return real confirmed/not-seen time over the rolling window.

        Zones are no longer a product feature, but the underlying session
        ledger remains the durable record of whether the detector could
        confirm the dragon.  Any non-``unknown`` session is confirmed in
        cage; ``unknown`` is time the camera/model could not confirm him.
        """
        now = datetime.now().astimezone()
        window_start = now.timestamp() - max(1, int(hours)) * 3600
        present_s = 0.0
        unknown_s = 0.0
        rows = self._db.execute(
            "SELECT zone, start_ts, end_ts FROM sessions"
            " WHERE class = ? AND end_ts > ?",
            (class_name, window_start),
        ).fetchall()
        for zone, start_ts, end_ts in rows:
            start = max(float(start_ts), window_start)
            end = min(float(end_ts), now.timestamp())
            if end <= start:
                continue
            if str(zone) == ZONE_UNKNOWN:
                unknown_s += end - start
            else:
                present_s += end - start
        # The currently open session is intentionally not in ``sessions``
        # until it changes. Include it so the card keeps advancing between
        # transitions and remains correct through normal operation.
        st = self._states.get(class_name)
        if st is not None and st.zone is not None and st.session_start:
            start = max(st.session_start.timestamp(), window_start)
            if now.timestamp() > start:
                if st.zone == ZONE_UNKNOWN:
                    unknown_s += now.timestamp() - start
                else:
                    present_s += now.timestamp() - start
        changes = self._db.execute(
            "SELECT type FROM events WHERE class = ? AND ts >= ?"
            " AND type IN ('presence_appeared', 'presence_disappeared')",
            (class_name, datetime.fromtimestamp(
                window_start, tz=now.tzinfo).isoformat()),
        ).fetchall()
        return {
            "class": class_name,
            "hours": max(1, int(hours)),
            "present_minutes": present_s / 60.0,
            "not_seen_minutes": unknown_s / 60.0,
            "changes": len(changes),
        }

    def _write_session(self, class_name: str, zone: str,
                       start: datetime, end: datetime, reason: str) -> None:
        duration = (end - start).total_seconds()
        if duration <= 0:
            return
        self._db.execute(
            "INSERT INTO sessions (class, zone, start_ts, end_ts,"
            " duration_s, end_reason) VALUES (?, ?, ?, ?, ?, ?)",
            (class_name, zone, start.timestamp(), end.timestamp(),
             duration, reason),
        )

    def _close_session(self, st: _ClassState, class_name: str,
                       end: datetime, reason: str) -> None:
        if st.zone is not None and st.session_start is not None:
            self._write_session(class_name, st.zone, st.session_start,
                                end, reason)
        st.zone = None
        st.session_start = None

    def _open_session(self, st: _ClassState, zone: str,
                      start: datetime) -> None:
        st.zone = zone
        st.session_start = start
        if zone == ZONE_BASKING:
            st.basking_visits += 1

    def _upsert_summary(self, class_name: str, st: _ClassState) -> None:
        c = st.counters
        self._db.execute(
            """
            INSERT INTO daily_summaries (
                date, class, basking_s, hide_s, feed_s, elsewhere_s,
                unknown_s, active_s, rest_s, basking_visits, first_seen,
                last_seen
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, class) DO UPDATE SET
                basking_s = excluded.basking_s,
                hide_s = excluded.hide_s,
                feed_s = excluded.feed_s,
                elsewhere_s = excluded.elsewhere_s,
                unknown_s = excluded.unknown_s,
                active_s = excluded.active_s,
                rest_s = excluded.rest_s,
                basking_visits = excluded.basking_visits,
                first_seen = excluded.first_seen,
                last_seen = excluded.last_seen
            """,
            (
                st.date, class_name,
                c["basking_s"], c["hide_s"], c["feed_s"],
                c["elsewhere_s"], c["unknown_s"], c["active_s"],
                c["rest_s"],
                st.basking_visits, st.first_seen, st.last_seen,
            ),
        )
        self._db.execute(
            "INSERT INTO active_states (class, date, state_json) VALUES (?, ?, ?)"
            " ON CONFLICT(class) DO UPDATE SET"
            " date = excluded.date, state_json = excluded.state_json",
            (class_name, st.date, self._active_state_json(st)),
        )
        self._db.commit()

    def _prune(self, now: datetime) -> None:
        try:
            obs_cutoff = (
                now - timedelta(days=self.retention_observations)
            ).timestamp()
            self._db.execute(
                "DELETE FROM sessions WHERE start_ts < ?", (obs_cutoff,))
            self._db.execute(
                "DELETE FROM hourly_buckets WHERE date < ?",
                ((now.date() - timedelta(days=self.retention_observations))
                 .isoformat(),))
            self._db.execute(
                "DELETE FROM events WHERE ts < ?",
                ((now - timedelta(days=self.retention_observations))
                 .isoformat(),))
            sum_cutoff = (
                now.date() - timedelta(days=self.retention_summaries)
            ).isoformat()
            self._db.execute(
                "DELETE FROM daily_summaries WHERE date < ?", (sum_cutoff,))
            self._db.execute(
                "DELETE FROM active_states WHERE date < ?", (sum_cutoff,))
            self._db.commit()
        except sqlite3.Error:
            log.exception("activity retention prune failed")

    def _rollover(self, st: _ClassState, class_name: str,
                  now: datetime) -> None:
        """Finalize st.date (an earlier day) and start now's day."""
        self.last_rollover_date = st.date
        old_date = datetime.fromisoformat(st.date).date()
        old_midnight = datetime.combine(
            old_date + timedelta(days=1), dtime(0, 0), tzinfo=now.tzinfo)
        today_midnight = datetime.combine(
            now.date(), dtime(0, 0), tzinfo=now.tzinfo)
        reopen_zone = None
        if st.candidate_since is not None:
            self._credit(st, old_midnight, ZONE_UNKNOWN)
            st.candidate_since = None
            st.candidate_missed_s = 0.0
        elif st.zone is not None:
            if st.in_gap and st.last_det_time is not None:
                self._credit(st, old_midnight, ZONE_UNKNOWN)
                self._close_session(st, class_name, st.last_det_time,
                                    "day_rollover")
            else:
                old_zone = st.zone
                self._credit(st, old_midnight, old_zone)
                self._close_session(st, class_name, old_midnight,
                                    "day_rollover")
                reopen_zone = old_zone
        else:
            self._credit(st, old_midnight, ZONE_UNKNOWN)
        self._upsert_summary(class_name, st)
        self._prune(now)
        # Reset for the new day.
        st.date = now.date().isoformat()
        st.counters = {col: 0.0 for col in _COUNTER_COLS}
        st.basking_visits = 0
        st.first_seen = None
        st.last_seen = None
        st.last_det_time = None
        st.last_center = None
        st.in_gap = False
        st.hide_fired = False
        st.nodetect_active = False
        st.nodetect_s = 0.0
        st.nodetect_last_time = None
        st.nodetect_fired = False
        st.seg_start = today_midnight
        st.last_obs_time = now
        if reopen_zone is not None:
            # Session continues into the new day from midnight.
            st.zone = reopen_zone
            st.session_start = today_midnight
            if reopen_zone == ZONE_BASKING:
                st.basking_visits = 1

    # -- public API --------------------------------------------------------
    @_db_locked
    def observe(self, now: datetime, class_name: str,
                center: tuple[float, float] | None,
                camera_ok: bool = True, confidence: float | None = None,
                snapshot: str | None = None) -> list[dict]:
        """Feed one scan result. Returns a list of event dicts."""
        events: list[dict] = []
        st = self._state_for(class_name, now)
        if st.date != now.date().isoformat():
            self._rollover(st, class_name, now)
        prev_zone = st.zone

        if not camera_ok:
            center = None

        if center is None:
            self._observe_missed(st, class_name, now, camera_ok)
        else:
            self._observe_detected(st, class_name, now, center, events,
                                   confidence=confidence)

        # v1.10.0 zone enter/exit timeline: a confirmed session
        # change is one enter + one exit, recorded once, with the
        # snapshot when the worker handed one in.
        if prev_zone != st.zone:
            if prev_zone is not None:
                self.record_event(
                    now, class_name, "zone_exit", zone=prev_zone,
                    detail=f"Left the {prev_zone} zone.",
                    snapshot=snapshot)
                events.append({"type": "zone_exit", "class": class_name,
                               "zone": prev_zone})
            if st.zone is not None:
                self.record_event(
                    now, class_name, "zone_enter", zone=st.zone,
                    detail=f"Entered the {st.zone} zone.",
                    snapshot=snapshot)
                events.append({"type": "zone_enter", "class": class_name,
                               "zone": st.zone})
        # v1.10.0 feeding: continuous feed-zone dwell. The event
        # is labelled POSSIBLE everywhere — time in the feed area
        # is not proof the pet ate. Confidence is a dwell heuristic
        # (longer dwell + stronger detection = higher), capped
        # at 0.90, and it fires once per visit.
        self._check_feeding(st, class_name, now, events, confidence,
                            snapshot)

        # hiding_long, variant (a): too long in the hide zone.
        if st.zone == ZONE_HIDE and st.session_start is not None:
            if (now - st.session_start).total_seconds() >= self.hide_timeout_s \
                    and not st.hide_fired:
                st.hide_fired = True
                events.append({
                    "type": "hiding_long",
                    "class": class_name,
                    "reason": (
                        f"in the hide zone continuously for over "
                        f"{int(self.hide_timeout_s // 60)} minutes"
                    ),
                })
        else:
            st.hide_fired = False

        # Timed events: hiding_long (not-detected variant) and the
        # once-a-day activity_unusual pattern flag.
        self._check_timed_events(st, class_name, now, events)

        st.last_obs_time = now
        self._upsert_summary(class_name, st)
        return events

    def _observe_missed(self, st: _ClassState, class_name: str,
                        now: datetime, camera_ok: bool) -> None:
        """Handle a scan with no usable detection."""
        prev_obs = st.last_obs_time or now
        if camera_ok:
            st.gap_camera_only = False
        elif not st.in_gap:
            st.gap_camera_only = True
        if st.candidate_since is not None:
            # Candidate survives a short gap (settle clock keeps its
            # original start); the missed span is remembered so a later
            # confirmation does not count it as basking time.
            st.candidate_missed_s += max(
                0.0, (now - prev_obs).total_seconds())
            if camera_ok and st.last_det_time is not None and \
                    (now - st.last_det_time).total_seconds() > self.gap_s:
                # Gap too long: candidate fails, all its time unknown.
                self._credit(st, now, ZONE_UNKNOWN)
                st.candidate_since = None
                st.candidate_missed_s = 0.0
            st.in_gap = True
        elif st.zone is not None:
            if camera_ok:
                # Missed interval counts as unknown; the session itself
                # only closes once the gap is exceeded.
                self._credit(st, now, ZONE_UNKNOWN)
                if st.last_det_time is not None and \
                        (now - st.last_det_time).total_seconds() > self.gap_s:
                    self._close_session(st, class_name, st.last_det_time,
                                        "gap_timeout")
            st.in_gap = True
        else:
            self._credit(st, now, ZONE_UNKNOWN)
            st.in_gap = True

        # hiding_long variant (b) bookkeeping: accumulated camera-OK
        # not-detected time since the last detection.
        if camera_ok:
            if st.nodetect_active:
                if st.nodetect_last_time is not None:
                    st.nodetect_s += max(
                        0.0, (now - st.nodetect_last_time).total_seconds())
                st.nodetect_last_time = now
            else:
                st.nodetect_active = True
                if st.last_det_time is not None:
                    st.nodetect_s = max(
                        0.0, (now - st.last_det_time).total_seconds())
                else:
                    st.nodetect_s = 0.0
                st.nodetect_last_time = now
        else:
            # Camera-down time does not grow the not-detected bout.
            if st.nodetect_active:
                st.nodetect_last_time = now

    def _observe_detected(self, st: _ClassState, class_name: str,
                          now: datetime, center: tuple[float, float],
                          events: list[dict],
                          confidence: float | None = None) -> None:
        zone_now = self.zone_of(center)
        # v1.10.0 feeding dwell bookkeeping: feed_since starts
        # on the first feed-zone detection of a visit and resets
        # the moment the pet is seen anywhere else.
        if zone_now == ZONE_FEED:
            if st.feed_since is None:
                st.feed_since = now
                st.feed_fired_for_visit = False
        else:
            st.feed_since = None
            st.feed_fired_for_visit = False

        # Movement accounting vs the previous detection.
        if st.last_center is not None and st.last_det_time is not None:
            interval = (now - st.last_det_time).total_seconds()
            if 0 < interval <= self.gap_s:
                dist = math.hypot(center[0] - st.last_center[0],
                                  center[1] - st.last_center[1])
                if dist < self.move_threshold:
                    st.counters["rest_s"] += interval
                    # v1.10.0: hourly buckets mirror the counters.
                    self._credit_hourly(st, st.last_det_time, now, "rest_s")
                else:
                    st.counters["active_s"] += interval
                    self._credit_hourly(st, st.last_det_time, now, "active_s")

        was_in_gap = st.in_gap
        gap_exceeded = (
            st.last_det_time is not None
            and (now - st.last_det_time).total_seconds() > self.gap_s
        )
        # A gap made purely of camera failures never closes a session
        # or kills a candidate by itself, however long it lasted.
        pure_down_gap = was_in_gap and st.gap_camera_only

        if st.candidate_since is not None:
            if was_in_gap:
                # Account the tail of the gap (last missed scan -> now)
                # as missed candidate time too.
                if st.last_obs_time is not None:
                    st.candidate_missed_s += max(
                        0.0, (now - st.last_obs_time).total_seconds())
            if was_in_gap and (
                    (gap_exceeded and not pure_down_gap)
                    or zone_now != ZONE_BASKING):
                # Candidate died during the gap: all its time unknown.
                self._credit(st, now, ZONE_UNKNOWN)
                st.candidate_since = None
                st.candidate_missed_s = 0.0
                self._start_fresh(st, zone_now, now)
            elif zone_now == ZONE_BASKING:
                if (now - st.candidate_since).total_seconds() >= self.settle_s:
                    # Confirm: in-zone time counts as basking, the
                    # missed span inside it counts as unknown.
                    missed = min(st.candidate_missed_s,
                                 (now - st.candidate_since).total_seconds())
                    in_zone = (now - st.candidate_since).total_seconds() - missed
                    st.counters["basking_s"] += max(0.0, in_zone)
                    st.counters["unknown_s"] += max(0.0, missed)
                    st.seg_start = now
                    candidate_start = st.candidate_since
                    # v1.10.0: this confirmation bypasses _credit
                    # (it writes counters directly), so the hourly
                    # buckets get the same segments here — in-zone
                    # time first, the missed span after it.
                    self._credit_hourly(
                        st, candidate_start,
                        candidate_start + timedelta(seconds=max(0.0, in_zone)),
                        "basking_s")
                    if missed > 0:
                        self._credit_hourly(
                            st,
                            candidate_start + timedelta(
                                seconds=max(0.0, in_zone)),
                            now, "unknown_s")
                    st.candidate_since = None
                    st.candidate_missed_s = 0.0
                    self._open_session(st, ZONE_BASKING, candidate_start)
                # else: still settling; nothing credited yet.
            else:
                # Walked out before settling: never counted as basking.
                self._credit(st, now, ZONE_UNKNOWN)
                st.candidate_since = None
                st.candidate_missed_s = 0.0
                self._start_fresh(st, zone_now, now)
        elif st.zone is not None:
            if was_in_gap:
                # The missed span was already credited as unknown by the
                # missed observations; credit any remainder.
                self._credit(st, now, ZONE_UNKNOWN)
                if zone_now != st.zone or (
                        gap_exceeded and not pure_down_gap):
                    self._close_session(
                        st, class_name,
                        st.last_det_time or now, "zone_change")
                    self._start_fresh(st, zone_now, now)
                # else: same zone, gap within limits or purely a camera
                # outage — the session continues.
            else:
                self._credit(st, now, st.zone)
                if zone_now != st.zone:
                    self._close_session(st, class_name, now, "zone_change")
                    self._start_fresh(st, zone_now, now)
        else:
            # Unknown state: time up to now was unknown.
            self._credit(st, now, ZONE_UNKNOWN)
            self._start_fresh(st, zone_now, now)

        st.in_gap = False
        st.gap_camera_only = True
        st.last_det_time = now
        st.last_center = (float(center[0]), float(center[1]))
        iso = now.isoformat()
        if st.first_seen is None:
            st.first_seen = iso
        st.last_seen = iso

        # Detection ends any not-detected bout (the event itself is
        # emitted from _check_timed_events on missed observations).
        st.nodetect_active = False
        st.nodetect_s = 0.0
        st.nodetect_last_time = None
        st.nodetect_fired = False

    def _check_feeding(self, st: _ClassState, class_name: str,
                       now: datetime, events: list[dict],
                       confidence: float | None,
                       snapshot: str | None) -> None:
        """Fire one POSSIBLE feeding event per feed-zone visit."""
        if st.feed_since is None or st.feed_fired_for_visit:
            return
        dwell = (now - st.feed_since).total_seconds()
        if dwell < self.feeding_settle_s:
            return
        det_conf = float(confidence) if confidence is not None else 0.5
        # Heuristic only, labelled as such everywhere it is shown:
        # longer dwell and a stronger detection raise it, never
        # above 0.90 — time in the feed area is not proof of eating.
        feed_conf = min(
            0.90, 0.40 + 0.40 * min(1.0, dwell / max(1.0, self.feeding_settle_s * 2))
            + 0.10 * max(0.0, min(1.0, det_conf)))
        st.feed_fired_for_visit = True
        st.feed_confidence = feed_conf
        detail = (f"Possible feeding: in the feed zone for "
                  f"{int(dwell)}s (confidence {feed_conf:.2f}). "
                  f"This is a possible event, not proof the pet ate.")
        event_id = self.record_event(
            now, class_name, "feeding_possible", zone=ZONE_FEED,
            detail=detail, confidence=feed_conf, snapshot=snapshot)
        events.append({
            "type": "feeding_possible", "class": class_name,
            "zone": ZONE_FEED, "confidence": feed_conf,
            "reason": detail, "event_id": event_id,
        })

    def _start_fresh(self, st: _ClassState, zone_now: str,
                     now: datetime) -> None:
        """Open a session/candidate for a detection with no open state."""
        st.seg_start = now
        if zone_now == ZONE_BASKING:
            st.candidate_since = now
            st.candidate_missed_s = 0.0
        else:
            self._open_session(st, zone_now, now)

    def _check_timed_events(self, st: _ClassState, class_name: str,
                            now: datetime, events: list[dict]) -> None:
        # hiding_long variant (b) fires from here so it is evaluated on
        # every observation, including missed ones.
        if st.nodetect_active and st.nodetect_s >= self.hide_timeout_s \
                and not st.nodetect_fired:
            st.nodetect_fired = True
            events.append({
                "type": "hiding_long",
                "class": class_name,
                "reason": (
                    f"not detected for over "
                    f"{int(self.hide_timeout_s // 60)} minutes while the "
                    f"camera was working"
                ),
            })
        # activity_unusual: once per day, not before 16:00 local, needs
        # a 14-day baseline, fires when today's basking is under half
        # the baseline full-day median.
        if (now.hour, now.minute) < (16, 0):
            return
        if st.unusual_fired_date == st.date:
            return
        base = self._baseline_median_basking(
            class_name, before=st.date, min_days=14, days=14)
        if base is None:
            return
        if st.counters["basking_s"] < 0.5 * base:
            st.unusual_fired_date = st.date
            events.append({
                "type": "activity_unusual",
                "class": class_name,
                "reason": (
                    f"basking time today ({st.counters['basking_s'] / 60:.0f} "
                    f"min) is under half the usual full day "
                    f"({base / 60:.0f} min) for {class_name}"
                ),
            })

    # -- export + backup -------------------------------------------------
    @_db_locked
    def export_all(self) -> tuple[str, str]:
        """Write the full activity history to CSV in export_dir.

        daily_summaries.csv: one row per daily_summaries row (all
        columns, oldest first). sessions.csv: the sessions still
        within the observation retention window. Returns the two
        file paths. Raises on failure — callers treat export as
        best-effort.
        """
        os.makedirs(self.export_dir, exist_ok=True)
        summaries_path = os.path.join(self.export_dir,
                                      "daily_summaries.csv")
        cursor = self._db.execute(
            "SELECT * FROM daily_summaries ORDER BY date, class")
        columns = [d[0] for d in cursor.description]
        with open(summaries_path, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(columns)
            writer.writerows(cursor.fetchall())

        sessions_path = os.path.join(self.export_dir, "sessions.csv")
        cutoff = (
            datetime.now().astimezone()
            - timedelta(days=self.retention_observations)
        ).timestamp()
        cursor = self._db.execute(
            "SELECT * FROM sessions WHERE start_ts >= ?"
            " ORDER BY start_ts", (cutoff,))
        columns = [d[0] for d in cursor.description]
        with open(sessions_path, "w", newline="") as fh:
            writer = csv.writer(fh)
            writer.writerow(columns)
            writer.writerows(cursor.fetchall())
        log.info("activity history exported to %s", self.export_dir)
        return summaries_path, sessions_path

    @_db_locked
    def backup_db(self) -> str | None:
        """Copy the activity database into backup_dir.

        Files are named activity-YYYYMMDD-HHMMSS.db (a numeric
        suffix is added if that name already exists); only the
        newest MAX_BACKUPS copies are kept. Returns the new file's
        path, or None when there is no database file to copy.
        """
        if not os.path.isfile(self.db_path):
            return None
        os.makedirs(self.backup_dir, exist_ok=True)
        self._db.commit()
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = os.path.join(self.backup_dir, f"activity-{stamp}.db")
        suffix = 2
        while os.path.exists(dest):
            dest = os.path.join(
                self.backup_dir, f"activity-{stamp}-{suffix}.db")
            suffix += 1
        shutil.copyfile(self.db_path, dest)
        backups = sorted(
            glob.glob(os.path.join(self.backup_dir, "activity-*.db")),
            key=os.path.getmtime)
        for old in backups[: max(0, len(backups) - MAX_BACKUPS)]:
            try:
                os.unlink(old)
            except OSError:
                pass
        log.info("activity database backed up to %s", dest)
        return dest

    # -- reporting -----------------------------------------------------------
    @_db_locked
    def baseline(self, class_name: str, days: int = 14) -> dict | None:
        """Median routine over prior days (excluding today).

        Returns None when fewer than 7 prior days of summaries exist.
        """
        st = self._states.get(class_name)
        before = st.date if st is not None else datetime.now() \
            .astimezone().date().isoformat()
        rows = self._db.execute(
            "SELECT basking_s, hide_s, feed_s, elsewhere_s, active_s,"
            " rest_s FROM daily_summaries WHERE class = ? AND date < ?"
            " ORDER BY date DESC LIMIT ?",
            (class_name, before, days),
        ).fetchall()
        if len(rows) < 7:
            return None
        cols = ("basking_s", "hide_s", "feed_s", "elsewhere_s",
                "active_s", "rest_s")
        result = {col: float(statistics.median(r[i] for r in rows))
                  for i, col in enumerate(cols)}
        result["days"] = len(rows)
        return result

    def _baseline_median_basking(self, class_name: str, before: str,
                                 min_days: int, days: int) -> float | None:
        rows = self._db.execute(
            "SELECT basking_s FROM daily_summaries WHERE class = ?"
            " AND date < ? ORDER BY date DESC LIMIT ?",
            (class_name, before, days),
        ).fetchall()
        if len(rows) < min_days:
            return None
        return float(statistics.median(r[0] for r in rows))

    @_db_locked
    def today_snapshot(self, class_name: str) -> dict:
        """Current zone + today's counters (minutes as floats)."""
        st = self._states.get(class_name)
        if st is None:
            now = datetime.now().astimezone()
            st = _ClassState(now.date().isoformat(), now)
            # Display the stored day even before this run's first
            # scan (v1.12.65 hydration — see _hydrate_state).
            self._hydrate_state(st, class_name)
        c = st.counters
        snap = {
            "class": class_name,
            "date": st.date,
            "current_zone": st.zone or ZONE_UNKNOWN,
            "basking_minutes": c["basking_s"] / 60.0,
            "hide_minutes": c["hide_s"] / 60.0,
            "feed_minutes": c["feed_s"] / 60.0,
            "elsewhere_minutes": c["elsewhere_s"] / 60.0,
            "unknown_minutes": c["unknown_s"] / 60.0,
            "active_minutes": c["active_s"] / 60.0,
            "rest_minutes": c["rest_s"] / 60.0,
            "basking_visits": int(st.basking_visits),
            "first_seen": st.first_seen,
            "last_seen": st.last_seen,
        }
        base = self.baseline(class_name)
        if base is not None:
            snap["baseline_basking_minutes"] = base["basking_s"] / 60.0
            snap["baseline_days"] = base["days"]
        return snap
