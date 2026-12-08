"""In-app "Learn on its own" — Kaggle auto-retrain inside the add-on.

Local build for review (2026-10-25). NOT yet wired into main.py's
worker loop or webui.py's endpoints — see
~/workspace/research/bearded-dragon-in-app-learn-design.md for the
integration spec. This module is self-contained (standard library
only) and does NOT import training/ code, which is not copied into
the add-on image (Dockerfile copies app/ only).

What it does
------------
* Sign-in state for a Kaggle login in the panel: username + API
  key form, Test/Connect validation (lists the user's own
  datasets — trains nothing, uploads nothing), "Logged in as
  <username>", Logout wiping the key.
* Trigger check, lesson merge, promotion gate, approve/install
  and rollback — the same safety rules as the Phase 1 PC build
  (training/auto_retrain/):
    - trigger: 100 new lessons, >=60 boxed, >=20 distinct days,
      90-day cap only with >=50 usable; "yes" never counts.
    - merge: ONLY feedback/verdicts.jsonl + filed copies under
      feedback/{yes,no,boxed}/. Day split, newest days held out
      as test, watermark dedup, "yes" -> re-box queue,
      lamp-visible-or-not -> lamp_unknown queue. NEVER reads
      /data/uncertain/ or any source_frame path. Unanswered /
      uncertain frames are never training data.
    - gate: candidate vs running model on the SAME held-out
      set; mAP50 / mAP50-95 no regression > 0.01, per-class
      precision/recall no regression > 0.01, ONNX SHA must
      match run_summary.json, <= 32 MB. A populated class
      with no per-class data is a REFUSE; a class with no
      data in the merged package at all is skipped by name
      in the gate report (v1.12.34), never treated as zero.
    - install: candidate via temp file, SHA verified, atomic
      rename to a NEW versioned file under the models dir,
      never overwriting the running file in place. Previous
      model path + SHA are kept in state for rollback.
    - notify text builder: plain language, notify domain only.

Where the token lives — and where it NEVER lives
-----------------------------------------------
* ONLY in Supervisor options (config.yaml: learn_kaggle_username
  str, learn_kaggle_api_key schema password). The panel never
  receives a secret (blank password on save = KEEP, per
  selfconfig.py, extended to learn_kaggle_api_key).
* NEVER in learn state.json, diagnostics, reports, logs, or
  notifications. State holds status, counts, metrics, model
  paths/SHAs, and token_set: true/false only.
* At cycle time only: the key is read from the loaded config,
  written to a temp kaggle.json (mode 0600, temp dir,
  KAGGLE_CONFIG_DIR pointing there), used by the Kaggle CLI,
  then deleted in a finally block. Subprocess output is
  scrubbed (key -> ***) before it is stored or shown.
* Logout: caller applies logout_options() via the Supervisor
  options path (clears username + key) and resets state to
  signed_out. After logout, token_set is false.

WARNING the panel must show (see design doc): a Kaggle API
key is account-wide, with no read-only or scoped option.
Anyone with HA admin access to this box could in principle
use the key stored here. Home photos go only to the user's
own PRIVATE Kaggle dataset, never public. The key can be
revoked on Kaggle (Settings -> API) at any time. Learning
is opt-in and off by default.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from collections import defaultdict
from contextlib import contextmanager
from datetime import date, datetime

#: Frozen merged class registry (v1.12.34). Order is the
#: contract — see feedback.TEACH_CLASSES, which must match
#: this list exactly (a test asserts it). heating_lamp is
#: DROPPED here: the merged model is dragon + cage objects,
#: and a lamp box must never again be trained as class 1
#: (which is now rock). The running v1/v3 models still output
#: lamp and are still filtered at detection time.
CLASSES = ["bearded_dragon", "rock", "stick", "basket",
           "cinder_block", "dish"]
OBJECT_CLASSES = CLASSES[1:]
CLASS_INDEX = {name: i for i, name in enumerate(CLASSES)}


def merged_labelmap_content(classes=None) -> str:
    """Labelmap text for a merged model: one '# version: 1'
    header plus one '<id> <name>' line per class, in registry
    order. Written beside an installed merged model so the
    detector never falls back to the old 2-class labelmap."""
    names = list(classes) if classes else list(CLASSES)
    lines = ["# version: 1",
             "# label map for a merged dragon + cage-object model"]
    lines += [f"{i} {name}" for i, name in enumerate(names)]
    return "\n".join(lines) + "\n"

#: Where the panel keeps in-app learn state (status, counts,
#: metrics, model paths/SHAs — NEVER the Kaggle key).
DEFAULT_STATE_PATH = "/share/animal_detector/learn/state.json"
MAX_ONNX_BYTES = 32 * 1024 * 1024
DEFAULT_TRIGGER = {
    "min_new": 100, "min_boxed": 60, "min_days": 20,
    "time_cap_days": 90, "min_usable_on_cap": 50,
    "min_days_since_last": 7,
}
STATUSES = (
    "off", "signed_out", "signed_in_ready", "counting", "triggered",
    "prepared", "training",
    "awaiting_approval", "promoted", "refused", "failed", "rolled_back",
)
LEARN_WARNING = (
    "Your Kaggle API key is account-wide. Kaggle offers no read-only "
    "or narrowly scoped key for this. Anyone with Home Assistant admin "
    "access to this box could in principle use the key stored here. "
    "Your home photos are only ever sent to your own PRIVATE Kaggle "
    "dataset, never a public one — but they do leave this box for "
    "Kaggle's GPU. You can revoke the key at any time on Kaggle "
    "(Settings -> API). Learning is off until you opt in here."
)

_FRAME_RE = re.compile(
    r"^uncertain_(?P<date>\d{8})-(?P<time>\d{6})"
    r"_(?P<confidence>\d+(?:\.\d+)?)(?:_\d+)?\.jpg$"
)


# ---------------------------------------------------------------- state
def default_state() -> dict:
    return {
        "status": "off", "enabled": False, "username": "",
        "token_set": False, "trigger": {}, "last_cycle": None,
        "candidate": None, "previous_model": None,
        # The model last installed by Approve / Auto-promote
        # (v1.12.53 fix: this key was written by learn_approve
        # but missing here, so load_state dropped it on every
        # reload — the promoted model vanished after a restart
        # and the nightly record could not name the version).
        "promoted_model": None,
        "gate_report": None, "last_error": None,
        "package": None, "last_trigger_check": None,
        "cycle": None, "cycle_running": False,
        # Nightly auto-promote (v1.12.53): the last nightly
        # result, the date it ran, and whether a nightly cycle
        # is still outstanding (set by the nightly runner,
        # cleared when the morning record is written). The
        # nightly record is dated plain-language fact for the
        # morning — never a key.
        "nightly": None, "last_nightly_date": None,
        "nightly_pending": False,
        # Dataset bootstrap (v1.12.54): the last sign-in-time
        # bootstrap outcome for the panel Learn section —
        # {"action": ready/created/migrated/waiting/failed/
        # deferred, "detail", "text", "date"}. Plain words
        # only, never a key.
        "dataset": None,
    }


def load_state(path: str) -> dict:
    if not os.path.isfile(path):
        return default_state()
    try:
        with open(path, encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return default_state()
    state = default_state()
    state.update({k: v for k, v in data.items() if k in state})
    return state


def save_state(path: str, state: dict) -> None:
    # Defence in depth: a token must never land in state, even if a
    # caller passes one in by mistake. Strip known key-shaped fields.
    clean = {k: v for k, v in state.items()
             if k not in ("kaggle_api_key", "api_key", "key", "token")}
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(clean, fh, indent=2)
    os.replace(tmp, path)


def public_state(state: dict) -> dict:
    """What the panel / status endpoint may show. Never a key."""
    out = {k: state.get(k) for k in (
        "status", "enabled", "username", "token_set", "trigger",
        "last_cycle", "candidate", "previous_model", "gate_report",
        "last_error", "package", "last_trigger_check",
        "cycle", "cycle_running", "nightly", "last_nightly_date",
        "dataset")}
    # Candidate / previous hold paths + SHAs only; assert no key text.
    return out


def nightly_text(record: dict | None) -> str:
    """Plain-language morning line for one nightly record.

    The record is dated fact for the owner to read in the
    morning: what last night did (installed / held / refused /
    failed / skipped) and why. Never a key, never a path that
    could hold a secret — the installed version is a model
    version string, not a file path."""
    if not isinstance(record, dict) or not record.get("date"):
        return ""
    day = str(record["date"])
    outcome = str(record.get("outcome") or "")
    detail = str(record.get("detail") or "").strip()
    if outcome == "installed":
        return (f"Last night ({day}): new model installed"
                + (f" — {detail}" if detail else "")
                + ". The previous model is kept for rollback.")
    if outcome == "held":
        return (f"Last night ({day}): new model held for your review"
                + (f" — {detail}" if detail else "")
                + ". Nothing installed.")
    if outcome == "refused":
        return (f"Last night ({day}): new model refused"
                + (f" — {detail}" if detail else "")
                + ". Running model unchanged.")
    if outcome == "failed":
        return (f"Last night ({day}): nightly Learn failed"
                + (f" — {detail}" if detail else "")
                + ". Running model unchanged.")
    if outcome == "skipped":
        return (f"Last night ({day}): skipped"
                + (f" — {detail}" if detail else "")
                + ". Nothing sent to Kaggle.")
    return f"Last night ({day}): {outcome}."


def record_nightly(state: dict, outcome: str, detail: str,
                   day: str) -> dict:
    """Write the dated morning record into a state dict.

    Outcomes are exactly: installed / held / refused / failed /
    skipped. The record carries its own plain-language text so
    the panel and the reports render the same words. Writing
    the record clears nightly_pending — the night is over,
    whatever the outcome. Returns the state dict (the caller
    saves it)."""
    record = {"date": str(day), "outcome": str(outcome),
              "detail": str(detail or "")}
    record["text"] = nightly_text(record)
    state = dict(state)
    state["nightly"] = record
    state["nightly_pending"] = False
    return state


def sign_in_state(state: dict, username: str) -> dict:
    """Panel sign-in: records username + token_set only. The key
    itself is stored by the caller via Supervisor options, never here."""
    state = dict(state)
    state["username"] = str(username or "")
    state["token_set"] = True
    state["status"] = "signed_in_ready" if state.get("enabled") else "signed_out"
    # If learning is enabled and a key is now set, the user is ready;
    # if learning is off, status stays off until they opt in.
    if state.get("enabled"):
        state["status"] = "signed_in_ready"
    else:
        state["status"] = "off"
    state["last_error"] = None
    return state


def clear_stale_cycle(state_path: str) -> bool:
    """v1.12.25 restart wedge: a restart mid-cycle (sign-in /
    toggle both cause deferred restarts) used to leave
    cycle_running=True with status "training" forever, so every
    later Start refused "already running". The kaggle_cycle
    docstring promised the next start would mark it failed —
    that handling was never implemented. Clear it here: mark
    the cycle failed with "interrupted by restart" and release
    the lock. Never auto-resume a half-known Kaggle state.
    Returns True only when a stale cycle was cleared. A
    missing state file is untouched (no file is created)."""
    if not os.path.isfile(state_path):
        return False
    state = load_state(state_path)
    if not state.get("cycle_running") or state.get("status") != "training":
        return False
    state["cycle_running"] = False
    state["status"] = "failed"
    state["last_error"] = "interrupted by restart"
    # A nightly cycle interrupted by a restart still gets its
    # morning record (v1.12.53): without it the panel would
    # show the previous night's result with an old date and
    # the owner would have to guess that last night never ran.
    # The record is dated with the night the cycle started.
    if state.get("nightly_pending"):
        day = str(state.get("last_nightly_date") or "")
        if day:
            state = record_nightly(
                state, "failed", "interrupted by restart", day)
        else:
            state["nightly_pending"] = False
    save_state(state_path, state)
    return True


def logout_options() -> dict:
    """Options update a Logout must apply via Supervisor options.

    WARNING: a blank key does NOT clear a password option
    through SelfConfigWriter (blank = keep, see selfconfig.py).
    The panel's log-out path therefore posts selfconfig's
    CLEAR_PASSWORD sentinel instead, which merge_options
    converts to "". This helper is the shape of the cleared
    state, not the value the panel posts.
    """
    return {"learn_kaggle_username": "", "learn_kaggle_api_key": ""}


def logout_state(state: dict) -> dict:
    state = dict(state)
    state["username"] = ""
    state["token_set"] = False
    state["status"] = "signed_out"
    state["candidate"] = None
    state["last_error"] = None
    return state


# ------------------------------------------------------------- token care
def scrub(text: str, key: str | None) -> str:
    if not text or not key:
        return text
    return text.replace(key, "***")


@contextmanager
def kaggle_token_dir(username: str, key: str):
    """Temp kaggle.json (0600) for one Kaggle CLI run, deleted after.

    Yields the temp dir path; callers must pass
    KAGGLE_CONFIG_DIR=<dir> to the CLI subprocess. The key is
    never returned, logged, or stored outside this dir.
    """
    if not username or not key:
        raise ValueError("Kaggle username and key are both required")
    tmpdir = tempfile.mkdtemp(prefix="kaggle-token-")
    try:
        path = os.path.join(tmpdir, "kaggle.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump({"username": username, "key": key}, fh)
        os.chmod(path, 0o600)
        yield tmpdir
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def _kaggle_status_probe(username: str, key: str, timeout: int = 15) -> int:
    """Stdlib Kaggle validity probe (armv7 fallback, v1.12.9).

    GET /api/v1/datasets/status/ on a slug that cannot exist,
    HTTP Basic auth (username:API key). The endpoint is
    auth-gated BEFORE any dataset logic runs: with no auth
    and with dummy auth it returns 401 even for a real public
    dataset — so 401 means the credentials were rejected, and
    any non-401 (404 for the nonexistent slug) means they
    were accepted. It is a GET: it creates, uploads, and
    revokes nothing. Returns the HTTP status code.
    Honest caveat: the valid-key -> non-401 half is inference
    from that gate-before-existence evidence (dummy keys
    only, by design — no real key was ever used to probe),
    not an observation with a valid key. Confirm once with a
    real key in the panel before calling this 'proven'."""
    import base64
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        "https://www.kaggle.com/api/v1/datasets/status/"
        "kaggle-api-validity-probe/no-such-dataset")
    token = base64.b64encode(f"{username}:{key}".encode()).decode()
    req.add_header("Authorization", f"Basic {token}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return int(resp.status)
    except urllib.error.HTTPError as exc:
        return int(exc.code)


def test_connection(username: str, key: str, runner=None,
                    api_probe=None) -> tuple[bool, str]:
    """Validate Kaggle credentials WITHOUT training or uploading.

    Runs `kaggle datasets list --user <username>` (a read-only
    listing of the user's own datasets). With an injected runner
    (tests), no real Kaggle call is made. The returned message
    is scrubbed and never contains the key.
    When the CLI binary is missing (armv7), fall back to the
    stdlib status probe above — which, unlike the list check,
    actually distinguishes a bad key (401) from a good one.
    ``api_probe`` is injectable so tests never touch the network.
    """
    if not username or not key:
        return False, "Kaggle username and API key are both required."
    if runner is None:
        def runner(cmd, env):
            return subprocess.run(cmd, capture_output=True, text=True, env=env)
    try:
        with kaggle_token_dir(username, key) as tmpdir:
            env = dict(os.environ)
            env["KAGGLE_CONFIG_DIR"] = tmpdir
            proc = runner(
                ["kaggle", "datasets", "list", "--user", username], env)
    except FileNotFoundError:
        # No CLI in this image (armv7): fall back to the stdlib
        # status probe, which proves more than the list check
        # ever did (the list endpoint returns 200 even with a
        # fake key). A probe failure is a connection failure,
        # never a claim about the key.
        probe = api_probe or _kaggle_status_probe
        try:
            code = probe(username, key)
        except Exception as exc:  # noqa: BLE001 - surface, scrubbed
            return False, scrub(
                f"Could not reach Kaggle to validate: {exc}", key)
        if code == 401:
            return False, ("Kaggle rejected the username/API key — "
                           "check them and try again.")
        return True, f"Logged in as {username}."
    except Exception as exc:  # noqa: BLE001 - surface as a test failure
        return False, scrub(f"Connection test failed: {exc}", key)
    out = scrub((getattr(proc, "stdout", "") or "") +
                (getattr(proc, "stderr", "") or ""), key)
    if getattr(proc, "returncode", 1) != 0:
        return False, ("Connection test failed — check the username "
                       "and API key, then try again. "
                       + out.strip()[:200])
    return True, f"Logged in as {username}."


# ---------------------------------------------------------------- trigger
def _parse_day(ts: str) -> str | None:
    try:
        return datetime.fromisoformat(str(ts)).date().isoformat()
    except (ValueError, TypeError):
        return None


def learn_paths(state_path: str) -> tuple[str, str, str]:
    """(state dir, package dir, watermark path) for a state file.

    Panel and worker share these paths so a package prepared
    in the panel is the package a later cycle step finds.
    No secret ever lives under these paths (the key stays in
    Supervisor options only)."""
    base = os.path.dirname(os.path.abspath(state_path))
    return base, os.path.join(base, "package"), os.path.join(base, "watermark.json")


def _int_or(value, default: int) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def daily_trigger_check(config: dict, feedback_root: str,
                        state_path: str, today: date | None = None) -> dict:
    """One daily Learn trigger check (worker calls this, at most
    once a day — the worker loop itself runs every scan cycle).

    Guards, in order: learning must be enabled AND signed in
    (username + key in the worker's own config — the panel
    never holds the real key, so it cannot run this check);
    then at most one check per calendar day. On fire, the
    state becomes "triggered" with the trigger counts — the
    panel's Prepare step is what stages a package next.
    Nothing trains, uploads, or installs here. Returns
    {"checked": bool, ...trigger result or reason}."""
    today = today or date.today()
    state = load_state(state_path)
    if not bool(config.get("learn_enabled")):
        return {"checked": False, "reason": "learning off"}
    if not (str(config.get("learn_kaggle_username") or "").strip()
            and str(config.get("learn_kaggle_api_key") or "").strip()):
        return {"checked": False, "reason": "not signed in"}
    if state.get("last_trigger_check") == today.isoformat():
        return {"checked": False, "reason": "already checked today"}
    thresholds = {
        "min_new": _int_or(config.get("learn_trigger_min_new"),
                           DEFAULT_TRIGGER["min_new"]),
        "min_boxed": _int_or(config.get("learn_trigger_min_boxed"),
                             DEFAULT_TRIGGER["min_boxed"]),
        "min_days": _int_or(config.get("learn_trigger_min_days"),
                            DEFAULT_TRIGGER["min_days"]),
        "time_cap_days": _int_or(config.get("learn_time_cap_days"),
                                 DEFAULT_TRIGGER["time_cap_days"]),
        "min_usable_on_cap": DEFAULT_TRIGGER["min_usable_on_cap"],
        "min_days_since_last": DEFAULT_TRIGGER["min_days_since_last"],
    }
    _base, _package_dir, watermark_path = learn_paths(state_path)
    result = check_trigger(feedback_root, watermark_path, state,
                           thresholds=thresholds, today=today)
    state["last_trigger_check"] = today.isoformat()
    if result.get("fire"):
        state["status"] = "triggered"
        state["trigger"] = result
    save_state(state_path, state)
    return dict({"checked": True}, **result)


def check_trigger(feedback_root: str, watermark_path: str | None,
                  state: dict, thresholds: dict | None = None,
                  today: date | None = None) -> dict:
    """Weekly trigger check. Unanswered frames are not in
    verdicts.jsonl at all, so they can never fire a cycle here."""
    th = dict(DEFAULT_TRIGGER)
    if thresholds:
        th.update(thresholds)
    today = today or date.today()
    already: set[str] = set()
    if watermark_path and os.path.isfile(watermark_path):
        try:
            with open(watermark_path, encoding="utf-8") as fh:
                already = set(json.load(fh).get("merged_stored_as", []))
        except (OSError, ValueError):
            already = set()
    if state.get("cycle_running"):
        return {"fire": False, "reason": "cycle already running"}
    last = (state.get("last_cycle") or {}).get("date")
    days_since_last = None
    if last:
        try:
            days_since_last = (today - date.fromisoformat(last)).days
        except ValueError:
            days_since_last = None
    if (days_since_last is not None
            and days_since_last < th["min_days_since_last"]):
        return {"fire": False, "reason": "too soon since last cycle",
                "days_since_last_cycle": days_since_last}
    index_path = os.path.join(feedback_root, "verdicts.jsonl")
    if not os.path.isfile(index_path):
        return {"fire": False, "reason": "missing verdicts.jsonl"}
    new, boxed, days = 0, 0, set()
    boxed_per_class: dict[str, int] = {}
    new_per_class: dict[str, int] = {}
    with open(index_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if "_secondary_" in os.path.basename(str(rec.get("source_frame") or "")):
                continue
            stored = str(rec.get("stored_as") or "")
            if stored in already or os.path.basename(stored) in already:
                continue
            if "uncertain" in stored.replace(os.sep, "/").split("/"):
                continue  # unanswered/uncertain frame: never counts
            verdict = str(rec.get("verdict") or "")
            if verdict == "yes":
                continue  # no box: not training-ready, does not count
            if verdict not in ("no", "boxed"):
                continue
            new += 1
            if verdict == "boxed":
                boxed += 1
                if isinstance(rec.get("boxes"), list) and rec["boxes"]:
                    for b in rec["boxes"]:
                        if isinstance(b, dict) and b.get("class") in CLASS_INDEX:
                            nm = str(b["class"])
                            boxed_per_class[nm] = boxed_per_class.get(nm, 0) + 1
                            new_per_class[nm] = new_per_class.get(nm, 0) + 1
                elif isinstance(rec.get("classes"), list) and rec["classes"]:
                    for nm in rec["classes"]:
                        if nm in CLASS_INDEX:
                            boxed_per_class[nm] = boxed_per_class.get(nm, 0) + 1
                            new_per_class[nm] = new_per_class.get(nm, 0) + 1
                else:
                    boxed_per_class["bearded_dragon"] = boxed_per_class.get("bearded_dragon", 0) + 1
                    new_per_class["bearded_dragon"] = new_per_class.get("bearded_dragon", 0) + 1
            day = _parse_day(str(rec.get("ts") or ""))
            if day:
                days.add(day)
    result = {"new_lessons": new, "new_boxed": boxed,
              "distinct_days": len(days),
              "days_since_last_cycle": days_since_last,
              "boxed_per_class": boxed_per_class,
              "new_per_class": new_per_class,
              "populated_object_classes": sorted(
                  [c for c in OBJECT_CLASSES if boxed_per_class.get(c)],
                  key=lambda c: CLASS_INDEX[c])}
    if (new >= th["min_new"] and boxed >= th["min_boxed"]
            and len(days) >= th["min_days"]):
        return dict(result, fire=True, reason="thresholds met")
    if (days_since_last is not None
            and days_since_last >= th["time_cap_days"]
            and new >= th["min_usable_on_cap"]):
        return dict(result, fire=True, reason="time cap, gate still applies")
    return dict(result, fire=False, reason="not enough signal")


# ------------------------------------------------------------------- merge
def _day_of(record: dict, filename: str) -> str | None:
    ts = str(record.get("ts") or "")
    if len(ts) >= 10 and ts[4] == "-" and ts[7] == "-":
        return ts[:10]
    m = _FRAME_RE.match(filename)
    if m:
        d = m.group("date")
        return f"{d[0:4]}-{d[4:6]}-{d[6:8]}"
    return None


def _resolve_stored(feedback_root: str, record: dict) -> str | None:
    stored = str(record.get("stored_as") or "")
    if not stored:
        return None
    base = os.path.basename(stored)
    verdict = str(record.get("verdict") or "")
    candidates = [stored]
    if verdict:
        candidates.append(os.path.join(feedback_root, verdict, base))
    candidates.append(os.path.join(feedback_root, base))
    for cand in candidates:
        if "uncertain" in cand.replace(os.sep, "/").split("/"):
            continue
        if os.path.isfile(cand):
            return cand
    return None


def _validate_label(path: str, expect_empty: bool) -> tuple[bool, str]:
    try:
        with open(path, encoding="utf-8") as fh:
            lines = [ln.strip() for ln in fh if ln.strip()]
    except OSError as exc:
        return False, f"unreadable label: {exc}"
    if expect_empty:
        return (not lines, "expected empty label" if lines else "")
    if not lines:
        return False, "boxed lesson with empty label"
    for line in lines:
        parts = line.split()
        if len(parts) != 5:
            return False, f"label line not 5 fields: {line!r}"
        try:
            cid = int(parts[0])
            coords = [float(x) for x in parts[1:]]
        except ValueError:
            return False, f"non-numeric label line: {line!r}"
        if not 0 <= cid < len(CLASSES):
            return False, f"class id out of range: {cid}"
        if not all(0.0 <= c <= 1.0 for c in coords):
            return False, f"label coord outside [0,1]: {line!r}"
    return True, ""


def merge_lessons(feedback_root: str, out_dir: str,
                  watermark_path: str | None = None,
                  apply: bool = True) -> dict:
    """Merge lessons into train/valid/test + data.yaml.

    Same rules as training/auto_retrain/merge_feedback.py, but
    self-contained for the add-on image. Dry-run (apply=False)
    writes only the report.
    """
    index_path = os.path.join(feedback_root, "verdicts.jsonl")
    if not os.path.isfile(index_path):
        raise FileNotFoundError(index_path)
    already: set[str] = set()
    if watermark_path and os.path.isfile(watermark_path):
        try:
            with open(watermark_path, encoding="utf-8") as fh:
                already = set(json.load(fh).get("merged_stored_as", []))
        except (OSError, ValueError):
            already = set()
    records = []
    with open(index_path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
    report: dict = {"merged": [], "skipped": [], "rebox_queue": [],
                    "lamp_review_queue": [], "days": [], "dry_run": not apply,
                    "per_class_merged": {}, "per_class_by_split": {},
                    "populated_classes": [], "classes": []}
    pending = []
    for rec in records:
        verdict = str(rec.get("verdict") or "").strip().lower()
        stored = str(rec.get("stored_as") or "")
        if "_secondary_" in os.path.basename(str(rec.get("source_frame") or "")):
            report["skipped"].append(
                {"stored_as": stored, "reason": "secondary camera lesson requires Windows Learn"})
            continue
        key = os.path.basename(stored)
        if stored in already or key in already:
            report["skipped"].append(
                {"stored_as": stored, "reason": "already merged (watermark)"})
            continue
        if verdict == "yes":
            report["rebox_queue"].append(
                {"stored_as": stored, "reason": "yes has no box; re-box before training"})
            continue
        if verdict not in ("no", "boxed"):
            report["skipped"].append(
                {"stored_as": stored, "reason": f"unknown verdict {verdict!r}"})
            continue
        img = _resolve_stored(feedback_root, rec)
        if img is None:
            report["skipped"].append(
                {"stored_as": stored,
                 "reason": "filed copy not found under feedback/ (source_frame never used)"})
            continue
        stem = os.path.splitext(os.path.basename(img))[0]
        label_src = os.path.splitext(img)[0] + ".txt"
        if not os.path.isfile(label_src):
            report["skipped"].append({"stored_as": stored, "reason": "missing label file beside image"})
            continue
        ok, why = _validate_label(label_src, expect_empty=(verdict == "no"))
        if not ok:
            report["skipped"].append({"stored_as": stored, "reason": f"bad label: {why}"})
            continue
        day = _day_of(rec, os.path.basename(img))
        if day is None:
            report["skipped"].append({"stored_as": stored, "reason": "no day derivable (ts + filename)"})
            continue
        label_classes: list[str] = []
        try:
            with open(label_src, encoding="utf-8") as _lfh:
                for _ln in _lfh:
                    _parts = _ln.split()
                    if _parts:
                        try:
                            _cid = int(_parts[0])
                        except ValueError:
                            continue
                        if 0 <= _cid < len(CLASSES):
                            label_classes.append(CLASSES[_cid])
        except OSError:
            label_classes = []
        pending.append({"record": rec, "image": img, "label": label_src,
                        "stem": stem, "day": day, "verdict": verdict,
                        "classes": label_classes})
    days = sorted({p["day"] for p in pending})
    report["days"] = days
    by_day: dict[str, list[dict]] = defaultdict(list)
    for p in pending:
        by_day[p["day"]].append(p)
    total = len(pending)
    test_days: set[str] = set()
    valid_days: set[str] = set()
    if total:
        n = 0
        for d in reversed(days):
            if n >= max(1, round(total * 0.10)):
                break
            test_days.add(d)
            n += len(by_day[d])
        n = 0
        for d in reversed(days):
            if d in test_days:
                continue
            if n >= max(1, round(total * 0.10)):
                break
            valid_days.add(d)
            n += len(by_day[d])
    report["split_days"] = {"train": sorted(set(days) - test_days - valid_days),
                            "valid": sorted(valid_days), "test": sorted(test_days)}
    # Populated classes are computed from the merged entries
    # below (apply and dry-run both); this placeholder is
    # filled at the end of merge_lessons, after the entries
    # exist, so a dry run and a real run report the same set.
    if apply:
        for split in ("train", "valid", "test"):
            os.makedirs(os.path.join(out_dir, split, "images"), exist_ok=True)
            os.makedirs(os.path.join(out_dir, split, "labels"), exist_ok=True)
        for p in pending:
            split = ("test" if p["day"] in test_days else
                     "valid" if p["day"] in valid_days else "train")
            dest_img = os.path.join(out_dir, split, "images", os.path.basename(p["image"]))
            dest_lbl = os.path.join(out_dir, split, "labels", p["stem"] + ".txt")
            if os.path.exists(dest_img) or os.path.exists(dest_lbl):
                report["skipped"].append(
                    {"stored_as": p["record"].get("stored_as"),
                     "reason": f"stem already in {split} output, not overwritten"})
                continue
            shutil.copyfile(p["image"], dest_img)
            with open(p["label"], encoding="utf-8") as fh:
                label_lines = [ln.rstrip("\n") for ln in fh if ln.strip()]
            with open(dest_lbl, "w", encoding="utf-8") as fh:
                for ln in label_lines:
                    fh.write(ln + "\n")
            entry = {"stem": p["stem"], "split": split, "day": p["day"],
                     "verdict": p["verdict"],
                     "classes": sorted(set(p["classes"]),
                                       key=lambda c: CLASS_INDEX[c]),
                     "lamp_unknown": not any(c in OBJECT_CLASSES for c in p["classes"])}
            report["merged"].append(entry)
            if entry["lamp_unknown"]:
                report["lamp_review_queue"].append(entry)
            for _c in p["classes"]:
                report["per_class_merged"][_c] = report["per_class_merged"].get(_c, 0) + 1
                _sp = report["per_class_by_split"].setdefault(split, {})
                _sp[_c] = _sp.get(_c, 0) + 1
            if watermark_path:
                already.add(p["record"].get("stored_as") or "")
                already.add(os.path.basename(p["record"].get("stored_as") or ""))
        yaml_text = ("train: train/images\nval: valid/images\ntest: test/images\n"
                     "names:\n" + "".join(f"  {i}: {name}\n" for i, name in enumerate(CLASSES)))
        with open(os.path.join(out_dir, "data.yaml"), "w", encoding="utf-8") as fh:
            fh.write(yaml_text)
        if watermark_path:
            os.makedirs(os.path.dirname(os.path.abspath(watermark_path)), exist_ok=True)
            with open(watermark_path, "w", encoding="utf-8") as fh:
                json.dump({"merged_stored_as": sorted(already)}, fh, indent=2)
        report["populated_classes"] = sorted(
            {c for e in report["merged"] for c in e.get("classes", [])},
            key=lambda c: CLASS_INDEX[c])
        report["classes"] = report["populated_classes"]
        return report
    else:
        for p in pending:
            _split = ("test" if p["day"] in test_days else
                      "valid" if p["day"] in valid_days else "train")
            entry = {"stem": p["stem"], "split": _split,
                     "day": p["day"], "verdict": p["verdict"],
                     "classes": sorted(set(p["classes"]),
                                       key=lambda c: CLASS_INDEX[c]),
                     "lamp_unknown": not any(c in OBJECT_CLASSES for c in p["classes"])}
            report["merged"].append(entry)
            if entry["lamp_unknown"]:
                report["lamp_review_queue"].append(entry)
            for _c in p["classes"]:
                report["per_class_merged"][_c] = report["per_class_merged"].get(_c, 0) + 1
                _sp = report["per_class_by_split"].setdefault(_split, {})
                _sp[_c] = _sp.get(_c, 0) + 1
    report["populated_classes"] = sorted(
        {c for e in report["merged"] for c in e.get("classes", [])},
        key=lambda c: CLASS_INDEX[c])
    report["classes"] = report["populated_classes"]
    return report


# -------------------------------------------------------------------- gate
def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def promotion_gate(old_summary: dict, new_summary: dict,
                   per_class: dict | None, onnx_path: str | None = None,
                   tolerance: float = 0.01,
                   populated_classes: list[str] | None = None) -> dict:
    """Gate, per populated class set (v1.12.34).

    When populated_classes is given, ONLY those classes are
    gated; classes in CLASSES but not in the set are skipped
    explicitly and named in checks['skipped_classes'], never
    treated as zero and never silently passed. A populated
    class with a missing metric is a REFUSE, not a skip.
    When populated_classes is None (older callers / tests),
    the gate checks exactly the classes the evaluator
    reported, so a missing class in that report still refuses
    rather than being invented."""
    _populated = None
    if populated_classes is not None:
        _populated = [c for c in populated_classes if c in CLASSES]
        _skipped = [c for c in CLASSES if c not in _populated]
    checks: dict = {}
    reasons: list[str] = []
    for key in ("test_map50", "test_map50_95"):
        if key not in old_summary or key not in new_summary:
            reasons.append(f"{key} missing from a summary")
            continue
        delta = float(new_summary[key]) - float(old_summary[key])
        checks[f"{key}_delta"] = round(delta, 4)
        if delta < -tolerance:
            reasons.append(f"{key} regressed by {-delta:.4f} (> {tolerance})")
    if per_class is None:
        checks["per_class"] = "missing -- human review required"
    else:
        if _populated is not None:
            checks["populated_classes"] = list(_populated)
            checks["skipped_classes"] = list(_skipped)
            _gate_classes = _populated
        else:
            _gate_classes = sorted(
                set((per_class.get("new") or {}).keys())
                | set((per_class.get("old") or {}).keys()))
            checks["populated_classes"] = list(_gate_classes)
            checks["skipped_classes"] = []
        for cls in _gate_classes:
            for metric in ("precision", "recall"):
                try:
                    delta = (float(per_class["new"][cls][metric])
                             - float(per_class["old"][cls][metric]))
                except (KeyError, TypeError, ValueError):
                    reasons.append(f"per-class {cls}/{metric} missing")
                    continue
                checks[f"{cls}_{metric}_delta"] = round(delta, 4)
                if delta < -tolerance:
                    reasons.append(f"{cls} {metric} regressed by {-delta:.4f}")
    if onnx_path:
        if not os.path.isfile(onnx_path):
            reasons.append("candidate ONNX file not found")
        else:
            size = os.path.getsize(onnx_path)
            checks["onnx_bytes"] = size
            if size > MAX_ONNX_BYTES:
                reasons.append(f"candidate ONNX {size} bytes exceeds 32 MB cap")
            actual = _sha256(onnx_path)
            checks["onnx_sha256_matches_summary"] = (actual == new_summary.get("onnx_sha256"))
            if actual != new_summary.get("onnx_sha256"):
                reasons.append("candidate ONNX SHA-256 does not match "
                               "run_summary.json -- discard the candidate, install nothing")
    if reasons:
        outcome = "REFUSE"
    elif per_class is None:
        outcome = "NEEDS_HUMAN_REVIEW"
        reasons.append("per-class precision/recall not supplied -- "
                       "semi-automatic promotion only, with a human reading this report")
    else:
        outcome = "PASS"
    return {"outcome": outcome, "checks": checks, "reasons": reasons,
            "install_instruction": (
                "Install ONLY as a new versioned file with this SHA, keep "
                "the old model, record the SHA, notify the user, and keep "
                "rollback one config change away.")
            if outcome in ("PASS", "NEEDS_HUMAN_REVIEW") else
            "Install nothing. Keep the running model. Notify the user why the gate refused."}


# ------------------------------------------------------- install / rollback
def install_candidate(candidate_path: str, expected_sha: str,
                      models_dir: str, run_name: str,
                      classes: list[str] | None = None) -> dict:
    """Verify + install a candidate as a NEW versioned file.

    Returns the options update the caller must apply via
    Supervisor options ({model_path, model_sha256}) plus the
    installed path. The running file is never overwritten.
    Raises ValueError on any verification failure, and deletes
    the temp copy — the candidate is discarded, nothing installed.
    """
    if not os.path.isfile(candidate_path):
        raise ValueError("candidate ONNX file not found")
    if os.path.getsize(candidate_path) > MAX_ONNX_BYTES:
        raise ValueError("candidate ONNX exceeds 32 MB cap")
    actual = _sha256(candidate_path)
    if actual != expected_sha:
        raise ValueError("candidate ONNX SHA-256 does not match run_summary.json")
    os.makedirs(models_dir, exist_ok=True)
    if classes is not None:
        if not classes or any(c not in CLASSES for c in classes):
            raise ValueError(
                "install candidate needs a non-empty class set "
                "from the frozen registry")
    dest = os.path.join(models_dir, f"retrained-{run_name}.onnx")
    if os.path.exists(dest):
        raise ValueError(f"install destination already exists: {dest}")
    tmp = dest + ".tmp"
    try:
        shutil.copyfile(candidate_path, tmp)
        if _sha256(tmp) != expected_sha:
            raise ValueError("candidate SHA mismatch after copy")
        os.replace(tmp, dest)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    result = {"model_path": dest, "model_sha256": expected_sha,
              "installed_path": dest}
    if classes is not None:
        # A merged model must never fall back to the old 2-class
        # labelmap (that would fail at load, or worse, shift
        # names). Write its own labelmap beside it, in registry
        # order, and record it in the result.
        labelmap_path = os.path.splitext(dest)[0] + ".txt"
        with open(labelmap_path, "w", encoding="utf-8") as fh:
            fh.write(merged_labelmap_content(classes))
        result["labelmap_path"] = labelmap_path
        result["classes"] = list(classes)
        result["model_version"] = f"merged-{run_name}"
    return result


def rollback_options(state: dict) -> dict | None:
    """Options update restoring the previous model, or None if
    there is nothing to roll back to."""
    prev = state.get("previous_model")
    if not prev:
        return None
    return {"model_path": prev.get("model_path", ""),
            "model_sha256": prev.get("model_sha256", "")}


# ------------------------------------------------------------------- notify
def notify_text(event: str, state: dict, gate_report: dict | None = None,
                version: str | None = None) -> str:
    """Plain-language notify text. Never contains a key, and
    never contains a file path that could hold a secret."""
    username = state.get("username") or ""
    if event == "started":
        return "Learn on its own: a retrain cycle started on Kaggle's GPU."
    if event == "completed":
        detail = ""
        if gate_report:
            detail = " " + "; ".join(
                f"{k} {v:+.3f}" for k, v in gate_report.get("checks", {}).items()
                if k.endswith("_delta"))
        return (f"Learn on its own: new model {version or 'candidate'} "
                f"promoted after approval.{detail} "
                "The previous model is kept — tap Roll back in the "
                "panel if it behaves worse.")
    if event == "refused":
        why = "; ".join((gate_report or {}).get("reasons", []) or ["gate did not pass"])
        return f"Learn on its own: new model NOT installed — {why} Running model unchanged."
    if event == "failed":
        return ("Learn on its own: cycle failed at "
                f"{state.get('last_error') or 'an unknown step'}. "
                "Running model unchanged, nothing installed.")
    if event == "rolled_back":
        return "Learn on its own: rolled back to the previous model."
    if event == "signed_in":
        return f"Learn on its own: signed in to Kaggle as {username}."
    if event == "signed_out":
        return "Learn on its own: signed out of Kaggle; key wiped."
    return f"Learn on its own: {event}."
