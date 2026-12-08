"""Read-only sidebar panel, served through Home Assistant Ingress.

Owner decision (2026-10-24): this add-on originally shipped with no
web surface at all. The owner explicitly chose a Home Assistant
sidebar page — live view, events, snapshots, system health — so this
module exists, in the narrowest shape that delivers it:

- Ingress only. config.yaml publishes NO host port; the only way in
  is Home Assistant's authenticated Ingress proxy (the viewer must
  already be logged in to Home Assistant). The server binds the
  container interface because the Supervisor proxy connects to the
  container directly; nothing is exposed on the network.
- Read-only, with owner-approved exceptions (v1.5.2, amended
  v1.5.4). The page shows what the detector sees and has seen:
  the latest frame, presence per class, the event list, saved
  snapshots, and health counters. The writes it accepts are
  the POST routes implemented in the handler below (the
  original three — /settings, /answer and /model/download —
  plus the token-guarded additions listed further down and
  added since: diagnostics, feeding, Learn, cage-object,
  camera-shift, object-move and check-now routes), all
  fenced by the per-boot form token the page itself was
  served with (anything else, any verb, gets 403/405). No
  route count is stated here on purpose: the handler's
  do_POST dispatch is the authoritative list.
  Since v1.5.5 the status JSON also carries the current token —
  the same Ingress-authenticated channel as the page — because
  the token dies at every restart (and every settings save
  restarts the app): an open page refreshes its token from each
  status tick instead of losing every button. The fence is
  unchanged; only the current token is ever accepted:
  POST /settings — the settings form, whose parsed values go to
  ONE callback the caller supplies, which saves this add-on's
  OWN options through the Supervisor (app/selfconfig.py);
  POST /answer — one verdict (Yes / No / drawn box) on one
  picture (an uncertain frame, the latest snapshot, or a
  frozen live frame), filed with its picture as a training
  lesson by app/feedback.py, which also removes an answered
  uncertain frame from the uncertain dir so it is never
  asked twice; and
  POST /model/download — fetch the pinned profile-#1 model
  (app/model_download.py: one fixed GitHub-release URL,
  SHA-256-verified before it lands, into the app's own share
  folder — no user-supplied URL or filename, ever). Verdicts
  are TRAINING DATA ONLY: they never reach detection, presence,
  or the running model. Nothing else can be written, and
  detection-only toward the home is unchanged.
  Later additions, same fence (token-guarded, panel-owned
  data only): diagnostics/feeding writes, and the Kaggle
  login writes — POST /api/learn/signin (saves ONLY the
  add-on's own learn_kaggle_username / learn_kaggle_api_key
  options) and POST /api/learn/logout (wipes them), both
  through the same Settings writer path. POST
  /api/learn/test is not a write at all: it tests the typed
  credentials and saves nothing. The Kaggle key is never
  logged, never returned by any endpoint, and never stored
  in PanelState — only the masked "set" marker is.
- No other path to action. Beyond that callback the handler is
  handed a PanelState (plain data the worker updates each cycle)
  and nothing else: no API client, no publisher, no config object.
  An HTTP request cannot reach any other behaviour in the add-on.
- Optional live view. Since v1.11.0 the live view comes from
  the SAME source as detection, and since v1.12.0 that source
  is an explicit choice (``source_mode`` in Settings): in
  direct_rtsp mode one shared ffmpeg session
  (app/rtsp_source.py) opens the camera's RTSP URL
  (``live_stream_url``) once and demuxes it into detection
  frames, the panel live view (served by /live.mjpg inside
  this Ingress-only server), and the audio track — the camera
  pays one of its two stream slots; in home_assistant_camera
  mode the live view is the same held-open HA MJPEG stream
  detection holds (app/hastream.py, viewer-gated). There is
  no silent fallback between sources: when the chosen source
  does not answer, status() reports live_mode "snapshots"
  and the page falls back to the newest scan pictures and
  says so. A blank URL (RTSP mode) or no camera chosen yet
  (HA mode) means no source at all — the panel says so and
  detection waits. status() carries live_source ("rtsp" /
  "ha" / None) and live_mode ("live" / "snapshots" /
  "none") so the page can label which picture it is showing;
  the v1.7.1 detection overlay (solid / dashed-maybe /
  nothing, frame-paired, with the "from the <time> check"
  caption on stream surfaces) rides both sources unchanged.
- PC health + settings (v1.5.2). status() also carries best-effort
  host stats from app/sysstats.py (CPU, temperature, memory, load,
  GPU where the host exposes it — None renders as "not available",
  never an invented number) and the resolved settings dict the
  caller hands in, with credential values ALREADY masked by the
  caller (app/main.py) — this module never sees a secret value.
- Update banner (v1.5.2). When the caller's checker (app/
  selfconfig.py reading the add-on's own Supervisor info) reports
  a newer version waiting, status() carries it and the page shows
  a banner LINKING to the app's own page in Home Assistant, where
  the real Update button lives. An add-on cannot update itself —
  the Supervisor blocks it — so the panel never tries; the banner
  is a signpost, not an installer.
- Grouped settings menus (v1.5.3; five menus since v1.10.4 —
  the "Detection", "Zones & behaviour" and "AI model" menus
  went away then, the owner's call: their options stay in the
  add-on's options and keep working, just not editable in the
  panel — same fence as the "Live view & panel" menu that
  went away in v1.9.4).
  The settings form's fields are grouped into collapsible
  menus purely for presentation: one form, one Save button,
  pure client-side show/hide, and the save flow, token,
  validation and Supervisor write are exactly as in v1.5.2.
- "Teach the AI" spot (v1.5.3 as a settings menu; since
  v1.5.4 its OWN section on the page, on the
  owner's placement ruling — not inside the settings menus
  and not inside the settings form; since v1.10.1 it sits
  before Zones, with Settings at the very bottom). It holds two things:
  the "What to look for" chooser and the ask spot (below).
  The chooser renders model_path as a dropdown of the model
  files actually present in the app's model folder
  (PanelState's model_dir, scanned display-only by
  _scan_model_files: *.onnx / *.ncnn.param in the folder and
  one level of subfolders), plus "None — motion only"; with
  no files present the raw text field stays as a fallback and
  the spot says plainly that there are none. Under it,
  read-only plain-words status: the running app's real
  detector mode and the class names read from the configured
  model's labelmap (_model_class_names — explicit
  labelmap_path or derived from the model path; unreadable
  means "class names unavailable", never a guess). The
  chooser is its own mini-form posting to the same
  POST /settings with a scope marker: the handler then parses
  ONLY model_path, and a settings-form save skips model_path
  when it is absent — neither form can wipe the other's
  values (the parser's fabricate-a-value-for-a-missing-field
  behaviour is exactly what the markers fence off). The
  "AI model" settings menu keeps only the advanced
  model_sha256 / labelmap_path text fields. The scan and the
  labelmap read write nothing.
- Ask spot (v1.5.4; live-first since v1.6.0). In the same
  bottom "Teach the AI" section, a card titled "Is this
  __PET_NAME__?" asks about a picture, with the lesson counts
  beneath. Since v1.6.0 the section OPENS with the live view
  (below) and the ask sits directly under the live picture,
  about what is in the live view right now when the running
  detector's current best candidate is in the unsure band
  (the worker hands the panel that candidate — box, label,
  confidence — through PanelState each cycle, the same way
  it hands presence; no candidate, no box and no question —
  nothing is faked). Still pictures are served at /uncertain/<name>
  (and snapshots at /snapshots/<name>) under the same
  traversal discipline (basename only, resolved inside the
  dir, 404 otherwise). Answers post to POST /answer under
  the same per-boot form token as /settings;
  app/feedback.py files them as training lessons. Honest
  empty states: nothing to ask says so, and with AI
  detection off the card says the ask spot needs it on —
  the page never fakes a question. The card is rebuilt only
  when what it shows changes, so the 3-second refresh
  cannot yank a picture mid-answer.
- Teach list (v1.9.0). The unanswered uncertain stills are a
  full LIST inside the Teach the AI section (replacing the
  v1.6.0 review strip — subsumed, not duplicated): every
  waiting picture, newest first, one row per picture with a
  comfortably sized thumbnail, its time, and what the app
  thought — the AI confidence when the AI is on (the same
  honest caption rule as the ask card, v1.5.5), the "from
  motion" label when it is not. The list count and the
  System tile's "Frames to label" count are the SAME number
  from the SAME source (status() derives both from
  ask_status()'s awaiting count). Tapping a row focuses the
  EXISTING ask on that picture (all three answers, the same
  POST /answer filing — no second verdict path); answering
  removes the row and refreshes the counts on the next tick
  without a page reload, under the same rebuild-only-on-
  change discipline as the ask card, so a picture is never
  yanked mid-answer. When nothing waits, the list says so
  plainly. ANY snapshot in the panel's Snapshots gallery can
  be taught from too (v1.9.0, generalising the v1.6.0
  latest-snapshot ask): each snapshot carries a "Teach"
  button that focuses the same ask on that snapshot; the
  lesson is filed as a COPY through the same /answer path
  (source "snapshot", so verdicts.jsonl's source_frame marks
  it) and the snapshot itself stays on disk but leaves the Teach gallery queue (v1.12.19).
- Lessons list (v1.9.0). Under the teach list, a read-only
  "Lessons you've given" list: the newest lessons from
  app/feedback.py's list_lessons (verdicts.jsonl + the filed
  pictures), newest first, capped at feedback.LESSONS_CAP
  with a "Showing latest N of X lessons" line when there
  are more. Each row: the filed picture's thumbnail (served
  at /lessons/<verdict>/<name> under the same membership
  discipline — the name must be a lesson the store reports),
  the verdict in plain words (Yes / No / Boxed), and when it
  was given. Display only: there is NO undo and no new
  write of any kind — the write count is unchanged. When no
  lessons exist yet, the list says so plainly.
- Full app report (v1.9.0). The plain-text whole-app
  report (PanelState.full_report: detector + model
  SHA-256 from disk, camera, presence/activity, zones,
  counts, all non-secret settings, PC health, MQTT
  configuration, and the problems the app knows about) is
  the first section of the diagnostics bundle. The
  panel's one support control — Settings → Help & support
  → "Copy support report" — runs the checks fresh, then
  copies that bundle to the clipboard, so the owner can
  paste it to his AI for a check; the same card offers
  the bundle as a file download instead. GET /api/report
  stays server-side for compatibility — a read like
  /api/status on the same Ingress-authenticated channel.
  Nothing is posted anywhere; password-kind settings
  print "set" / "not set" only, the form token is never
  included, and a section the panel cannot fill says so.
- Draw the box (v1.6.0). The ask's third answer — "He's
  there — draw the box" — opens a draw mode on a STILL:
  for a live question the current live frame is frozen
  server-side (GET /liveframe.jpg hands out that one frozen
  frame and its freeze id; the save must present the same
  id, so a lesson can never be filed against a different
  moment than the one drawn on), for a still the photo
  itself.
  Live AI ask (v1.12.21): when the live AI spots the animal — a threshold-passing
  bearded_dragon detection, or an unsure-band live candidate — the Teach ask
  spot asks "Is this __PET_NAME__?" about the live view right now, with That's __PET_NAME__ /
  No / He's there — draw the box. It does not wait for an uncertain still.
  One ask per live moment: answering a live ask suppresses it until the animal
  leaves the live view and returns, so a continuing presence never spams
  an ask every scan tick. The owner drags a rectangle (mouse or touch),
  can redraw, then saves; app/feedback.py files the picture
  under feedback/boxed/ with a YOLO label file holding the
  box (class 0, centre/size fractions). A plain "No" files
  an empty label file beside the picture, so negatives are
  training-ready too. Snapshot lessons are COPIES — the
  snapshot itself stays on disk but leaves the Teach gallery queue (v1.12.19). Training data
  only, exactly like Yes/No: nothing here reaches live
  detection.
- Show the detection (v1.7.1). The panel HOME hero picture
  and the Teach live card both draw the worker's detections
  on the picture: every detection at/above the working
  threshold as a solid box with a "label · N%" chip, and —
  only when nothing passed — the best unsure-band candidate
  as a dashed amber "maybe · N%" box; nothing seen, no box.
  PanelState carries the detections list and the unsure
  candidate WITH the frame they were computed from (stored
  atomically in update(); a newer frame handed in without
  them clears them, so a box never lands on a frame it was
  not computed from). On stream surfaces the moving picture
  is newer than any scan, so the overlay carries a
  "from the <time> check" caption — the app scans stills
  every scan_interval and never fakes continuous tracking.
  Presence tiles and the overlay come from the same cycle's
  detections in the worker, so they always agree.
- Zones drawer (v1.6.0; Zones v2 in v1.7.0). Its OWN
  section, "Zones" — not inside Settings. The newest live
  frame (a frozen grab from the same live view; the
  section's hint says so) or, when no live frame is
  available, the newest snapshot is shown large with every
  zone drawn over it as a filled, labelled outline.
  v1.7.0, on the owner's ruling ("you can't delete what's
  on the screen… you should be able to draw a line out of
  what stuff is… I should be able to mark rocks and logs"):
  any zone can be REMOVED (a classic becomes unset and can
  be drawn again; a custom mark disappears), the owner can
  ADD unlimited custom marks under their own names, and a
  zone can be drawn as a Rectangle (drag) or an Outline
  (tap points around the thing, tap the first point again
  or Finish to close). All zones live in ONE new option,
  zones_json (app/config.py parses/validates it and keeps
  the three classic options in sync — bounding rect per
  classic, [] when removed — so the activity tracker reads
  the same rectangles as always; custom marks are labels
  on the picture only and the section's hint says so).
  When zones_json is empty the drawer seeds from the
  classic options, so a stored calibration loads intact;
  a malformed zones_json never crashes the panel — the
  status falls back to that seed and logs it. "Save zones"
  posts through the EXISTING POST /settings endpoint as
  its own scoped form (_form=zones, only zones_json — no
  new endpoint, no new write). The settings form in turn
  does not render the zone keys or zones_json at all (the
  owner's draw-only ruling: no numbers for zones are shown
  or typed in the settings menus) and the server-side parse
  skips them when absent, the same fabrication fence as
  model_path: neither form can wipe the other's values.
  With no picture at all the section says so plainly and
  offers no drawing. The writer's usual validation
  (config.validate_config, zones_json structure included)
  is the final check before any write, exactly as for any
  settings save.
- Model download (v1.5.4). When the model folder holds no
  model files, the Teach the AI spot offers one button —
  "Download the model" — instead of asking the owner to
  copy files by hand. It posts to POST /model/download under
  the same form token; the caller-supplied downloader
  (app/model_download.py) fetches the pinned release file,
  verifies its SHA-256, and only then does the model (and its
  labelmap) land in the share folder. The 200 response carries
  the refreshed model-file list and the page rebuilds the spot
  so the chooser appears with the model in it, no manual
  reload. Failures return one honest message for the page;
  the specific reason is logged server-side only.
- Standard library only; no new dependencies.

PanelState is updated by the worker in main.py; PanelServer runs it
on a background thread alongside the scan loop.
"""
from __future__ import annotations

import glob
import hashlib
import base64
import hmac
import html as _html
import json
import logging
import os
import re
import secrets
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse

import cage_objects
import learner_download
import camera_shift
import object_move
import object_suggest
import feedback
import qrencode
import kaggle_cycle
import learn
from camera_resolve import AUTO_REMOVED_MESSAGE, NO_CAMERA_MESSAGE
from config import (ConfigError, parse_zones_json,
                    seed_zones_from_classics, sync_classic_zones,
                    zones_json_dumps)
from diagnostics import in_quiet_hours
from hero_art import hero_jpeg
from http_jpeg_source import redact_url_credentials
from model_download import EXPECTED_SHA256
from selfconfig import CLEAR_PASSWORD
from sysstats import SysStats

log = logging.getLogger("animal_detector.panel")

_SNAP_NAME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpg|jpeg|png)$", re.IGNORECASE)

#: Model files the "What to look for" chooser offers (v1.5.3):
#: ONNX models and NCNN param files. The .ncnn.bin half is never
#: offered on its own — it is not a selectable model by itself.
_MODEL_SUFFIXES = (".onnx", ".ncnn.param")


#: Live MJPEG stream (v1.12.5): how long the stream may go
#: without a NEW frame before it re-sends the last one, and
#: how long a stalled viewer may block a write. The worker's
#: reader stalls on every RTSP reconnect (backoff up to 60s
#: plus the connect wait), and during that gap _stream_live
#: used to write nothing at all — an idle connection a proxy
#: (Ingress) or a phone browser is free to kill, and the
#: page then had to rebuild the stream from scratch. A
#: keepalive part every 2s of silence keeps bytes flowing
#: through any gap (the part is the newest real frame, never
#: an invented one). The send timeout bounds a viewer that
#: stopped draining: without it one wedged phone held its
#: handler thread forever.
_LIVE_KEEPALIVE_S = 2.0
_LIVE_SEND_TIMEOUT_S = 30.0


#: Full app report (v1.9.0). Settings whose values are secrets:
#: the report prints "set" / "not set" for these, never the
#: value — the same two keys app/main.py masks before the panel
#: ever sees them (PANEL_SECRET_KEYS there); the report re-masks
#: in depth, and any other key whose name smells like a secret
#: (password / token / secret) gets the same treatment.
_REPORT_SECRET_KEYS = ("mqtt_password", "live_stream_url",
                       "learn_kaggle_api_key")

#: Diagnostics bundle size guard (v1.12.32 hub): a bundle is tens
#: of KB of text. Anything over this is a sign a log, model or
#: snapshot leaked in, and the bundle is refused, not truncated.
_DIAGNOSTICS_BUNDLE_MAX_BYTES = 512 * 1024


def _redact_bundle_text(text: str, secret_values) -> str:
    """Final redaction pass over an assembled bundle.

    Defence in depth only — source reports must already redact
    themselves (their individual Copy buttons bypass this pass).
    Exact secret values are replaced, URL userinfo is replaced,
    and any form_token field line is dropped entirely.
    Ordinary credential-free URLs pass through unchanged.
    """
    out = str(text)
    for value in secret_values:
        if isinstance(value, str) and len(value) >= 4:
            out = out.replace(value, "***")
    out = re.sub(r"(https?://)[^:/\s@]+(?::[^@\s]*)?@",
                 r"\1***@", out)
    kept = []
    for line in out.splitlines():
        if re.search(r"form_token\s*[:=]", line, re.IGNORECASE):
            continue
        kept.append(line)
    out = "\n".join(kept)
    return out + "\n" if text.endswith("\n") else out


def _sha256_file(path: str) -> str | None:
    """SHA-256 of one file, or None when it cannot be read.

    The report fingerprints the configured model file from disk
    rather than trusting a stored hash — a file that is absent
    or unreadable is "unavailable", never an invented hash."""
    try:
        digest = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _crash_report_names(directory: str | None) -> list[str] | None:
    """Names of crash reports in ``directory``.

    Names only — the report never reads a crash file's
    contents. None when no folder was given or it cannot
    be listed."""
    if not directory:
        return None
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return None
    return [name for name in names
            if name.startswith("crash_")
            and (name.endswith(".log") or name.endswith(".reported"))]


def _scan_model_files(root: str | None) -> list[dict]:
    """Model files in ``root`` and its subfolders one level deep.

    Display-only: a listing, never a write. Returns
    [{"name": file name, "path": full path}] sorted by name; a
    missing or unreadable folder is simply an empty list.
    """
    if not root:
        return []
    found: list[dict] = []

    def _add_dir(dirpath: str) -> None:
        try:
            names = sorted(os.listdir(dirpath))
        except OSError:
            return
        for name in names:
            full = os.path.join(dirpath, name)
            if os.path.isfile(full) \
                    and name.lower().endswith(_MODEL_SUFFIXES):
                found.append({"name": name, "path": full})

    _add_dir(root)
    try:
        entries = sorted(os.listdir(root))
    except OSError:
        return found
    for name in entries:
        full = os.path.join(root, name)
        if os.path.isdir(full):
            _add_dir(full)
    found.sort(key=lambda item: (item["name"].lower(), item["path"]))
    return found


def _read_labelmap_names(path: str) -> list[str] | None:
    """Class names from ONE labelmap file, or None if unreadable.

    Same file shapes app/detector.py's load_labelmap accepts —
    ``0 name`` indexed lines or plain one-name-per-line — parsed
    here with the standard library only (the panel never imports
    the detector). A file that cannot be read or does not parse
    is None: the page then says the names are unavailable, and
    nothing is ever guessed.
    """
    try:
        with open(path, encoding="utf-8") as fh:
            lines = fh.read().splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    indexed: dict[int, str] = {}
    plain: list[str] = []
    for line in lines:
        s = line.strip()
        if not s or s.startswith("#"):
            continue
        parts = s.split(None, 1)
        if parts[0].isdigit() and len(parts) == 2:
            indexed[int(parts[0])] = parts[1].strip()
        else:
            plain.append(s)
    if indexed and plain:
        return None
    if indexed:
        if sorted(indexed) != list(range(len(indexed))):
            return None
        return [indexed[i] for i in range(len(indexed))]
    if plain:
        return plain
    return None


def _model_class_names(model_path: str, labelmap_path: str) -> list[str] | None:
    """What the configured model looks for, from its labelmap.

    An explicit ``labelmap_path`` wins and is the only file tried
    (mirroring the detector). Otherwise the labelmap is derived
    from the model path the same way the app's NCNN paths are
    derived (same folder, same stem): ``<stem>.txt``, then a
    ``labelmap.txt`` in the model's folder. None when no model
    is configured or no candidate can be read.
    """
    # v1.12.27 dragon-only: the labelmap on disk still lists both
    # model classes (it must, or the detector refuses to load),
    # but the panel only ever shows the tracked class. The model
    # file itself still outputs a lamp class until a dragon-only
    # retrained model replaces it; lamp detections are dropped
    # in main.py, so this list and the detection layer agree.
    def _tracked(names):
        return ([n for n in names if n != "heating_lamp"]
                if names is not None else None)
    labelmap_path = (labelmap_path or "").strip()
    if labelmap_path:
        return _tracked(_read_labelmap_names(labelmap_path))
    model_path = (model_path or "").strip()
    if not model_path:
        return None
    lowered = model_path.lower()
    if lowered.endswith(".onnx"):
        stem = model_path[:-len(".onnx")]
    elif lowered.endswith(".ncnn.param"):
        stem = model_path[:-len(".ncnn.param")]
    else:
        stem = os.path.splitext(model_path)[0]
    candidates = [
        stem + ".txt",
        os.path.join(os.path.dirname(model_path), "labelmap.txt"),
        # The download-written labelmap (model_download.py
        # writes bearded_dragon.txt beside the model, never
        # stem.txt/labelmap.txt) — without this, a v3 file
        # with an empty labelmap_path reports 'classes
        # unavailable' even though the map is on disk.
        os.path.join(os.path.dirname(model_path), "bearded_dragon.txt"),
    ]
    for candidate in dict.fromkeys(candidates):
        names = _read_labelmap_names(candidate)
        if names is not None:
            return _tracked(names)
    return None

_PAGE_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Bearded Dragon Detector</title>
<style>
  /* Premium reptile-monitor look (v1.12.61 redesign): dark
     charcoal base, warm sand and terracotta accents, restrained
     amber highlights, flat colour with soft shadows and no
     decorative effects. The panel still speaks Home
     Assistant's own theme variable names (page / card
     background, primary / secondary text, dividers), so the
     structure follows HA conventions; the VALUES are now the
     app's own warm palette — charcoal in the dark scheme, warm
     paper in the light scheme — chosen by prefers-color-scheme.
     (Served through HA Ingress the page is a standalone
     document, so it cannot inherit the HA frontend's variables
     directly; the values below are what it renders with.)
     Type is Inter, vendored as a subsetted @font-face below
     (SIL Open Font License 1.1) — no external requests; the
     panel stays fully self-contained and offline. Detection
     overlay colours (mint = detected, amber dashed = maybe)
     are a functional code, unchanged since v1.7.1. */
  @font-face { font-family: "Inter"; font-style: normal;
        font-weight: 100 900; font-display: swap;
        src: url("data:font/woff2;base64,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") format("woff2"); }
  :root { color-scheme: light dark;
          --primary-background-color: #f6f1e6;
          --secondary-background-color: #fffdf7;
          --card-background-color: #fffdf8;
          --primary-text-color: #2b241a;
          --secondary-text-color: #7d705c;
          --divider-color: #e3d8c2;
          --primary-color: #b9552f;
          --accent-color: #c47f1d;
          --success-color: #3e7d3a;
          --warning-color: #b57e14;
          --error-color: #b23a2e;
          --mint: #63e6a4; --amber: #f0b95c;
          --shadow-card: 0 1px 2px rgba(59, 42, 20, .07), 0 4px 14px rgba(59, 42, 20, .05);
          --shadow-hero: 0 2px 6px rgba(59, 42, 20, .12), 0 14px 34px rgba(59, 42, 20, .14);
          --ink: var(--primary-text-color); --dim: var(--secondary-text-color);
          --card: var(--card-background-color); --line: var(--divider-color); }
  @media (prefers-color-scheme: dark) {
    :root { --primary-background-color: #131110;
            --secondary-background-color: #1e1a15;
            --card-background-color: #27221b;
            --primary-text-color: #f3ecdc;
            --secondary-text-color: #a89e8c;
            --divider-color: rgba(238, 226, 199, .13);
            --primary-color: #d97757;
            --accent-color: #e8a33d;
            --success-color: #7bc47f;
            --warning-color: #f0b95c;
            --error-color: #e88a75;
            --shadow-card: 0 1px 2px rgba(0, 0, 0, .4), 0 6px 18px rgba(0, 0, 0, .26);
            --shadow-hero: 0 2px 8px rgba(0, 0, 0, .5), 0 18px 44px rgba(0, 0, 0, .42); } }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 20px 18px 28px; color: var(--primary-text-color);
         background: var(--primary-background-color);
         min-height: 100vh; font-size: 14px;
         font-family: "Inter", system-ui, -apple-system, "Segoe UI", Roboto,
         sans-serif; line-height: 1.45; }
  .wrap { max-width: 1120px; margin: 0 auto; }
  .updatebanner { display: none; align-items: center; justify-content: space-between;
        gap: 10px; background: var(--secondary-background-color);
        border: 1px solid var(--divider-color); color: var(--warning-color);
        border-radius: 12px; padding: 12px 16px; margin-bottom: 14px; font-weight: 600;
        box-shadow: var(--shadow-card); }
  .updatebanner a { padding: 8px 14px; border-radius: 999px;
        background: transparent; color: var(--primary-color);
        border: 1px solid var(--divider-color); text-decoration: none;
        font-weight: 700; white-space: nowrap; }
  header { display: flex; align-items: center; justify-content: space-between;
           gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
  h1 { font-size: 24px; margin: 0; letter-spacing: .2px; font-weight: 750; }
  h1 .accent { color: var(--primary-color); }
  .subtitle { color: var(--secondary-text-color); font-size: 13px; margin-top: 2px; }
  .headpills { display: flex; gap: 8px; align-items: center; }
  .verpill { display: inline-flex; align-items: center; padding: 5px 12px;
        border-radius: 999px; font-size: 12.5px; font-weight: 600;
        background: var(--secondary-background-color);
        color: var(--primary-text-color); border: 1px solid var(--divider-color); }
  /* The pill carries a hidden attribute until the update
     check reports a version — but display:inline-flex above
     overrides hidden's display:none, so without this rule
     it shows as an empty pill outline (seen in the 1.10.1
     preview, where no update checker runs). */
  .verpill[hidden] { display: none; }
  /* Tabs (v1.12.2): the top bar is a real tab bar — one
     section visible at a time, right under the bar. It
     sticks to the top while the tab's content scrolls, so
     Settings is always one tap away, never a scroll down
     the page. The active tab is solid primary colour. */
  .tabbar { display: flex; gap: 8px; flex-wrap: wrap; margin: 0 0 14px;
        position: sticky; top: 0; z-index: 10;
        background: color-mix(in srgb, var(--primary-background-color) 88%, transparent);
        -webkit-backdrop-filter: blur(10px); backdrop-filter: blur(10px);
        border-bottom: 1px solid var(--divider-color);
        padding: 8px 0; }
  .tabbar .tabbtn { display: inline-flex; align-items: center; min-height: 44px;
        padding: 8px 15px; border-radius: 999px; font-size: 13px; font-weight: 600;
        border: 1px solid var(--divider-color);
        background: var(--card-background-color);
        box-shadow: var(--shadow-card);
        color: var(--primary-color); cursor: pointer; font-family: inherit; }
  .tabbar .tabbtn.active { background: var(--primary-color);
        border-color: var(--primary-color); color: #fff; }
  /* Tab icons (v1.12.61): Lucide glyphs (ISC licence) as CSS
     masks on a ::before chip. Markup, ids and data-tab hooks
     are unchanged; the glyph takes the button's currentColor
     (terracotta on the card, white on the active pill). A
     browser without mask support shows the text label only,
     exactly as before. */
  .tabbar .tabbtn::before { content: ""; flex: none; width: 17px; height: 17px;
        margin-right: 8px; background: currentColor;
        -webkit-mask: var(--tabicon) center / contain no-repeat;
        mask: var(--tabicon) center / contain no-repeat; }
  .tabbar .tabbtn[data-tab="live"] { --tabicon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22%23fff%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E%3Cpath%20d%3D%22M16.75%2012h3.632a1%201%200%200%201%20.894%201.447l-2.034%204.069a1%201%200%200%201-1.708.134l-2.124-2.97%22%20%2F%3E%20%3Cpath%20d%3D%22M17.106%209.053a1%201%200%200%201%20.447%201.341l-3.106%206.211a1%201%200%200%201-1.342.447L3.61%2012.3a2.92%202.92%200%200%201-1.3-3.91L3.69%205.6a2.92%202.92%200%200%201%203.92-1.3z%22%20%2F%3E%20%3Cpath%20d%3D%22M2%2019h3.76a2%202%200%200%200%201.8-1.1L9%2015%22%20%2F%3E%20%3Cpath%20d%3D%22M2%2021v-4%22%20%2F%3E%20%3Cpath%20d%3D%22M7%209h.01%22%20%2F%3E%3C%2Fsvg%3E"); }
  .tabbar .tabbtn[data-tab="presence"] { --tabicon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22%23fff%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E%3Ccircle%20cx%3D%2211%22%20cy%3D%224%22%20r%3D%222%22%20%2F%3E%20%3Ccircle%20cx%3D%2218%22%20cy%3D%228%22%20r%3D%222%22%20%2F%3E%20%3Ccircle%20cx%3D%2220%22%20cy%3D%2216%22%20r%3D%222%22%20%2F%3E%20%3Cpath%20d%3D%22M9%2010a5%205%200%200%201%205%205v3.5a3.5%203.5%200%200%201-6.84%201.045Q6.52%2017.48%204.46%2016.84A3.5%203.5%200%200%201%205.5%2010Z%22%20%2F%3E%3C%2Fsvg%3E"); }
  .tabbar .tabbtn[data-tab="teach"] { --tabicon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22%23fff%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E%3Cpath%20d%3D%22M21.42%2010.922a1%201%200%200%200-.019-1.838L12.83%205.18a2%202%200%200%200-1.66%200L2.6%209.08a1%201%200%200%200%200%201.832l8.57%203.908a2%202%200%200%200%201.66%200z%22%20%2F%3E%20%3Cpath%20d%3D%22M22%2010v6%22%20%2F%3E%20%3Cpath%20d%3D%22M6%2012.5V16a6%203%200%200%200%2012%200v-3.5%22%20%2F%3E%3C%2Fsvg%3E"); }
  .tabbar .tabbtn[data-tab="zones"] { --tabicon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22%23fff%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E%3Cpath%20d%3D%22M3%207V5a2%202%200%200%201%202-2h2%22%20%2F%3E%20%3Cpath%20d%3D%22M17%203h2a2%202%200%200%201%202%202v2%22%20%2F%3E%20%3Cpath%20d%3D%22M21%2017v2a2%202%200%200%201-2%202h-2%22%20%2F%3E%20%3Cpath%20d%3D%22M7%2021H5a2%202%200%200%201-2-2v-2%22%20%2F%3E%3C%2Fsvg%3E"); }
  .tabbar .tabbtn[data-tab="settings"] { --tabicon: url("data:image/svg+xml,%3Csvg%20xmlns%3D%22http%3A%2F%2Fwww.w3.org%2F2000%2Fsvg%22%20viewBox%3D%220%200%2024%2024%22%20fill%3D%22none%22%20stroke%3D%22%23fff%22%20stroke-width%3D%222%22%20stroke-linecap%3D%22round%22%20stroke-linejoin%3D%22round%22%3E%3Cpath%20d%3D%22M9.671%204.136a2.34%202.34%200%200%201%204.659%200%202.34%202.34%200%200%200%203.319%201.915%202.34%202.34%200%200%201%202.33%204.033%202.34%202.34%200%200%200%200%203.831%202.34%202.34%200%200%201-2.33%204.033%202.34%202.34%200%200%200-3.319%201.915%202.34%202.34%200%200%201-4.659%200%202.34%202.34%200%200%200-3.32-1.915%202.34%202.34%200%200%201-2.33-4.033%202.34%202.34%200%200%200%200-3.831A2.34%202.34%200%200%201%206.35%206.051a2.34%202.34%200%200%200%203.319-1.915%22%20%2F%3E%20%3Ccircle%20cx%3D%2212%22%20cy%3D%2212%22%20r%3D%223%22%20%2F%3E%3C%2Fsvg%3E"); }
  /* A hidden tab pane never shows, whatever the theme
     sets for display (same [hidden] lesson as .verpill). */
  .tabpane[hidden] { display: none; }
  .herochips { position: absolute; right: 12px; bottom: 12px; display: flex;
        gap: 8px; flex-wrap: wrap; justify-content: flex-end;
        max-width: 70%; pointer-events: none; }
  .herochips .hchip { padding: 6px 12px; border-radius: 999px; font-size: 12.5px;
        font-weight: 600; background: rgba(17,14,10,.74); color: #fff;
        backdrop-filter: blur(6px); }
  h2 { font-size: 15px; font-weight: 600; color: var(--primary-text-color);
       margin: 28px 0 12px; scroll-margin-top: 12px; }
  /* Section marker (v1.12.61): a small amber square before
     every section heading — restrained amber, same rhythm
     on every tab. Pure decoration; heading text untouched. */
  h2::before { content: ""; display: inline-block; width: 8px; height: 8px;
        border-radius: 2px; background: var(--accent-color);
        margin-right: 9px; vertical-align: 2px; }
  h3 { font-size: 14px; font-weight: 700; color: var(--primary-text-color);
        margin: 18px 0 8px; }
  .badge { display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px;
           border-radius: 999px; font-size: 12.5px; font-weight: 600;
           background: var(--secondary-background-color);
           color: var(--success-color); border: 1px solid var(--divider-color); }
  .badge.bad { color: var(--error-color); }
  .badge.warn { color: var(--warning-color); }
  .badge .dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; }
  .sub { color: var(--secondary-text-color); font-size: 13px; }
  .hero { position: relative; border-radius: 16px; overflow: hidden;
          background: #000; border: 1px solid var(--divider-color);
          box-shadow: var(--shadow-hero);
          min-height: 200px; }
  .artbanner { margin: 0 0 12px; border-radius: 12px; overflow: hidden;
               border: 1px solid var(--divider-color); }
  .artbanner img { width: 100%; height: 72px; object-fit: cover; display: block; }
  .hero img { width: 100%; display: block; }
  .hero .noframe { padding: 64px 16px; text-align: center;
                   color: var(--secondary-text-color); background: #1a1712; }
  /* Small badge (owner request): the mode pill ("Latest
     frame" / LIVE) sat big in the picture corner and
     blocked the view — padding and line-height shrink so
     the pill is roughly half its old footprint (~30px
     tall to ~19px). The text stays at the panel's 12px
     legibility floor (pinned by the redesign tests), so
     the shrink comes from the padding, not the letters.
     Same component on both hero pills; the status dot
     keeps its own 8px size, the corner anchoring is
     unchanged, and the picture is NOT resized (an
     earlier misread of the request shrank the picture —
     corrected by the owner). */
  .chip { position: absolute; top: 12px; display: inline-flex; align-items: center;
          gap: 5px; padding: 2px 8px; border-radius: 999px; font-size: 12px;
          line-height: 1.25;
          font-weight: 600; background: rgba(17,14,10,.74); color: #fff;
          backdrop-filter: blur(6px); }
  .chip.left { left: 12px; } .chip.right { right: 12px; }
  .chip .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--mint);
               animation: pulse 1.6s infinite; }
  @keyframes pulse { 0% { opacity: 1; } 50% { opacity: .35; } 100% { opacity: 1; } }
  .hero-meta { display: flex; justify-content: space-between; gap: 8px;
               margin-top: 8px; color: var(--secondary-text-color); font-size: 12.5px; }
  /* Camera status row (v1.10.1): a proper status row under
     the live view — dot + words + Retry button — not a small
     grey line. The dot's colour always agrees with the words:
     green = connected/OK, amber = discovering/connecting
     (unsure), red = unreachable/failed. */
  .camerarow { display: flex; flex-wrap: wrap; gap: 8px 12px;
        align-items: center; margin-top: 12px; padding: 12px 14px;
        background: var(--card-background-color);
        box-shadow: var(--shadow-card);
        border: 1px solid var(--divider-color); border-radius: 12px; }
  .camerarow .dot { width: 10px; height: 10px; border-radius: 50%;
        background: var(--warning-color); flex: none; }
  .camerarow .dot.ok { background: var(--success-color); }
  .camerarow .dot.bad { background: var(--error-color); }
  .camerarow #camerasource { font-size: 14px; font-weight: 600;
        color: var(--primary-text-color); }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
           gap: 14px; }
  .card { background: var(--card-background-color);
          border: 1px solid var(--divider-color); border-radius: 16px; padding: 18px;
          box-shadow: var(--shadow-card); }
  .card .name { font-size: 13px; color: var(--secondary-text-color); text-transform: capitalize; }
  .card .verdict { font-size: 21px; font-weight: 700; margin: 3px 0 8px; }
  .present { color: var(--success-color); } .absent { color: var(--warning-color); }
  .bar { height: 8px; border-radius: 99px; background: var(--divider-color); overflow: hidden; }
  .bar i { display: block; height: 100%; border-radius: 99px;
           background: var(--success-color); }
  /* Live noise bar + graph (Audio & handling only): one bar and
     one small history graph, rendered inside #audio only — never
     on the Live hero and never on a snapshot/JPEG picture. */
  .noise-bar { height: 14px; border-radius: 99px;
               background: var(--divider-color); overflow: hidden;
               margin: 8px 0; }
  .noise-bar { position: relative; }
  .noise-bar i { display: block; height: 100%; border-radius: 99px;
                 background: var(--success-color); }
  .noise-threshold { position: absolute; top: 0; bottom: 0; width: 2px;
                     background: var(--warning-color); }
  .noise-graph { display: flex; align-items: flex-end; gap: 2px;
                 height: 40px; margin: 0 0 4px; }
  .noise-graph i { flex: 1; background: var(--success-color);
                   border-radius: 2px 2px 0 0; min-height: 2px; }
  .card .meta { font-size: 12.5px; color: var(--secondary-text-color); margin-top: 8px; }
  .panelbox { background: var(--card-background-color);
              border: 1px solid var(--divider-color);
              border-radius: 16px; padding: 14px 18px;
              box-shadow: var(--shadow-card); }
  .event { display: flex; align-items: center; gap: 12px; padding: 12px 0;
           border-bottom: 1px solid var(--divider-color); }
  .event:last-child { border-bottom: none; }
  .event img { width: 92px; height: 58px; object-fit: cover; border-radius: 12px; }
  .event .what { font-size: 14.5px; text-transform: capitalize; }
  .event .when { color: var(--secondary-text-color); font-size: 12.5px; margin-top: 2px; }
  .pill { margin-left: auto; padding: 4px 12px; border-radius: 999px;
          font-size: 12px; font-weight: 700;
          background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); }
  .pill.on { color: var(--success-color); }
  .pill.off { color: var(--warning-color); }
  .snaps { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
           gap: 14px; }
  .snap img { width: 100%; height: 96px; object-fit: cover; border-radius: 12px;
              display: block; border: 1px solid var(--divider-color); }
  .snap .cap { font-size: 12px; font-weight: 700; color: var(--primary-text-color); margin-top: 5px; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
           gap: 14px; }
  .tile { background: var(--card-background-color);
          border: 1px solid var(--divider-color); border-radius: 16px;
          padding: 14px 16px; box-shadow: var(--shadow-card); }
  .tile .k { font-size: 12px; color: var(--secondary-text-color); }
  .tile .v { font-size: 24px; font-weight: 700; margin-top: 3px;
          color: var(--primary-text-color); }
  .tile .v.amber { color: var(--warning-color); }
  .tile .v.plain { color: var(--primary-text-color);
          font-size: 17px; padding-top: 4px; }
  .tile .v.bad { color: var(--error-color); }
  .kv { display: flex; justify-content: space-between; gap: 14px;
        padding: 8px 0; border-bottom: 1px solid var(--divider-color); font-size: 13.5px; }
  .kv:last-child { border-bottom: none; }
  .kv .kk { color: var(--secondary-text-color); }
  .kv .vv { text-align: right; word-break: break-word; }
  .field { margin: 10px 0; }
  .field label { display: block; font-size: 12.5px; color: var(--secondary-text-color);
        margin-bottom: 4px; text-transform: capitalize; }
  .field input[type="text"], .field input[type="number"],
  .field input[type="password"], .field select { width: 100%;
        padding: 9px 11px; border-radius: 10px; border: 1px solid var(--divider-color);
        background: var(--secondary-background-color);
        color: var(--primary-text-color); font-family: inherit; font-size: 14px; }
  .field input[type="text"]:focus, .field input[type="number"]:focus,
  .field input[type="password"]:focus, .field select:focus {
        outline: none; border-color: var(--primary-color); }
  .field.check input { accent-color: var(--primary-color); }
  .field .hint { font-size: 12px; color: var(--secondary-text-color); margin-top: 3px; }
  .field.check { display: flex; gap: 9px; align-items: center; }
  .field.check label { margin: 0; }
  .menu { border: 1px solid var(--divider-color); border-radius: 16px;
        margin: 12px 0; overflow: hidden; position: relative;
        background: var(--card-background-color); box-shadow: var(--shadow-card); }
  .menu.open { border-color: var(--primary-color); }
  .menu.open::before { content: ""; position: absolute; left: 0;
        top: 0; bottom: 0; width: 3px; background: var(--primary-color); }
  .menu-head { width: 100%; display: flex; align-items: center;
        justify-content: space-between; gap: 10px; padding: 14px 16px;
        min-height: 44px;
        background: transparent; color: var(--primary-text-color); border: none; cursor: pointer;
        font-size: 15px; font-weight: 700; text-align: left;
        font-family: inherit; }
  .menu-head:hover { background: color-mix(in srgb, var(--primary-text-color) 6%, transparent); }
  .menu-head .chev { color: var(--secondary-text-color); font-size: 13px; flex: none; }
  .menu.open .chev { color: var(--primary-color); }
  .menu-body { padding: 2px 16px 14px; }
  .menu-body[hidden] { display: none; }
  .savebtn { display: inline-block; margin-top: 14px; padding: 11px 22px;
        min-height: 44px; border-radius: 10px;
        border: 1px solid transparent; background: var(--primary-color, #d97757);
        color: #fff; font-weight: 700; font-size: 14px; cursor: pointer;
        font-family: inherit; box-shadow: var(--shadow-card);
        text-decoration: none; }
  .savebtn.outline { background: transparent;
        border-color: var(--divider-color); color: var(--primary-color); }
  .camerarow .savebtn { margin-top: 0; }
  /* Rows holding a button plus its hint (Copy full report,
     Download learning report): flex, so the button and the
     hint never crowd or paint over each other on a narrow
     phone. The download link is an <a>, and without the
     inline-block above its padding painted over the
     readout lines instead of pushing them apart (owner's
     phone, 2026-10-24: it covered "frames waiting for
     your answer: 14"). The row carries the gap above it;
     the button inside carries none, so button and hint
     line up. */
  .reportrow { display: flex; flex-wrap: wrap; gap: 8px 12px;
        align-items: center; margin-top: 14px; }
  .reportrow .savebtn { margin-top: 0; }
  .reportrow input[type="text"] { font-family: inherit; font-size: 14px;
        padding: 9px 12px; border-radius: 10px; border: 1px solid var(--divider-color);
        background: var(--secondary-background-color); color: var(--primary-text-color); }
  #savemsg { margin-top: 10px; font-size: 13.5px; }
  #savemsg.ok { color: var(--success-color); } #savemsg.err { color: var(--error-color); }
  #teachmsg, #askmsg, #dlmsg { margin-top: 10px; font-size: 13.5px; }
  #teachmsg.ok, #askmsg.ok, #dlmsg.ok { color: var(--success-color); }
  #teachmsg.err, #askmsg.err, #dlmsg.err { color: var(--error-color); }
  .askspot { background: var(--secondary-background-color);
        border: 1px solid var(--divider-color); border-left: 3px solid var(--primary-color);
        border-radius: 14px; margin-top: 14px; padding: 14px 16px;
        box-shadow: var(--shadow-card); }
  .asktitle { font-size: 17px; font-weight: 700; margin: 2px 0 8px; }
  .askimg { width: 100%; display: block; border-radius: 12px;
        border: 1px solid var(--divider-color); }
  .askreview { position: relative; overflow: hidden; border-radius: 12px; }
  .askreview .askimg { transition: opacity 150ms ease; }
  .liveobjects { display: inline-flex; align-items: center; gap: 8px;
        margin: 10px 0 0; font-size: 13px; color: var(--secondary-text-color);
        cursor: pointer; }
  .askmeta { color: var(--secondary-text-color); font-size: 12.5px; margin-top: 7px; }
  .askbtns { display: flex; gap: 10px; margin-top: 12px; flex-wrap: wrap; }
  .askbtn { padding: 10px 18px; min-height: 44px; border-radius: 10px; cursor: pointer;
        border: 1px solid transparent; background: var(--success-color);
        color: #fff; font-weight: 700; font-size: 14px;
        font-family: inherit; }
  .askbtn.no { background: transparent; color: var(--primary-text-color);
        border-color: var(--warning-color); }
  .askcounts { color: var(--secondary-text-color); font-size: 13px; margin-top: 12px; }
  .askbtn.draw { background: transparent; color: var(--primary-text-color);
        border-color: var(--success-color); }
  .livewrap { position: relative; border-radius: 16px; overflow: hidden;
        background: #000; border: 1px solid var(--divider-color);
        box-shadow: var(--shadow-hero); min-height: 200px; }
  .livewrap img { width: 100%; display: block; }
  .livewrap .noframe { padding: 44px 16px; text-align: center;
        color: var(--secondary-text-color); background: #1a1712; font-size: 14px; }
  .detbox { position: absolute; border: 2px solid var(--mint);
        border-radius: 6px; pointer-events: none;
        box-shadow: 0 0 0 1px rgba(0,0,0,.35); }
  .detlabel { position: absolute; top: -25px; left: -2px;
        background: var(--mint); color: #08130c; font-size: 12px;
        font-weight: 700; padding: 3px 10px; border-radius: 999px;
        box-shadow: 0 1px 4px rgba(0, 0, 0, .35);
        white-space: nowrap; }
  .detoverlay { position: absolute; inset: 0; pointer-events: none; }
  .detbox.unsure { border-style: dashed; border-color: var(--amber); }
  .detbox.unsure .detlabel { background: var(--amber); }
  .netbox { position: absolute; border: 2px solid #b794d9;
        border-radius: 6px; pointer-events: none;
        box-shadow: 0 0 0 1px rgba(0,0,0,.35); }
  .netlabel { position: absolute; top: -25px; left: -2px;
        background: #b794d9; color: #1d1030; font-size: 12px;
        font-weight: 700; padding: 3px 10px; border-radius: 999px;
        box-shadow: 0 1px 4px rgba(0, 0, 0, .35);
        white-space: nowrap; }
  .netbox.unsure { border-style: dashed; }
  .nomodel { margin-top: 10px; padding: 10px 14px;
        border: 1px solid var(--amber); border-radius: 12px;
        color: var(--amber); font-size: 14px; font-weight: 600;
        background: rgba(232,163,61,.08); }
  .objbox { position: absolute; border: 2px solid #a9c6e8;
        border-radius: 6px; pointer-events: none;
        box-shadow: 0 0 0 1px rgba(0,0,0,.35); }
  .objlabel { position: absolute; top: -25px; left: -2px;
        background: #a9c6e8; color: #0d1a29; font-size: 12px;
        font-weight: 700; padding: 3px 10px; border-radius: 999px;
        box-shadow: 0 1px 4px rgba(0, 0, 0, .35);
        white-space: nowrap; }
  .objbox.moved { border-style: dashed; border-color: var(--error-color); }
  .objbox.moved .objlabel { background: var(--error-color); color: #2b0f0a; }
  .detcaption { position: absolute; left: 12px; bottom: 12px;
        padding: 4px 10px; border-radius: 999px; font-size: 12px;
        font-weight: 600; background: rgba(17,14,10,.74);
        color: #fff; backdrop-filter: blur(6px); }
  .striplabel { font-size: 13px; color: var(--secondary-text-color); margin: 14px 0 6px; }
  .strip-toggle { all: unset; cursor: pointer; display: flex;
        align-items: center; gap: 6px; font-size: 13px;
        color: var(--secondary-text-color); }
  .strip-toggle .chev { font-size: 12px; }
  .teachlist { margin-top: 6px; }
  .teachrow { display: flex; align-items: center; gap: 12px;
        padding: 8px 6px; border-bottom: 1px solid var(--divider-color);
        cursor: pointer; border-radius: 10px; }
  .teachrow:last-child { border-bottom: none; }
  .teachrow:hover { background: color-mix(in srgb, var(--primary-text-color) 6%, transparent); }
  .teachrow img { width: 120px; height: 80px; object-fit: cover;
        border-radius: 12px; border: 2px solid var(--divider-color); flex: none; }
  .teachrow.focused img { border-color: var(--mint); }
  .teachrow .twhen { font-size: 14px; font-weight: 600; }
  .teachrow .twhat { color: var(--secondary-text-color); font-size: 12.5px; margin-top: 3px; }
  .lessonrow { display: flex; align-items: center; gap: 12px;
        padding: 8px 6px; border-bottom: 1px solid var(--divider-color); }
  .lessonrow:last-child { border-bottom: none; }
  .lessonrow img { width: 96px; height: 64px; object-fit: cover;
        border-radius: 12px; border: 1px solid var(--divider-color); flex: none; }
  .lessonrow .lverdict { font-size: 14.5px; font-weight: 700; }
  .lessonrow .lwhen { color: var(--secondary-text-color); font-size: 12.5px; margin-top: 2px; }
  .snap .teachbtn { margin-top: 6px; padding: 6px 14px; min-height: 44px;
        border-radius: 999px; cursor: pointer;
        border: 1px solid var(--divider-color);
        background: var(--secondary-background-color);
        color: var(--primary-color); font-weight: 700; font-size: 12.5px;
        font-family: inherit; }
  .drawwrap { position: relative; border-radius: 16px; overflow: hidden;
        border: 1px solid var(--divider-color); background: #000;
        touch-action: none; }
  .drawwrap img { width: 100%; display: block; }
  .drawrect { position: absolute; border: 2px dashed var(--mint);
        background: rgba(99,230,164,.14); display: none;
        pointer-events: auto; cursor: move; }
  .handle { position: absolute; width: 15px; height: 15px;
        border-radius: 50%; background: var(--mint);
        border: 2px solid #08130c; transform: translate(-50%, -50%);
        display: none; pointer-events: auto; z-index: 1;
        cursor: nwse-resize; }
  .zonewrap { position: relative; border-radius: 16px; overflow: hidden;
        background: #000; border: 1px solid var(--divider-color);
        box-shadow: var(--shadow-hero);
        touch-action: none; }
  .zonewrap img { width: 100%; display: block; }
  .zonewrap img.drawing-full { width: 100%; height: auto; object-fit: contain; display: block; }
  .zonewrap.drawing-enlarged { position: fixed; inset: 0; z-index: 9999; border-radius: 0; background: #000; }
  .zonewrap.drawing-enlarged img { width: 100%; height: 100%; object-fit: contain; display: block; }
  .zonewrap .enlarged-close { display: none; }
  .zonewrap.drawing-enlarged .enlarged-close { display: block; position: absolute; top: 0; left: 0; right: 0; z-index: 10001; padding: 10px; background: rgba(0,0,0,0.75); text-align: left; }
  .zonewrap.drawing-enlarged .enlarged-close button { min-height: 44px; }
  .zonebox { position: absolute; border: 3px solid; border-radius: 8px;
        pointer-events: none; }
  .zonebox .zonechip { position: absolute; top: 4px; left: 4px;
        padding: 2px 9px; border-radius: 999px; font-size: 12px;
        font-weight: 700; color: #08130c; white-space: nowrap; }
  .zonechips { display: flex; gap: 8px; flex-wrap: wrap; margin: 4px 0 10px; }
  .zonechipbtn { padding: 9px 16px; min-height: 44px; border-radius: 999px; cursor: pointer;
        border: 1px solid var(--divider-color);
        background: var(--secondary-background-color);
        color: var(--primary-text-color); font-weight: 700; font-size: 13.5px;
        font-family: inherit; }
  .zonechipbtn.active { outline: 2px solid var(--primary-color);
        background: var(--secondary-background-color); }
  .zonechipbtn .dot { display: inline-block; width: 9px; height: 9px;
        border-radius: 50%; margin-right: 7px; }
  .zonesvg { position: absolute; inset: 0; width: 100%; height: 100%;
        pointer-events: none; }
  .zonelabels { position: absolute; inset: 0; pointer-events: none; }
  .zonelabel { position: absolute; padding: 2px 9px; border-radius: 999px;
        font-size: 12px; font-weight: 700; color: #08130c;
        white-space: nowrap; transform: translate(2px, 2px); }
  .zonecontrols { display: flex; gap: 8px; flex-wrap: wrap;
        align-items: center; margin: 10px 0 4px; }
  .zonemodebtn { padding: 8px 15px; min-height: 44px; border-radius: 999px; cursor: pointer;
        border: 1px solid var(--divider-color);
        background: var(--secondary-background-color);
        color: var(--primary-text-color); font-weight: 700; font-size: 13px;
        font-family: inherit; }
  .zonemodebtn.active { outline: 2px solid var(--success-color);
        background: var(--secondary-background-color); }
  .zoneremove { padding: 9px 16px; min-height: 44px; border-radius: 999px; cursor: pointer;
        border: 1px solid var(--warning-color); background: transparent;
        color: var(--primary-text-color); font-weight: 700; font-size: 13.5px;
        font-family: inherit; }
  .zoneadd { display: flex; gap: 8px; flex-wrap: wrap;
        align-items: center; margin-top: 10px; }
  .zoneadd input[type="text"] { flex: 1 1 180px; padding: 9px 12px;
        font-family: inherit;
        border-radius: 10px; border: 1px solid var(--divider-color);
        background: var(--secondary-background-color);
        color: var(--primary-text-color); font-size: 14px; }
  .zonedraftbar { display: flex; gap: 8px; flex-wrap: wrap;
        align-items: center; margin-top: 10px; }
  /* Zones drawing-window fix (v1.12.60): the author display
     rule above beats the UA [hidden] rule, so a draft bar
     marked hidden still showed — outline controls on show in
     every mode. This scoped rule makes hidden always hide it. */
  .zonedraftbar[hidden] { display: none; }
  #zonesmsg { margin-top: 10px; font-size: 13.5px; }
  #zonesmsg.ok { color: var(--success-color); } #zonesmsg.err { color: var(--error-color); }
  .foot { color: var(--secondary-text-color); font-size: 12.5px; margin-top: 26px; line-height: 1.5;
        border-top: 1px solid var(--divider-color); padding-top: 14px; }
  /* Mobile (v1.10.1): one column throughout. Tiles and
     snapshots 2 across, everything else full width. Hero,
     Teach photo and Zones drawer full content width; zone
     chips and buttons wrap, minimum touch height 44px.
     Teach rows stack (photo on top, time/confidence below).
     Settings Save spans full width at the bottom of the
     form. Nothing hidden on mobile — same content, stacked. */
  @media (max-width: 640px) {
    body { padding: 12px 12px 24px; }
    h1 { font-size: 21px; }
    .tiles { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .snaps { grid-template-columns: repeat(2, minmax(0, 1fr)); }
    .cards { grid-template-columns: 1fr; }
    .teachrow, .lessonrow { flex-direction: column; align-items: flex-start; }
    .teachrow img, .lessonrow img { width: 100%; height: 140px; }
    .event { flex-wrap: wrap; }
    #settingsform .savebtn { width: 100%; }
    .hero-meta { gap: 6px; font-size: 12px; }
    .camerarow { padding: 10px 12px; font-size: 12.5px; }
    .panelbox { padding: 12px 14px; }
    .tabbar { gap: 8px; }
    .tabbtn { flex: 1 1 calc(50% - 8px); }
    .herochips { right: 7px; bottom: 7px; gap: 4px; max-width: 58%; }
    .herochips .hchip { padding: 4px 8px; font-size: 12px; }
  }

  /* Focus visibility (v1.12.61): a clear amber ring for
     keyboard and switch users on every interactive element.
     Fields keep their terracotta border focus (their own
     :focus rule above is more specific and wins). */
  button:focus-visible, a:focus-visible,
  [tabindex]:focus-visible { outline: 2px solid var(--accent-color);
        outline-offset: 2px; }
</style>
</head>
<body>
<div class="wrap">
  <div class="updatebanner" id="updatebanner"></div>
  <header>
    <div><h1>Bearded Dragon <span class="accent">Detector</span></h1>
    <div class="subtitle">Pet Life — __PET_NAME__</div></div>
    <div class="headpills"><span id="versionpill" class="verpill" hidden></span><span id="camstate" class="badge"><span class="dot"></span>…</span></div>
  </header>
  <nav class="tabbar" id="tabbar" role="tablist" aria-label="Sections"><button type="button" class="tabbtn active" id="tabbtn-live" role="tab" aria-selected="true" aria-controls="tab-live" data-tab="live">Live</button><button type="button" class="tabbtn" id="tabbtn-presence" role="tab" aria-selected="false" aria-controls="tab-presence" data-tab="presence">Presence</button><button type="button" class="tabbtn" id="tabbtn-teach" role="tab" aria-selected="false" aria-controls="tab-teach" data-tab="teach">Teach</button><button type="button" class="tabbtn" id="tabbtn-zones" role="tab" aria-selected="false" aria-controls="tab-zones" data-tab="zones">Zones</button><button type="button" class="tabbtn" id="tabbtn-settings" role="tab" aria-selected="false" aria-controls="tab-settings" data-tab="settings">Settings</button></nav>
  <section class="tabpane" id="tab-live" role="tabpanel" aria-labelledby="tabbtn-live">
  <div class="artbanner"><img src="art/hero.jpg" alt="__PET_NAME_CAP__, the bearded dragon"></div>
  <div class="hero" id="hero">
    <div class="noframe" id="noframe">Waiting for the first frame…</div>
    <span class="chip left"><span class="dot"></span><span id="chipcam">camera</span></span>
    <span class="chip right" id="chipmode">Latest frame</span>
    <div class="detoverlay" id="herooverlay"></div>
    <div class="detcaption" id="herocaption" hidden></div>
    <div class="herochips" id="herochips"></div>
  </div>
  <div class="hero-meta"><span id="modetext"></span><span id="frameat"></span></div>
  <label class="liveobjects"><input type="checkbox" id="liveobjects" checked> Show cage-object outlines</label>
  <div class="nomodel" id="nomodel" hidden></div>
  <div class="camerarow"><span class="dot" id="cameradot"></span><span id="camerasource">Camera: RTSP stream — Connecting to RTSP stream</span></div>


  <h2>Audio & handling</h2>
  <div class="panelbox">
    <div id="audio"><span class="sub">Audio listening is off.</span></div>
    <p class="sub">The detector only measures how loud the room is — no audio is recorded or stored. A loud noise plus __PET_NAME__ appearing or disappearing is logged as a possible handling, never a certainty: sound alone cannot prove what made the noise.</p>
  </div>

  </section>

  <section class="tabpane" id="tab-presence" role="tabpanel" aria-labelledby="tabbtn-presence" hidden>
  <h2 id="sec-presence">Presence</h2>
  <div class="cards" id="cards"></div>

  <h2>Today at a glance</h2>
  <div class="tiles" id="today"><span class="sub">…</span></div>

  <h2>Events</h2>
  <div class="panelbox" id="events"><span class="sub">No presence changes yet.</span></div>

  <h2>Behaviour history</h2>
  <div class="panelbox">
    <p class="sub" id="activity-status-text">Activity tracking is off.</p>
    <p class="sub">AI switches, including activity tracking, are now in Settings → AI toggles.</p>
    <div id="behaviour"><span class="sub">…</span></div>
  </div>

  <h2>Feeding</h2>
  <div class="panelbox">
    <div id="feeding"><span class="sub">…</span></div>
    <p class="sub" id="feedmsg"></p>
  </div>
  </section>

  <section class="tabpane" id="tab-teach" role="tabpanel" aria-labelledby="tabbtn-teach" hidden>
  <h2 id="sec-teach">Teach the AI</h2>
  <div class="panelbox">
    <div class="askspot" id="askspot"></div>
  <div class="reportrow"><button id="checknow" type="button" class="savebtn">__PET_NAME_CAP__ is in the cage now — check now</button><span class="sub" id="checknowmsg"></span></div>
  <p class="sub">Runs one immediate scan on the current live frame — not the next timed scan — and registers __PET_NAME__’s presence if found. It does not teach anything — it only checks and registers presence. To teach, use the draw box in this section.</p>
    <div id="teachmanual"></div>
    <div id="teachlist"></div>
    <div id="lessons"></div>
    <div id="teach"><span class="sub">…</span></div>
  </div>

  <h2>Snapshots</h2>
  <div class="snaps" id="teachsnaps"><span class="sub">None yet.</span></div>
  <p class="sub">Motion snapshots to teach, newest first — tap Teach on any picture to teach on it right here. A picture you have taught leaves this list to make room for new ones, so everything here is still to teach. The pictures look alike because it is the same fixed camera and terrarium — check the timestamp under each picture: that is when it was taken, and it is what tells a new picture from an old one.</p>

  <h2>Progress</h2>
  <div class="panelbox">
    <div id="progress"><span class="sub">…</span></div>
  </div>

  <h2 id="windows-trainer-heading">Windows training</h2>
      <section id="standalone-trainer-controls" class="panelbox" aria-labelledby="windows-trainer-heading">
        <p id="standalone-trainer-hint">Pair a training PC in Settings.</p>
        <button type="button" id="standalone-trainer-capture-secondary" hidden>Capture secondary snapshot for Teach</button>
        <p id="secondary-capture-message" role="status"></p>
        <div id="standalone-trainer-job" hidden>
        <button type="button" id="standalone-trainer-start">Learn on Windows</button>
        <button type="button" id="standalone-trainer-cancel" hidden>Cancel training</button>
        <button type="button" id="standalone-trainer-install" hidden>Install primary model</button>
        <button type="button" id="standalone-trainer-install-secondary" hidden>Install secondary model</button>
        <p id="standalone-trainer-status" role="status"></p>
        <pre id="standalone-trainer-log" style="max-height:24rem;overflow:auto;white-space:pre-wrap"></pre>
        </div>
      </section>
  <h2 id="sec-learn">Sign in to Kaggle</h2>
  <div class="panelbox" id="learn">
    <p class="sub">Teach the AI, in one tap: send your taught lessons to Kaggle to teach a new model. A new model is never installed until you approve it in Advanced — unless Auto-promote is on in Settings → AI toggles, in which case a model that cleanly passes the gate installs itself overnight.</p>
    <div class="reportrow">
      <button type="button" id="learn-send" class="savebtn">Send to Kaggle to teach</button>
      <button type="button" id="learn-advanced-toggle" class="savebtn outline">Advanced</button>
    </div>
    <p id="learn-login-status"><span class="sub">Not signed in to Kaggle.</span></p>
    <p class="sub" id="learn-status-text">Learning is off.</p>
    <p class="sub" id="learn-local-training-text"></p>
    <p class="sub" id="learn-nightly-text"></p>
    <p class="sub" id="learn-dataset-text"></p>
    <p class="sub" id="learnmsg"></p>
    <div id="learn-advanced" hidden>
    <p class="sub">This is how the detector learns on its own. Kaggle has no
    sign-in popup for this — your Kaggle username and API key below
    <em>are</em> the Kaggle login. You already logged in to Home
    Assistant to see this page; that is a different login.</p>
    <p class="sub"><strong>Where to get the key:</strong> create a free
    account at kaggle.com, then Kaggle → Settings → API →
    Create New Token. Paste the username and key here once — you
    do not need to place the downloaded file anywhere for this app.</p>
    <p class="sub"><strong>Warning:</strong> a Kaggle API key is
    account-wide. Kaggle offers no read-only or narrowly scoped key
    for this, so anyone with Home Assistant admin access to this box
    could in principle use the key stored here. Your home photos are
    only ever sent to your own private Kaggle dataset, never a public
    one. You can revoke the key at any time on Kaggle
    (Settings → API). Learning stays opt-in and off until you turn
    it on separately — signing in alone starts no training.</p>
    <form id="learn-signin-form">
      <div class="field"><label for="learn-username">Kaggle username</label>
      <input type="text" id="learn-username" name="learn_kaggle_username" autocomplete="off"></div>
      <div class="field"><label for="learn-kaggle-key">Kaggle API key</label>
      <input type="password" id="learn-kaggle-key" name="learn_kaggle_api_key" autocomplete="new-password" placeholder="Leave blank to keep the saved key">
      <div class="hint">The key is never shown back, never logged, and never included in diagnostics, reports, or exports. Leave it blank on a save to keep the saved key.</div></div>
      <div class="reportrow">
        <button type="submit" class="savebtn">Sign in to Kaggle</button>
        <button type="button" id="learn-test" class="savebtn">Test login</button>
        <button type="button" id="learn-logout" class="savebtn outline">Log out (wipes key)</button>
      </div>
    </form>
    <p class="sub">The Learning switch is now in Settings → AI toggles. Signing in and the retrain buttons stay here — reports live in Settings → Help &amp; support.</p>
    <p class="sub">Test login checks the username and key you typed — it trains nothing and uploads nothing, and it saves nothing. Sign in saves them, then the app restarts to apply it, like a Settings save.</p>
    <div class="reportrow">
      <button type="button" id="learn-prepare" class="savebtn">Prepare package</button>
      <button type="button" id="learn-start" class="savebtn">Start retrain</button>
      <button type="button" id="learn-approve" class="savebtn">Approve new model</button>
      <button type="button" id="learn-reject" class="savebtn outline">Reject candidate</button>
      <button type="button" id="learn-rollback" class="savebtn outline">Roll back model</button>
    </div>
    <p class="sub">Prepare package stages a local training package from the lessons you have taught — it uploads nothing. Approve installs a trained candidate (it refuses until training from the panel exists). Roll back restores the previous model.</p>
    </div>
  </div>
  </section>

  <section class="tabpane" id="tab-zones" role="tabpanel" aria-labelledby="tabbtn-zones" hidden>
  <h2 id="sec-zones">Zones</h2>
  <div class="panelbox">
    <div id="zones"><span class="sub">…</span></div>
    <div id="zonesmsg"></div>
  </div>
  <div class="panelbox">
    <h3>Cage objects</h3>
    <div id="cageobjects"><span class="sub">…</span></div>
    <div id="cageobjectsmsg"></div>
  </div>
  </section>


  <div id="dl-pairing-source" hidden>__PAIRING_SECTION__</div>
  <div id="dl-learner-source" hidden>__LEARNER_SECTION__</div>
  <p class="foot">This page shows what the detector sees. Its controls
    do two things only: edit this app's own settings (saved through
    Home Assistant and applied when the app restarts; the Zones
    section edits the same zone settings by drawing them), and save
    your answers in the Teach the AI spot — with the picture, as
    lessons for the next training. Answers never change the running
    detector. Detection only toward your home — it never controls
    lights, heating, or anything else. Password-type settings are
    never displayed, only whether they are set; leave one blank to
    keep it.</p>
</div>
<script>
const $ = id => document.getElementById(id);
// Tabs (v1.12.2): the top bar is a real tab bar — one section
// visible at a time, right under the bar. The header (with the
// camera status pill #camstate) sits above the bar and is never
// hidden, so the pill stays visible on every tab. The 3-second
// tick only re-renders the sections' contents (render()); it
// never calls showTab, so the selected tab survives every
// refresh. The choice also survives a page reload via
// sessionStorage (guarded: a browser without it must not
// break the page). An unknown tab name falls back to Live.
// Settings is NOT on the front page at all (owner's ruling):
// the served page has no settings section — the Settings view
// is built on demand by ensureSettingsPane() the first time
// the Settings tab is tapped, and renderSettings() does
// nothing until that pane exists. Once built it stays in the
// DOM, hidden like any other tab when it is not active —
// never a section to scroll to on the front page.
// --- tabs begin ---
const TABS = ["live", "presence", "teach", "zones", "settings"];
let activeTab = "live";
let statusTicker = null;
try {
  const savedTab = sessionStorage.getItem("ad-tab");
  if (TABS.indexOf(savedTab) !== -1) activeTab = savedTab;
} catch (e) { /* sessionStorage unavailable: fall back to Live */ }
function ensureSettingsPane(){
  // Build the Settings view with DOM calls (not innerHTML),
  // so its parts are real elements renderSettings() can fill.
  if ($("tab-settings")) return;
  const wrap = document.querySelector(".wrap");
  const pane = document.createElement("section");
  pane.className = "tabpane";
  pane.id = "tab-settings";
  pane.setAttribute("role", "tabpanel");
  pane.setAttribute("aria-labelledby", "tabbtn-settings");
  const heading = document.createElement("h2");
  heading.id = "sec-settings";
  heading.textContent = "Settings";
  const box = document.createElement("div");
  box.className = "panelbox";
  const host = document.createElement("div");
  host.id = "settings";
  const sub = document.createElement("span");
  sub.className = "sub";
  sub.textContent = "…";
  host.appendChild(sub);
  const msg = document.createElement("div");
  msg.id = "savemsg";
  box.appendChild(host);
  box.appendChild(msg);
  pane.appendChild(heading);
  pane.appendChild(box);
  const trainer = document.createElement("section");
  trainer.className = "panelbox";
  trainer.innerHTML = '<h2>Windows trainer</h2>' +
    '<form id="standalone-trainer-pair">' +
    '<label for="trainer-name">Trainer name</label>' +
    '<input id="trainer-name" maxlength="60" placeholder="Windows trainer">' +
    '<label for="trainer-address">Trainer address</label>' +
    '<input id="trainer-address" type="url" placeholder="http://trainer.example:8792" required>' +
    '<label for="trainer-token">Pairing token</label>' +
    '<input id="trainer-token" type="password" autocomplete="new-password">' +
    '<button type="submit" class="savebtn">Save trainer settings</button>' +
    '</form><p id="trainer-pair-result" role="status"></p>';
  pane.appendChild(trainer);
  trainer.addEventListener("submit", event => {
    if (event.target.id === "standalone-trainer-pair") saveStandaloneTrainer(event);
  });
  const foot = document.querySelector(".foot");
  if (wrap && foot) wrap.insertBefore(pane, foot);
  else if (wrap) wrap.appendChild(pane);
  else document.body.appendChild(pane);
  loadStandaloneTrainerSettings();
}
function showTab(name){
  if (TABS.indexOf(name) === -1) name = "live";
  if (name === "settings") ensureSettingsPane();
  activeTab = name;
  try { sessionStorage.setItem("ad-tab", name); } catch (e) {}
  for (const t of TABS){
    const pane = $("tab-" + t);
    if (pane) pane.hidden = (t !== name);
    const btn = document.querySelector('[data-tab="' + t + '"]');
    if (btn){
      btn.classList.toggle("active", t === name);
      btn.setAttribute("aria-selected", t === name ? "true" : "false");
    }
  }
  window.scrollTo(0, 0);
  restartStatusTicker();
  // Opening Settings pulls a fresh status tick now, so the
  // view fills in at once instead of showing "…" until the
  // next 3-second tick.
  if (name === "settings") tick();
}
showTab(activeTab);
// --- tabs end ---
// The form token is MUTABLE (v1.5.5 hotfix): every app
// restart mints a new one — and every settings save restarts
// the app — so the page refreshes this from each status tick
// and every post (settings, teach, zones, answer, download)
// uses the latest value, never the one baked into the HTML
// when the page was first served.
let FORM_TOKEN = "__PANEL_TOKEN__";
let lastSnaps = "", lastFrameAt = "", formBuilt = false;
let internetModelInstalled = false;
let teachBuilt = false, askKey = "";
// A live Teach review is an owner-controlled transaction.  Keep its target
// and the matching status snapshot until the owner answers or cancels; a
// later detector tick must never erase or replace the card mid-decision.
let pinnedLiveReview = null;
function esc(s){ const d = document.createElement("div");
  d.textContent = String(s); return d.innerHTML; }
function fmtTime(iso){ return iso ? new Date(iso).toLocaleString() : "—"; }
function ageText(iso){
  if (!iso) return "";
  const sec = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  return sec < 5 ? "just now" : sec < 60 ? sec + "s ago" : Math.round(sec / 60) + "m ago";
}
function snapCaption(name){
  if (String(name).includes("_secondary_")) return "Secondary camera · " + fmtTime(String(name).replace(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2}).*$/, "$1-$2-$3T$4:$5:$6"));
  const m = name.match(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_(.+)\.jpg$/i);
  if (!m) return name;
  const when = new Date(+m[1], +m[2]-1, +m[3], +m[4], +m[5], +m[6]);
  return when.toLocaleString() + " — " + m[7].replace(/_/g, " ");
}
// Live-stream retry (v1.12.2): a failed <img> load never
// retries on its own. The hero img is created once, the
// first time the stream is live — so one failed load (a
// 503 from /live.mjpg because the request hit the
// connecting window before the first frame, or any
// transient drop) left the hero broken forever while
// frames flowed: the owner's Live tab showed no picture
// at 14:46 although the worker had frames since 14:32.
// The error handler records the failure; the hero then
// shows the newest still frame instead of the broken
// picture, and after LIVE_RETRY_MS the stream is tried
// again (the flag clears, the live branch re-creates the
// img). Same pattern on the Teach live card below.
const LIVE_RETRY_MS = 5000;
let liveImgFailed = false;
let liveImgFailedAt = 0;
// Hero still broken on 1.12.5 (v1.12.7): the fallback above
// had two holes. (1) The still's src was only assigned when
// frame_at had changed since the last fallback — so the
// SECOND live failure inside one scan cycle (10s) created
// an <img> with no src at all: the browser's broken-image
// icon, while frames flowed. The owner saw exactly that on
// 1.12.5 (Camera OK, last frame 7s old, hero broken). (2) A
// failed live load only fell back on the NEXT 3s tick, so
// the broken picture sat there for up to 3s on every failure,
// and a still whose own frame.jpg load failed had no recovery
// at all. The fixes, all tick-driven like the live retry (no
// timers): a frame img always gets a src when it is created
// or has none; a live failure falls back at once using the
// last status this function saw; a failed still is re-fetched
// with a fresh cache-buster on the next tick. The v1.12.5
// keep-through-gap rule is untouched: a live img that has
// not itself failed still stays through a transient gap.
let lastHeroStatus = null;
let frameImgFailed = false;
// Clean stream end (v1.12.9): a chunked stream ends with the
// terminating 0-chunk, and a browser fires `load` (not
// `error`) when a response completes cleanly — v1.12.5's
// "the img fires onerror when the stream ends" was only ever
// server-verified (raw socket sees EOF), never
// browser-verified. So a clean end must land the hero on the
// newest still too, never frozen on its last frame. The
// `load` handler below does that when the status already says
// the source is not live; the dead-duration retirement below
// is the backstop for a silent end (no event fired, or fired
// while the status still said live). LIVE_DEAD_MS is 90s:
// past any single reconnect gap (backoff cap 60s), so a
// transient gap can never trigger it — only a source that
// stays dead. A fresh live img resets the end flag.
// v1.12.12: the gap in that design was a clean end WHILE the
// status still says live: the end flag was recorded but no
// branch ever acted on it, so a completed response's frozen
// img stayed up until the source happened to stay dead for
// 90s — and a flapping source (live true/false inside 90s,
// exactly what a reconnect cycle produces) kept it forever.
// An ended img now retires to stills and the next live tick
// re-creates the stream. Two guards keep this from spinning:
// (1) only an end that arrives at least 2s after creation
// counts — a `load` firing on the first part (if a browser
// does that) cannot retire a healthy stream; (2) three ended
// retires inside 60s park the hero on stills for 60s before
// the next live attempt, so a proxy that ends every stream
// cannot flap live/stills every few seconds.
// v1.12.13: that retirement is exactly the flicker the owner
// rejects — live and snaps are separate views, and a live
// stream that ended after delivering frames must never
// become the snaps view. So an ended live img now warms a
// replacement in the background and swaps to it the moment
// it decodes; the old img stays visible meanwhile, so the
// view never blanks and never leaves live mode. Retires and
// the 60s park now apply only to empty deaths (a stream
// that ends before showing anything, or a replacement that
// never delivers) and to a source that stays dead past
// LIVE_DEAD_MS — the cases where there is genuinely no
// live video to show.
const LIVE_DEAD_MS = 90000;
const LIVE_ENDED_MIN_AGE_MS = 2000;
const LIVE_ENDED_MAX_RETIRES = 3;
const LIVE_ENDED_WINDOW_MS = 60000;
const LIVE_ENDED_BACKOFF_MS = 60000;
// v1.12.13: live and snaps are separate views, and an ended
// live stream must never turn into the snaps view. When a
// stream ends after delivering frames, the hero warms up a
// replacement stream in the background (hidden, appended to
// the hero so it loads normally) and swaps to it the moment
// its first frame decodes (naturalWidth > 0). Until then the
// old img stays visible with its last frame — no blank, no
// pill change, no stills interlude. A replacement that never
// delivers within LIVE_PENDING_TIMEOUT_MS, or that errors,
// counts as an empty death for the backoff above: after
// three empty deaths in 60s the hero parks on stills for
// 60s, the last resort for a proxy that ends every stream
// before it shows anything. An ended stream that delivered
// frames never retires and never parks — it just gets its
// replacement, so the view stays a live view.
const LIVE_PENDING_TIMEOUT_MS = 9000;
let liveImgPending = null;
let liveImgPendingSince = 0;
function dropLivePending(){
  if (liveImgPending) liveImgPending.remove();
  liveImgPending = null; liveImgPendingSince = 0;
}
let liveImgEnded = false;
let liveImgCreatedAt = 0;
let liveImgEndedAt = 0;
let liveEndedRetires = [];
let liveEndedBackoffUntil = 0;
let liveFalseSince = 0;
function liveEndedActionable(){
  return liveImgEnded && liveImgCreatedAt > 0 && liveImgEndedAt > 0 &&
    (liveImgEndedAt - liveImgCreatedAt >= LIVE_ENDED_MIN_AGE_MS);
}
function noteLiveEndedRetire(){
  const now = Date.now();
  liveEndedRetires = liveEndedRetires.filter(
    t => now - t < LIVE_ENDED_WINDOW_MS);
  liveEndedRetires.push(now);
  if (liveEndedRetires.length >= LIVE_ENDED_MAX_RETIRES)
    liveEndedBackoffUntil = now + LIVE_ENDED_BACKOFF_MS;
}
function armLiveImg(el){
  el.onerror = function(){
    // Fall back at once (v1.12.7): waiting for the next
    // tick would leave the broken picture up for up to
    // 3s on every live failure. lastHeroStatus is the
    // status the live img was created from (or a newer
    // tick's), so the fallback below runs with real
    // frame state, never a guess.
    liveLog("live-error", "live image failed to load");
    liveImgFailed = true; liveImgFailedAt = Date.now();
    dropLivePending();
    if (lastHeroStatus) setHero(lastHeroStatus);
  };
  el.onload = function(){
    liveLog("live-ended", "live image stream ended");

    // The stream ended cleanly (chunked 0-chunk): the
    // response is complete, so this img will never show
    // another frame — it is frozen from here on. If the
    // status already says the source is not live, fall
    // back to the newest still at once, exactly like a
    // failed load. If the status still says live, record
    // the end with its time: the next tick warms a
    // replacement (v1.12.13) unless the end arrived too
    // early to trust, and a fresh stream resets the flag.
    liveImgEnded = true;
    liveImgEndedAt = Date.now();
    if (lastHeroStatus && !lastHeroStatus.live){
      liveImgFailed = true; liveImgFailedAt = Date.now();
      dropLivePending();
      if (lastHeroStatus) setHero(lastHeroStatus);
    }
  };
}
// v1.12.16 live fix: hero persistence + Ingress MJPEG rescue.
// (a) pinHeroHeight: once a picture has a real height, the hero
// keeps that height as its floor, so a swap can never collapse
// the page (the 1.12.13 video: hero gone at 5.5s, back at 6.0s,
// page jumped up — the hero's height was only its img's height,
// and every swap removed the old img before the new one decoded).
// (b) promoteHeroImg / warmHeroImg: EVERY transition warms the
// next picture hidden and only promotes it once it has decoded
// (naturalWidth > 0 for an img, onload for a still). The old
// picture stays visible meanwhile. No transition ever removes
// the current picture first. That is the whole collapse fix,
// independent of which transition triggered a given blink.
// (c) Ingress MJPEG rescue: Supervisor strips the multipart
// boundary from the Content-Type header (verified in current
// Supervisor main: _RESPONSE_HEADERS_FILTER drops Content-Type,
// re-set to the bare type), so a plain <img src=live.mjpg>
// can never decode through Ingress — the response body still
// carries the --frame delimiters, but the browser has no
// boundary to parse them with. Reverting chunked -> close
// cannot fix that: the strip is framing-independent. So when
// an <img> MJPEG attempt proves it cannot decode (created,
// still naturalWidth 0 past LIVE_MJPEG_PROOF_MS, status still
// live), the page fetches the SAME live.mjpg body itself and
// parses it with mjpegExtractFrames (SOI..EOI JPEGs, the same
// split the server's _extract_jpeg uses), feeding each frame
// to a live img as a blob URL. That is still live video —
// live-rate frames from live.mjpg, chip still ● LIVE — not
// scan-rate stills, and not the snaps gallery. Stills
// (frame.jpg, refreshed only when frame_at changes) remain
// ONLY the fallback when s.live is false: chip "Latest
// frame" / "Snapshots" then means exactly that, as before.
const LIVE_MJPEG_PROOF_MS = 5000;
let liveParserAbort = null;
let liveParserRunning = false;
let liveParserImg = null;
let liveParserFrameAt = 0;
let liveParserBackoffUntil = 0;
let frameImgPending = null;
let frameImgPendingSince = 0;
let frameImgPendingAt = "";
function pinHeroHeight(){
  try {
    const h = $("hero");
    if (h && h.offsetHeight > 0) h.style.minHeight = h.offsetHeight + "px";
  } catch (e) { /* a stub DOM without layout must not break the page */ }
}
let liveLogLastKey = "";
let liveLogLastAt = 0;
function liveLog(kind, detail){
  try {
    const key = kind + "|" + String(detail || "");
    const now = Date.now();
    if (key === liveLogLastKey && now - liveLogLastAt < 1000) return;
    liveLogLastKey = key; liveLogLastAt = now;
    fetch("api/live-event", {method: "POST", keepalive: true,
      body: new URLSearchParams({token: FORM_TOKEN, kind: kind,
        detail: String(detail || "")})}).catch(function(){});
  } catch (e) {}
}
function promoteHeroImg(next){
  liveLog("hero-promote", next.dataset ? next.dataset.kind : "");
  const hero = $("hero");
  hero.querySelectorAll("img").forEach(i => { if (i !== next) i.remove(); });
  if (next.parentElement) next.remove();
  next.style.visibility = ""; next.style.position = "";
  hero.prepend(next);
  pinHeroHeight();
  return next;
}
function warmHeroImg(kind, src){
  const pend = document.createElement("img");
  pend.dataset.kind = kind;
  pend.alt = kind === "live" ? "Live camera view" : "Latest frame the detector saw";
  pend.style.visibility = "hidden"; pend.style.position = "absolute";
  $("hero").appendChild(pend);
  pend.src = src;
  return pend;
}
function mjpegExtractFrames(bytes, state){
  const buf = state.buf ? state.buf.concat(Array.from(bytes)) : Array.from(bytes);
  const frames = [];
  let start = 0;
  while (true){
    let soi = -1;
    for (let i = start; i + 1 < buf.length; i++){
      if (buf[i] === 0xFF && buf[i + 1] === 0xD8){ soi = i; break; }
    }
    if (soi < 0){ start = buf.length; break; }
    let eoi = -1;
    for (let i = soi + 2; i + 1 < buf.length; i++){
      if (buf[i] === 0xFF && buf[i + 1] === 0xD9){ eoi = i + 1; break; }
    }
    if (eoi < 0){ start = soi; break; }
    frames.push(new Uint8Array(buf.slice(soi, eoi + 1)));
    start = eoi + 1;
  }
  state.buf = buf.slice(start);
  if (state.buf.length > 4194304) state.buf = [];
  return frames;
}
async function runLiveParser(){
  if (liveParserRunning) return;
  liveParserRunning = true;
  const ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
  liveParserAbort = ctrl;
  try {
    const r = await fetch("live.mjpg", {cache: "no-store", signal: ctrl ? ctrl.signal : undefined});
    if (!r.ok || !r.body) throw new Error("live parser fetch failed");
    const reader = r.body.getReader();
    const state = {buf: []};
    let prevBlob = null;
    while (true){
      const step = await reader.read();
      if (step.done) break;
      if (!step.value) continue;
      const frames = mjpegExtractFrames(step.value, state);
      // Burst slowness fix: a buffered chunk may carry many frames;
      // only the newest is still live, so blob only that one.
      for (const f of frames.slice(-1)){
        let url;
        try {
          const blob = new Blob([f], {type: "image/jpeg"});
          url = URL.createObjectURL(blob);
        } catch (e) {
          let bin = "";
          for (let i = 0; i < f.length; i++) bin += String.fromCharCode(f[i]);
          url = "data:image/jpeg;base64," + btoa(bin);
        }
        if (!liveParserImg){
          liveParserImg = document.createElement("img");
          liveParserImg.dataset.kind = "live"; liveParserImg.alt = "Live camera view";
          liveParserImg.style.visibility = "hidden"; liveParserImg.style.position = "absolute";
          liveParserImg.onload = function(){ pinHeroHeight(); };
          $("hero").appendChild(liveParserImg);
        }
        const wasVisible = liveParserImg.style.visibility !== "hidden";
        liveParserImg.src = url;
        if (!wasVisible) promoteHeroImg(liveParserImg);
        liveParserFrameAt = Date.now();
        if (prevBlob && typeof URL !== "undefined" && URL.revokeObjectURL){
          try { URL.revokeObjectURL(prevBlob); } catch (e) {}
        }
        prevBlob = (url.indexOf("blob:") === 0) ? url : null;
      }
    }
  } catch (e) {
    // An abort (tab switch / a newer parser taking over) is not a
    // failure: no backoff, so returning to Live retries at once.
    if (!(e && e.name === "AbortError")){
      liveParserBackoffUntil = Date.now() + 30000;
      liveLog("live-parser-error", String(e && e.message ? e.message : e).slice(0, 120));
    }
  } finally {
    liveParserRunning = false; liveParserAbort = null;
  }
}
function maybeStartLiveParser(s){
  if (liveParserRunning) return;
  if (Date.now() < liveParserBackoffUntil) return;
  if (typeof activeTab !== "undefined" && activeTab !== "live") return;
  if (!s || !s.live) return;
  try {
    if (typeof teachParserAbort !== "undefined" && teachParserAbort) teachParserAbort.abort();
  } catch (e) {}
  liveLog("live-parser-start", "Ingress MJPEG rescue parser started");
  runLiveParser();
}
function setHero(s){
  lastHeroStatus = s;
  if (s.live) liveFalseSince = 0;
  else {
    if (!liveFalseSince) liveFalseSince = Date.now();
    dropLivePending();
  }
  const hero = $("hero");
  $("chipcam").textContent = s.camera_entity;
  let img = hero.querySelector("img");
  if (liveImgFailed && Date.now() - liveImgFailedAt > LIVE_RETRY_MS)
    liveImgFailed = false;
  if (s.live && !liveImgFailed &&
      Date.now() >= liveEndedBackoffUntil){
    $("chipmode").textContent = s.live_source === "rtsp"
      ? "● LIVE · RTSP stream"
      : s.live_source === "ha"
      ? "● LIVE · Home Assistant camera" : "● LIVE";
    if (liveImgPending){
      if (liveImgPending.naturalWidth > 0){
        const next = liveImgPending;
        liveImgPending = null; liveImgPendingSince = 0;
        promoteHeroImg(next);
        armLiveImg(next);
        liveImgEnded = false;
        liveImgCreatedAt = Date.now();
        liveImgEndedAt = 0;
        img = next;
      } else if (Date.now() - liveImgPendingSince > LIVE_PENDING_TIMEOUT_MS){
        dropLivePending(); noteLiveEndedRetire();
        maybeStartLiveParser(s);
      }
      const nf = $("noframe"); if (nf) nf.style.display = "none";
      return;
    }
    if (liveEndedActionable()){
      // v1.12.13: the old stream ended after delivering
      // frames. Warm a replacement WITHOUT leaving live
      // mode: the old img stays visible (frozen last
      // frame) until the replacement decodes, so the view
      // never blanks and never becomes the snaps view.
      const pend = document.createElement("img");
      pend.dataset.kind = "live"; pend.alt = "Live camera view";
      pend.style.visibility = "hidden"; pend.style.position = "absolute";
      pend.onerror = function(){
        if (liveImgPending !== pend) return;
        const onlyImg = hero.querySelectorAll("img").every(i => i === pend);
        dropLivePending(); noteLiveEndedRetire();
        if (onlyImg){
          liveImgFailed = true; liveImgFailedAt = Date.now();
          if (lastHeroStatus) setHero(lastHeroStatus);
        } else {
          maybeStartLiveParser(lastHeroStatus);
        }
      };
      pend.onload = function(){
        if (liveImgPending !== pend) return;
        if (pend.naturalWidth > 0){
          liveImgPending = null; liveImgPendingSince = 0;
          promoteHeroImg(pend);
          armLiveImg(pend);
          // A promoted stream is born LIVE, not born ended:
          // the old code set liveImgEnded=true here, so the
          // very next tick warmed yet another replacement —
          // endless swap churn on every tick.
          liveImgEnded = false; liveImgCreatedAt = Date.now();
          liveImgEndedAt = 0;
        } else {
          dropLivePending(); noteLiveEndedRetire();
          maybeStartLiveParser(lastHeroStatus);
        }
      };
      liveImgPending = pend; liveImgPendingSince = Date.now();
      hero.appendChild(pend);
      pend.src = "live.mjpg";
      const nf = $("noframe"); if (nf) nf.style.display = "none";
      return;
    }
    if (liveParserImg && liveParserFrameAt > 0){
      // The parser owns the live surface (see above): it
      // delivered live frames the <img> could not decode.
      // Do not warm another <img> over it -- BUT a parser
      // stream that ended is not live: if its last frame is
      // stale (>10s, live-rate is ~2fps) and it is not
      // running, restart it; if it is running yet still
      // stale past 30s, abort it so the next tick restarts.
      // Without this a parser that ended froze the hero on
      // its last frame forever, chip LIVE, status fresh.
      if (img && img.naturalWidth > 0) pinHeroHeight();
      const nf = $("noframe"); if (nf) nf.style.display = "none";
      if (Date.now() - liveParserFrameAt > 10000){
        if (liveParserRunning && Date.now() - liveParserFrameAt > 30000 && liveParserAbort){
          try { liveParserAbort.abort(); } catch (e) {}
        } else if (!liveParserRunning){
          maybeStartLiveParser(s);
        }
      }
      return;
    }
    if (!img){
      // No picture at all: create the live img directly, as
      // before — there is nothing to collapse from, and the
      // hero's min-height floor covers its first load.
      img = document.createElement("img");
      img.dataset.kind = "live"; img.alt = "Live camera view";
      armLiveImg(img);
      liveImgEnded = false;
      liveImgCreatedAt = Date.now();
      liveImgEndedAt = 0;
      img.src = "live.mjpg"; hero.prepend(img);
      const nf = $("noframe"); if (nf) nf.style.display = "none";
      return;
    }
    if (img.dataset.kind !== "live"){
      // Warm the MJPEG img hidden; the current picture
      // (a still, or a previous live frame) stays visible
      // until this one decodes. The old code removed the
      // current picture here and showed a 0-height <img>
      // until its first part decoded — through Ingress
      // that first part may never decode, which is a
      // collapsed hero, not a live view.
      if (!liveImgPending){
        liveImgPending = warmHeroImg("live", "live.mjpg");
        liveImgPendingSince = Date.now();
        liveImgPending.onerror = function(){
          const onlyImg = hero.querySelectorAll("img").every(i => i === liveImgPending);
          dropLivePending(); noteLiveEndedRetire();
          if (onlyImg){
            liveImgFailed = true; liveImgFailedAt = Date.now();
            if (lastHeroStatus) setHero(lastHeroStatus);
          } else {
            maybeStartLiveParser(lastHeroStatus);
          }
        };
        // Note: the pending img is promoted by the tick
        // above when naturalWidth > 0; onload is only a
        // second chance (a clean stream end).
        liveImgPending.onload = function(){
          if (liveImgPending && liveImgPending.naturalWidth > 0){
            const next = liveImgPending;
            liveImgPending = null; liveImgPendingSince = 0;
            promoteHeroImg(next); armLiveImg(next);
            liveImgEnded = false; liveImgCreatedAt = Date.now();
            liveImgEndedAt = 0;
          }
        };
      }
      const nf = $("noframe"); if (nf) nf.style.display = "none";
      return;
    }
    // A live img is showing. Pin its height, and if it has
    // never decoded past the proof window while the source
    // is still live, rescue it with the parser — do not
    // tear it down and do not fall to stills.
    if (img.naturalWidth > 0){
      pinHeroHeight();
      // Decoded-then-stalled: a plain <img> MJPEG gives JS no
      // part times, so a decoded img that stops receiving
      // parts looks live forever. After 60s with no parser
      // frame, try the parser: it promotes only on its first
      // delivered frame, so a healthy img is never removed
      // for a failed parser, and a stalled img is rescued.
      if (liveImgCreatedAt > 0 &&
          Date.now() - liveImgCreatedAt > 60000 &&
          liveParserFrameAt === 0 && !liveParserRunning)
        maybeStartLiveParser(s);
    } else if (liveImgCreatedAt > 0 &&
             Date.now() - liveImgCreatedAt > LIVE_MJPEG_PROOF_MS){
      maybeStartLiveParser(s);
    }
    return;
  }
  if (liveParserAbort){ try { liveParserAbort.abort(); } catch (e) {} liveParserAbort = null; }
  $("chipmode").textContent = s.live_mode === "snapshots"
    ? "Snapshots" : "Latest frame";
  // A live pending is dropped only when there is a visible
  // picture to keep, or when it has timed out. If it is the
  // only img in the hero, dropping it would empty the hero
  // on a transient gap — exactly the collapse this fix
  // removes — so it is kept until it decodes or times out.
  if (liveImgPending){
    const visibleImg = hero.querySelectorAll("img").find(
      i => i !== liveImgPending && i.style.visibility !== "hidden");
    if (visibleImg || Date.now() - liveImgPendingSince > LIVE_PENDING_TIMEOUT_MS)
      dropLivePending();
  }
  // v1.12.5: a transient gap (RTSP reconnect, stall) makes
  // live false for a tick or two — that must NOT tear the
  // live stream down. A live img that has not itself failed
  // stays: the server keeps it fed through gaps (re-sending
  // the last frame) and ends the stream only when the source
  // truly fails, which fires onerror and lands below with
  // the img removed. Only a failed img falls back to stills.
  // The chip above already says the feed is stale while it
  // lasts, so keeping the picture is honest, not a fake feed.
  // v1.12.9: unless the stream has ended and the source has
  // stayed dead past LIVE_DEAD_MS — then the img is a frozen
  // frame from a completed response, and it retires to the
  // newest still below. A gap shorter than that keeps the img
  // (the stream may still resume).
  // v1.12.12: an ended img never counts as "kept through a
  // gap" — a completed response cannot resume, so keeping it
  // is exactly the stuck-black failure. It retires below
  // (counted for the backoff), and the next live tick
  // re-creates the stream.
  const liveDeadMs = liveFalseSince ? Date.now() - liveFalseSince : 0;
  if (img && img.dataset.kind === "live" && !liveImgFailed &&
      !liveEndedActionable() && liveDeadMs <= LIVE_DEAD_MS) return;
  if (img && img.dataset.kind === "live" && liveParserImg === img){
    // Parser surface retiring: it is still the newest live
    // picture; the warmed still below replaces it only
    // once it decodes, so fall through to warming, not removal.
    img = null;
  }
  if (!s.has_frame){
    // No frame at all: say so in plain words. The "Waiting
    // for the first frame…" box is in the served page; make
    // sure it is visible here — a previous live img hid it,
    // and a blank hero with no message looks broken.
    // Removing the (dead) picture here is not a collapse:
    // the noframe box itself gives the hero its height.
    if (img) img.remove();
    const nf = $("noframe"); if (nf) nf.style.display = "";
    return;
  }
  // Stills fallback (s.live is false): warm the new still
  // hidden and promote it only on load. The old picture —
  // live or previous still — stays visible meanwhile, so a
  // still refresh can never collapse the hero, and a failed
  // still never replaces a good picture with a broken icon.
  // A still that is already showing and current needs nothing.
  if (img && img.dataset.kind === "frame" && !frameImgFailed &&
      s.frame_at === lastFrameAt && img.src) {
    const nf0 = $("noframe"); if (nf0) nf0.style.display = "none";
    return;
  }
  if (frameImgPending){
    if (frameImgPending.naturalWidth > 0){
      const next = frameImgPending;
      frameImgPending = null; frameImgPendingSince = 0;
      lastFrameAt = frameImgPendingAt; frameImgFailed = false;
      promoteHeroImg(next);
      const nf1 = $("noframe"); if (nf1) nf1.style.display = "none";
    } else if (Date.now() - frameImgPendingSince > LIVE_PENDING_TIMEOUT_MS){
      frameImgPending = null; frameImgFailed = true;
    }
    return;
  }
  if (!img){
    // No picture at all yet: create the still directly, as
    // before — there is nothing to collapse from.
    const direct = document.createElement("img");
    direct.dataset.kind = "frame"; direct.alt = "Latest frame the detector saw";
    direct.onerror = function(){ frameImgFailed = true; };
    direct.src = "frame.jpg?t=" + Date.now();
    hero.prepend(direct);
    lastFrameAt = s.frame_at; frameImgFailed = false;
    const nf3 = $("noframe"); if (nf3) nf3.style.display = "none";
    return;
  }
  if (img.dataset.kind !== "frame" || frameImgFailed ||
      s.frame_at !== lastFrameAt){
    frameImgPendingAt = s.frame_at;
    frameImgPending = warmHeroImg("frame", "frame.jpg?t=" + Date.now());
    frameImgPendingSince = Date.now();
    frameImgPending.onerror = function(){
      const dead = frameImgPending;
      frameImgPending = null; frameImgFailed = true;
      if (dead) dead.remove();
    };
    frameImgPending.onload = function(){
      if (frameImgPending && frameImgPending.naturalWidth > 0){
        const next = frameImgPending;
        frameImgPending = null; frameImgPendingSince = 0;
        lastFrameAt = frameImgPendingAt; frameImgFailed = false;
        promoteHeroImg(next);
        const nf2 = $("noframe"); if (nf2) nf2.style.display = "none";
      } else { const dead = frameImgPending; frameImgPending = null; frameImgFailed = true; if (dead) dead.remove(); }
    };
    return;
  }
}
// Show the detection (v1.7.1): one shared painter for the
// hero picture and the Teach live card. DETECTED — every
// threshold-passing detection in s.detections, a solid box
// with a "label · N%" chip. UNSURE — only when nothing
// passed, the best unsure-band candidate (s.live_candidate
// with its server-computed uncertain flag) as a dashed
// amber box with a "maybe · N%" chip, so the owner can
// watch it nearly catch the tail. NOTHING — no box, clean
// picture. Frame honesty: on a stills surface (stream
// false) a box is drawn only on the frame it was computed
// from (detection_frame_at must match frame_at when both
// are known; PanelState also clears the data when a newer
// frame arrives without it). On a stream surface the
// moving picture is always newer than the last scan, so a
// drawn overlay carries the "from the <time> check"
// caption — the app scans stills, never continuous tracking.
// Pet-name chip (v1.12.57): the box names the animal with
// the installer's pet_name setting when they set one (the
// status settings carry it — the same option Settings →
// Your pet saves; blank in the shipped defaults), falling
// back to the detection's own class label when it is blank.
// No name is ever baked into the page. A plain "motion"
// detection is not the pet being recognised by the model,
// so it keeps its own label.
function detName(d, s){
  const pet = s && s.settings && s.settings.pet_name
    ? String(s.settings.pet_name).trim() : "";
  if (pet && d && d.label && d.label !== "motion") return pet;
  return String((d && d.label) || "candidate").replace(/_/g, " ");
}
function paintDetections(overlay, caption, s, stream){
  if (!overlay) return;
  overlay.innerHTML = "";
  if (caption){ caption.hidden = true; caption.textContent = ""; }
  const dets = Array.isArray(s.detections) ? s.detections : [];
  let drawn = [];
  if (dets.length){
    drawn = dets.map(d => ({det: d, unsure: false}));
  } else {
    const cand = s.live_candidate;
    if (cand && cand.box && cand.uncertain)
      drawn = [{det: cand, unsure: true}];
  }
  if (!stream && s.detection_frame_at && s.frame_at &&
      s.detection_frame_at !== s.frame_at) drawn = [];
  for (const item of drawn){
    const d = item.det, b = d.box;
    if (!b) continue;
    const box = document.createElement("div");
    box.className = item.unsure ? "detbox unsure" : "detbox";
    box.style.left = (b[0] * 100) + "%";
    box.style.top = (b[1] * 100) + "%";
    box.style.width = Math.max(0, (b[2] - b[0]) * 100) + "%";
    box.style.height = Math.max(0, (b[3] - b[1]) * 100) + "%";
    const chip = document.createElement("span");
    chip.className = "detlabel";
    chip.textContent = item.unsure
      ? detName(d, s) + " — maybe · " +
        Math.round(d.confidence * 100) + "%"
      : detName(d, s) +
        " · " + Math.round(d.confidence * 100) + "%";
    // Label flip (v1.12.57): the chip normally sits above
    // the box (top: -25px in the CSS); a box whose top is
    // near the frame top would push the chip outside the
    // picture, where the hero's overflow:hidden clips the
    // name away — flip it inside the box instead, so the
    // name is always readable.
    if (b[1] < 0.07) chip.style.top = "4px";
    box.appendChild(chip);
    overlay.appendChild(box);
    // Horizontal clamp (v1.12.63): the chip is sized by
    // its text and anchored to the box's left edge, so a
    // box near the frame's right edge pushes the chip
    // past that edge, where the picture's overflow clips
    // the name away (the v1.12.61 checklist's open item;
    // the flip above only handled the top edge). Shift
    // the chip left just enough to end inside the frame
    // — never past the frame's left edge — and leave the
    // CSS default alone when the chip already fits.
    const frameW = overlay.clientWidth;
    if (frameW > 0 && chip.offsetWidth > 0){
      const over = box.offsetLeft + chip.offsetLeft +
        chip.offsetWidth - frameW;
      if (over > 0){
        let nl = chip.offsetLeft - over;
        if (box.offsetLeft + nl < 0) nl = -box.offsetLeft;
        chip.style.left = nl + "px";
      }
    }
  }
  if (stream && drawn.length && caption){
    const at = s.detection_frame_at || s.frame_at;
    caption.hidden = false;
    caption.textContent = at
      ? "from the " + new Date(at).toLocaleTimeString() + " check"
      : "from the last check";
  }
}

// Dual-model hero boxes (v1.12.76): when the status
// carries the per-model checks, the hero draws EACH
// model's own best box on the shared still \u2014 the home
// model in the pet's mint (dashed when it is only a
// maybe), the internet model in violet \u2014 every box
// labelled with the pet's name and its source ("\u00b7 my
// photos" / "\u00b7 internet"), so the owner can see which
// model found the animal on this exact picture. The
// honesty rules are paintDetections' own: on a stills
// surface a box is drawn only on the frame it was
// computed from (the checks are bound to
// detection_frame_at, like the detections), and on a
// stream surface the "from the <time> check" caption
// covers them.
function paintModelBoxes(overlay, caption, s, stream){
  if (!overlay) return;
  overlay.innerHTML = "";
  if (caption){ caption.hidden = true; caption.textContent = ""; }
  if (!stream && s.detection_frame_at && s.frame_at &&
      s.detection_frame_at !== s.frame_at) return;
  const mc = s.model_checks || {};
  const entries = [
    {check: mc.home, source: "my photos",
     cls: "detbox", labelCls: "detlabel"},
    {check: mc.internet, source: "internet",
     cls: "netbox", labelCls: "netlabel"},
  ];
  let drawn = 0;
  for (const e of entries){
    const c = e.check;
    if (!c || !c.active || !c.box) continue;
    if (c.state !== "found" && c.state !== "maybe") continue;
    const b = c.box;
    const box = document.createElement("div");
    box.className = e.cls + (c.state === "maybe" ? " unsure" : "");
    box.style.left = (b[0] * 100) + "%";
    box.style.top = (b[1] * 100) + "%";
    box.style.width = Math.max(0, (b[2] - b[0]) * 100) + "%";
    box.style.height = Math.max(0, (b[3] - b[1]) * 100) + "%";
    const chip = document.createElement("span");
    chip.className = e.labelCls;
    const nm = detName({label: c.label || "bearded_dragon"}, s);
    chip.textContent = c.state === "maybe"
      ? nm + " \u00b7 " + e.source + " \u2014 maybe \u00b7 " +
        Math.round(c.confidence * 100) + "%"
      : nm + " \u00b7 " + e.source + " \u00b7 " +
        Math.round(c.confidence * 100) + "%";
    if (b[1] < 0.07) chip.style.top = "4px";
    box.appendChild(chip);
    overlay.appendChild(box);
    drawn++;
  }
  if (stream && drawn && caption){
    const at = s.detection_frame_at || s.frame_at;
    caption.hidden = false;
    caption.textContent = at
      ? "from the " + new Date(at).toLocaleTimeString() + " check"
      : "from the last check";
  }
}
// No-model state (v1.12.76): when NEITHER model is
// running \u2014 both switched off, or files missing \u2014 the
// Live tab says so in plain words instead of leaving a
// silent picture. What detection falls back to (motion,
// or unavailable when motion is off too) is named from
// the same ai_status the rest of the panel uses.
function renderNoModel(s){
  const el = $("nomodel");
  if (!el) return;
  const mc = s.model_checks;
  const ai = s.ai_status || {};
  const homeOn = mc ? !!(mc.home && mc.home.active) : !!ai.ai_on;
  const netOn = mc ? !!(mc.internet && mc.internet.active) : false;
  if (homeOn || netOn){ el.hidden = true; el.textContent = ""; return; }
  el.hidden = false;
  el.textContent = "No AI model is watching \u2014 " +
    (ai.mode === "unavailable"
      ? "detection is unavailable (motion is off too)."
      : "detection is motion only.");
}
// Live overlays switch (v1.12.76): the Settings option
// show_live_overlays, default ON — absent, or anything
// but an explicit false, means on, so installs that
// predate the option keep exactly today's behaviour. It
// gates ONLY the Live hero surface (renderHeroDetections):
// the pet's detection box and the cage-object outlines
// below. The Teach card's own overlay is a teaching tool
// and is not gated.
function liveOverlaysOn(s){
  return !(s && s.settings &&
           s.settings.show_live_overlays === false);
}
let liveObjectsChoice = null;
let liveObjectsToggleWired = false;
let lastLiveStatus = null;
function liveObjectsOn(s){
  if (typeof liveObjectsChoice === "boolean") return liveObjectsChoice;
  return !(s && s.settings && s.settings.show_cage_object_outlines === false);
}
function syncLiveObjectsToggle(s){
  const toggle = $("liveobjects");
  if (!toggle) return;
  if (liveObjectsChoice === null){
    try {
      const saved = localStorage.getItem("bearded-dragon-live-objects");
      if (saved !== null) liveObjectsChoice = saved === "true";
    } catch (e) {}
  }
  toggle.checked = liveObjectsOn(s);
  if (!liveObjectsToggleWired){
    liveObjectsToggleWired = true;
    toggle.addEventListener("change", () => {
      liveObjectsChoice = toggle.checked;
      try { localStorage.setItem("bearded-dragon-live-objects", String(liveObjectsChoice)); } catch (e) {}
      if (typeof lastLiveStatus !== "undefined" && lastLiveStatus)
        renderHeroDetections(lastLiveStatus);
    });
  }
}
// Cage-object outlines on the Live hero (v1.12.76): the
// owner asked to SEE that the AI knows the objects it
// watches ("Can we have the outline pop up on them too
// so we know the AI is knowing what they are too?").
// Each watched object's rectangle is painted pale blue
// with its name — deliberately unlike the pet's mint
// box and the amber dashed maybe — and an object whose
// last check says MOVED gets a dashed red outline and a
// "· moved" name tag. The state painted is the SAME
// per-cycle object state the Zones cards render (the
// status cage_objects, through the same
// cageVisibleObjects filter), so Live and Zones can
// never disagree; it comes from the last completed scan
// cycle, and on a stream surface the shared "from the
// <time> check" caption covers these outlines too when
// the detection painter did not already show it.
// Display only: nothing here reads or changes any
// detection state.
function paintHeroObjects(overlay, caption, s, stream){
  if (!overlay) return;
  if (!liveObjectsOn(s))
    return;
  const listed = Array.isArray(s.cage_objects) ? s.cage_objects : [];
  const objs = typeof cageVisibleObjects === "function"
    ? cageVisibleObjects(listed) : listed;
  let drawn = 0;
  for (const o of objs){
    const b = o && o.box;
    if (!b || b.length < 4) continue;
    const moved = o.status === "moved";
    const box = document.createElement("div");
    box.className = moved ? "objbox moved" : "objbox";
    box.style.left = (b[0] * 100) + "%";
    box.style.top = (b[1] * 100) + "%";
    box.style.width = Math.max(0, (b[2] - b[0]) * 100) + "%";
    box.style.height = Math.max(0, (b[3] - b[1]) * 100) + "%";
    const chip = document.createElement("span");
    chip.className = "objlabel";
    chip.textContent = String(o.name || "object") +
      (moved ? " · moved" : "");
    // Same top-edge flip as the detection chip: a box
    // near the frame top keeps its name inside the
    // picture instead of clipped above it.
    if (b[1] < 0.07) chip.style.top = "4px";
    box.appendChild(chip);
    overlay.appendChild(box);
    drawn++;
  }
  if (stream && drawn && caption && caption.hidden){
    const at = s.detection_frame_at || s.frame_at;
    caption.hidden = false;
    caption.textContent = at
      ? "from the " + new Date(at).toLocaleTimeString() + " check"
      : "from the last check";
  }
}
function renderHeroDetections(s){
  lastLiveStatus = s;
  syncLiveObjectsToggle(s);
  // Live overlays switch (v1.12.76): off clears the hero
  // overlay and its caption and paints nothing — BOTH
  // the pet's box and the object outlines are gated, on
  // this surface only.
  if (!liveOverlaysOn(s)){
    const ov = $("herooverlay"), cap = $("herocaption");
    if (ov) ov.innerHTML = "";
    if (cap){ cap.hidden = true; cap.textContent = ""; }
    return;
  }
  // Stream flag (v1.12.57): stream treatment follows the
  // picture actually on show, not only s.live. During a
  // transient stream stall setHero keeps the live <img>
  // visible (up to LIVE_DEAD_MS) while s.live flips false —
  // that picture is still the stream's, so its box keeps
  // stream treatment (no stills frame-pairing, and the
  // "from the <time> check" caption stays) instead of the
  // box dropping mid-stall. A warmed-but-hidden live <img>
  // does not count: it is not the picture on show.
  let stream = !!s.live;
  if (!stream){
    const hero = $("hero");
    const imgs = hero ? hero.querySelectorAll("img") : [];
    for (let i = 0; i < imgs.length; i++){
      const im = imgs[i];
      if (im.dataset && im.dataset.kind === "live" &&
          im.style.visibility !== "hidden"){
        stream = true; break;
      }
    }
  }
  // Dual-model (v1.12.76): with per-model checks in
  // the status, each model's own box is drawn (source-
  // labelled); without them, the combined painter runs
  // exactly as before.
  if (s.model_checks &&
      (s.model_checks.home || s.model_checks.internet))
    paintModelBoxes($("herooverlay"), $("herocaption"), s, stream);
  else
    paintDetections($("herooverlay"), $("herocaption"), s, stream);
  paintHeroObjects($("herooverlay"), $("herocaption"), s, stream);
}
// Hero chips (v1.9.6, Figma): built ONLY from the live
// status — the top detection's label and confidence, and
// the animal's current zone from today's activity. No
// detection, no chips; nothing here is ever an example.
function renderHeroChips(s){
  const box = $("herochips");
  if (!box) return;
  const dets = Array.isArray(s.detections) ? s.detections : [];
  const top = dets.length ? dets[0]
    : (s.live_candidate && s.live_candidate.uncertain
      ? s.live_candidate : null);
  if (!top || top.confidence === null || top.confidence === undefined){
    box.innerHTML = ""; return;
  }
  const label = String(top.label || top.name || "candidate")
    .replace(/_/g, " ");
  const chips = [esc(label),
    Math.round(top.confidence * 100) + "% confidence"];
  const act = Array.isArray(s.activity_today) && s.activity_today.length
    ? s.activity_today[0] : null;
  const zone = act && act.current_zone;
  if (zone && zone !== "unknown")
    chips.splice(1, 0, esc(String(zone).replace(/_/g, " ")) + " zone");
  box.innerHTML = chips.map(c =>
    '<span class="hchip">' + c + '</span>').join("");
}
function fmtDur(mins){
  if (mins === null || mins === undefined || isNaN(mins)) return "—";
  const m = Math.round(mins);
  if (m < 60) return m + " min";
  return Math.floor(m / 60) + " h " + String(m % 60).padStart(2, "0") + " min";
}
// Today at a glance (v1.9.6, Figma): Basking / Hide /
// Active / Resting from status().activity_today — the
// same ActivityTracker snapshots the full report uses.
// Tracking off or no data yet: an honest line, never
// Figma's example numbers.
function renderToday(s){
  const box = $("today");
  if (!box) return;
  const act = Array.isArray(s.activity_today) && s.activity_today.length
    ? s.activity_today[0] : null;
  if (!act){
    const off = s.settings && s.settings.activity_enabled === false;
    box.innerHTML = '<span class="sub">' +
      (off ? "Activity tracking is off."
           : "No activity data yet today.") + '</span>';
    return;
  }
  const tiles = [
    ["Basking", fmtDur(act.basking_minutes), ""],
    ["Hide", fmtDur(act.hide_minutes), ""],
    ["Active", fmtDur(act.active_minutes), ""],
    ["Resting", fmtDur(act.rest_minutes), ""],
  ];
  box.innerHTML = tiles.map(t =>
    '<div class="tile"><div class="k">' + esc(t[0]) + '</div>' +
    '<div class="v ' + t[2] + '">' + esc(t[1]) + '</div></div>').join("");
}
// Audio & handling (v1.11.0): the RTSP stream's audio track,
// measured for loudness and discarded — no audio is recorded
// or stored. status()["audio"] carries the state; the last
// handling event (if any) is shown with its time.
// Live noise bar (v1.12.39, Audio & handling only, under the Listening
// line, before the no-recording paragraph): one horizontal bar
// from status audio last_rms plus a small graph of the last 20
// tick values (~60s at the 3s tick). v1.12.51: the bar + graph
// render in BOTH listening and silent states (silent keeps its
// history, so it shows a flat near-zero bar, not no bar), use the
// sqrt display scale in audioNoisePct, and carry a spike-threshold
// marker at audioThresholdPct() (RMS 0.08). Off / no-track / error
// stay plain text with no bar, saying why. No audio is played,
// recorded, stored, or sent anywhere, and nothing is overlaid on
// the Live hero or on any snapshot.
let audioNoiseHistory = [];
// Noise display scale (v1.12.51): square-root, NOT linear.
// Linear round(rms*100) made the old bar flat for real near-silence:
// 0.004 -> 0%, 0.0002 -> 0%, so a working bar looked dead. Sqrt keeps
// the display honest and monotonic while making tiny RMS visible:
// 0.0002 -> 1%, 0.0030 -> 5%, 0.005 -> 7%, 0.08 (spike threshold) ->
// 28%, 0.5 -> 71%, 1.0 -> 100%. RMS itself is still shown unrounded
// to 4 decimals beside the bar, so the scale never invents loudness.
function audioNoisePct(rms){
  const v = Number(rms);
  if (!isFinite(v) || v <= 0) return 0;
  return Math.max(1, Math.min(100, Math.round(Math.sqrt(Math.min(v, 1)) * 100)));
}
function audioThresholdPct(){
  return audioNoisePct(0.08);
}
function renderAudio(s){
  const box = $("audio");
  if (!box) return;
  const a = s.audio || {};
  if (!a.enabled){
    audioNoiseHistory = [];
    box.innerHTML = '<span class="sub">Audio listening is off — bar shows nothing until audio is on. Turn it on in Settings (Camera &amp; scanning) to hear handling noises.</span>';
    return;
  }
  const st = a.status || "no_audio";
  let html;
  let noiseBarHtml = "";
  if (st === "listening"){
    html = "Listening — measuring how loud the room is.";
  } else if (st === "silent"){
    // v1.12.51: silent must NOT clear the history or drop the bar —
    // that was the 1.12.50 bug: silent showed text + RMS only, so
    // the owner saw the bar vanish exactly when sound went quiet.
    // Silent keeps ticking: each near-zero tick appends a flat bar
    // to the graph, so the graph proves it is still updating.
    html = "Audio is silent — the app is receiving near-silence (RMS below 0.005), not live mic sound. Check the camera mic is on and the RTSP audio track is the mic track, not a silent track. This is not a missing track and not an ffmpeg error.";
  } else if (st === "no_audio"){
    audioNoiseHistory = [];
    html = "The stream has no audio track, so no live noise can be heard.";
  } else if (st === "error"){
    audioNoiseHistory = [];
    html = "Audio is not working: " + esc(a.error || "unknown error");
  } else {
    audioNoiseHistory = [];
    html = "Audio: " + esc(st);
  }
  if (a.last_rms !== null && a.last_rms !== undefined)
    html += ' <div class="meta">Last noise level: RMS ' +
      Number(a.last_rms).toFixed(4) + '</div>';
  if (a.last_spike_at)
    html += ' <div class="meta">Last loud noise: ' +
      fmtTime(a.last_spike_at) + '</div>';
  const h = a.last_handling;
  if (h){
    const dir = h.direction === "taken_out" ? "taken out of the cage"
      : h.direction === "put_in" ? "put back in the cage" : "handled";
    html += ' <div class="meta">Last possible handling: __PET_NAME_CAP__ ' +
      esc(dir) + ' — ' + fmtTime(h.at) + '</div>';
  }
  if (st === "listening" || st === "silent"){
    const rms = (a.last_rms !== null && a.last_rms !== undefined)
      ? Number(a.last_rms) : null;
    if (rms !== null && isFinite(rms)){
      audioNoiseHistory.push(audioNoisePct(rms));
      if (audioNoiseHistory.length > 20)
        audioNoiseHistory = audioNoiseHistory.slice(-20);
    }
    // Bar under BOTH the status line and the Last noise level
    // line (appended after the metas), still inside #audio,
    // before the no-recording paragraph. Always rendered here,
    // even with no level yet (0% flat bar) and even in silent
    // (near-zero flat bar) — never text-only in these states.
    noiseBarHtml = ' <div class="noise-bar" id="noise-bar"><i style="width:' +
      (rms !== null && isFinite(rms) ? audioNoisePct(rms) : 0) + '%"></i>' +
      '<span class="noise-threshold" style="left:' + audioThresholdPct() + '%"></span></div>' +
      ' <div class="noise-graph" id="noise-graph">' +
      audioNoiseHistory.map(p =>
        '<i style="height:' + p + '%"></i>').join("") + '</div>' +
      ' <div class="meta">Live noise — last 60 seconds, one bar per tick. Noise-spike threshold RMS 0.0800 at the marker.</div>';
    if (rms === null || !isFinite(rms))
      noiseBarHtml += ' <div class="meta">No noise level yet.</div>';
  }
  html += noiseBarHtml;
  box.innerHTML = html;
}
function render(s){
  // Pick up the current form token first (v1.5.5): if the app
  // restarted since this page loaded, this is a new boot's
  // token and every button below depends on it.
  if (s.form_token) FORM_TOKEN = s.form_token;
  const ub = $("updatebanner");
  if (s.update && s.update.latest){
    ub.style.display = "flex";
    ub.innerHTML = '<span>Update available: ' + esc(s.update.latest) +
      ' (you have ' + esc(s.update.current) + ')</span>' +
      (s.update.slug
        ? '<a href="/hassio/addon/' + encodeURIComponent(s.update.slug) +
          '/info">Install in Home Assistant</a>'
        : '');
  } else { ub.style.display = "none"; }
  // Status pill (v1.12.2): the pill must show the CURRENT frame
  // state, not the last detection cycle's verdict. The worker
  // only runs a cycle every scan_interval (up to 60s apart in
  // backoff), so camera_ok can still say "failed" long after
  // the stream recovered — while the live view already shows
  // frames (the owner's 14:32 log: pill "unreachable" while
  // frames started flowing seconds later). The live source's
  // ok() is evaluated fresh on every status call (the reader
  // thread's own 10s fresh window), so s.live is the live
  // signal: frames flowing right now. A fresh still frame
  // (snapshots, or a recent cycle) counts too — fresh means
  // within the worker's longest gap between cycles (60s
  // backoff cap) or three scan intervals, whichever is
  // longer, so a slow-but-healthy scan rhythm never reads as
  // down. Only when there is no live stream and no fresh
  // frame does the pill say unreachable. A frozen picture
  // stays "Frozen frame": the camera is reachable, the
  // image is not moving.
  const scanMs = (s.settings && s.settings.source_mode === "http_jpeg" && s.settings.http_jpeg_scan_interval
    ? Number(s.settings.http_jpeg_scan_interval)
    : s.settings && s.settings.scan_interval
    ? Number(s.settings.scan_interval) : 10) * 1000;
  const freshStillMs = Math.max(60000, 3 * scanMs);
  const frameAgeMs = s.frame_at
    ? Date.now() - new Date(s.frame_at).getTime() : Infinity;
  const frameFresh = s.has_frame && isFinite(frameAgeMs) &&
    frameAgeMs <= freshStillMs;
  const cam = $("camstate");
  if (s.stale && s.has_frame){ cam.innerHTML = '<span class="dot"></span>Frozen frame'; cam.className = "badge warn"; }
  else if (s.live || frameFresh){ cam.innerHTML = '<span class="dot"></span>Camera OK'; cam.className = "badge"; }
  else if (s.camera_ok === null){ cam.innerHTML = '<span class="dot"></span>Waiting'; cam.className = "badge"; }
  else if (!s.camera_ok){ cam.innerHTML = '<span class="dot"></span>Camera unreachable'; cam.className = "badge bad"; }
  else { cam.innerHTML = '<span class="dot"></span>Camera OK'; cam.className = "badge"; }
  // Tooltip: the live state in plain words — source, last
  // frame time, and the error when there is one. The pill
  // itself stays one short phrase. The source label is
  // host-only / entity id by construction, never a URL.
  const _last = s.frame_at
    ? new Date(s.frame_at).toLocaleTimeString() : "";
  cam.title = [
    s.source_label || (s.source_mode === "home_assistant_camera"
      ? "Home Assistant camera" : "RTSP stream"),
    _last ? "last frame " + _last : "no frame yet",
    s.camera_error || ""
  ].filter(Boolean).join(" · ");
  // Version pill (v1.9.6, Figma header): the running
  // add-on's version from the update check, when the
  // check has actually reported one — never guessed.
  const vp = $("versionpill");
  if (vp){
    const cur = s.update && s.update.current;
    if (cur){ vp.hidden = false; vp.textContent = "v" + cur; }
    else vp.hidden = true;
  }
  $("modetext").textContent = (s.mode === "model" ? "AI model" : "Motion only") +
    " · " + s.camera_entity;
  $("frameat").textContent = s.live
    ? (s.live_source === "rtsp" ? "Live through RTSP stream"
       : s.live_source === "ha" ? "Live through Home Assistant camera"
       : "")
    : s.live_mode === "snapshots"
      ? "Snapshots — the camera's stream didn't answer, showing " +
        "the newest pictures instead"
      : (s.frame_at ? "Frame " + ageText(s.frame_at) + " · " + new Date(s.frame_at).toLocaleTimeString() : "");
  // Camera (v1.11.0 RTSP, v1.12.0 choice): the status row
  // that says what detection is actually using — the
  // worker's source label (RTSP host only, never the full
  // URL; HA entity id) — so the owner can see the source's
  // state without digging out the full report. The live view
  // above is the same source's picture (its source is the
  // "Live through …" line).
  const fs = $("camerasource");
  if (fs){
    // Plain words end to end (v1.9.10): the worker sends
    // "Connected — receiving frames" etc., not machine
    // values — match both, so the dot always agrees with
    // the words beside it. Connected = green, connecting =
    // amber (unsure), every failure = red.
    const _cs = String(s.camera_status ||
      "Connecting to RTSP stream");
    const _label = s.source_label ||
      (s.source_mode === "home_assistant_camera"
        ? "Home Assistant camera"
        : "RTSP stream");
    let t = "Camera: " + _label + " — " + _cs;
    if (s.frame_source && s.frame_source !== "none"){
      t += " · frame from " + _label + " (" + s.frame_source + ")";
    }
    if (s.camera_last_frame_at){
      t += " · last frame " +
        new Date(s.camera_last_frame_at).toLocaleTimeString();
    }
    if (s.frame_failures){
      t += " · " + s.frame_failures + " failed frame" +
        (s.frame_failures === 1 ? "" : "s") + " in a row";
    }
    if (window.matchMedia && window.matchMedia("(max-width: 640px)").matches){
      t = "Camera: " + _cs;
      if (s.camera_last_frame_at)
        t += " · " + new Date(s.camera_last_frame_at).toLocaleTimeString();
    }
    fs.textContent = t;
    const cd = $("cameradot");
    if (cd){
      cd.className = "dot " + ((_cs === "connected" ||
        _cs === "Connected — receiving frames") ? "ok" :
        (_cs === "connecting" ||
         _cs === "Connecting to RTSP stream" ||
         _cs === "Connecting to Home Assistant camera" ||
         _cs.indexOf("No camera chosen yet") === 0) ? "warn" : "bad");
    }
  }
  setHero(s);
  renderHeroDetections(s);
  renderNoModel(s);
  renderHeroChips(s);
  renderToday(s);
  renderAudio(s);
  $("cards").innerHTML = s.classes.filter(c => c.name !== "heating_lamp").map(c =>
    '<div class="card"><div class="name">' + esc(c.name.replace(/_/g, " ")) + '</div>' +
    '<div class="verdict ' + (c.present ? "present" : "absent") + '">' +
    (c.present === null ? "—" : c.present ? "Present" : "Not seen") + '</div>' +
    (c.confidence === null || c.confidence === undefined ? "" :
      '<div class="bar"><i style="width:' + Math.round(c.confidence * 100) + '%"></i></div>' +
      '<div class="meta">Confidence ' + Math.round(c.confidence * 100) + '%</div>') +
    '<div class="meta">Last seen ' + fmtTime(c.last_seen) + '</div></div>').join("") ||
    '<div class="sub">Waiting for the first scan…</div>';
  $("events").innerHTML = s.events.length ? s.events.map(e =>
    '<div class="event">' +
    (e.snapshot ? '<img src="snapshots/' + encodeURIComponent(e.snapshot) + '" alt="">' : "") +
    '<div><div class="what">' + esc(e.class.replace(/_/g, " ")) + " " + esc(e.kind) + '</div>' +
    '<div class="when">' + fmtTime(e.at) + '</div></div>' +
    '<span class="pill ' + (e.kind === "appeared" ? "on" : "off") + '">' +
    (e.kind === "appeared" ? "present" : "absent") + '</span></div>').join("")
    : '<span class="sub">No presence changes yet.</span>';
  const key = s.snapshots.join(",");
  if (key !== lastSnaps){
    lastSnaps = key;
    // v1.12.19: the Snapshots gallery lives in the Teach tab
    // only (teachsnaps) — it was removed from the Live tab
    // at the owner's request, since it already lives in a
    // training spot. The Teach-button binding below is
    // document-wide, so it picks up the Teach gallery's
    // buttons. Snapshot saving itself is untouched.
    const snapsHtml = s.snapshots.length ? s.snapshots.map(n =>
      '<div class="snap"><img src="snapshots/' + encodeURIComponent(n) + '" alt="">' +
      '<div class="cap">' + esc(snapCaption(n)) + '</div>' +
      '<button type="button" class="teachbtn" data-snapteach="' +
      esc(n) + '">Teach</button></div>').join("")
      : '<span class="sub">None yet.</span>';
    const teachSnaps = $("teachsnaps");
    if (teachSnaps) teachSnaps.innerHTML = snapsHtml;
    // Teach from ANY snapshot (v1.9.0): every snapshot's Teach
    // button focuses the same ask on that snapshot — the
    // lesson files as a copy, the snapshot file stays on disk
    // but leaves this gallery queue once taught (v1.12.19).
    document.querySelectorAll("[data-snapteach]").forEach(btn => {
      btn.addEventListener("click", () => {
        focusedAsk = {kind: "snapshot",
                      filename: btn.getAttribute("data-snapteach")};
        askKey = ""; tick();
        const spot = $("askspot");
        if (spot) spot.scrollIntoView({block: "nearest"});
      });
    });
  }
  const tiles = [
    ["Detector", s.mode === "model" ? "AI model" : "Motion only", "plain"],
    ["Scan interval", (s.meta.scan_interval_s ?? "—") + "s", ""],
    ["Snapshots", s.snapshot_count, "amber"],
    ["Frames to label", s.uncertain_waiting, ""],
    ["Camera failures today", s.failures_today, s.failures_today ? "amber" : ""],
    ["Started", fmtTime(s.started_at), "plain"],
  ];
  const sys = s.system || {};
  const pcTile = (label, value, warn) => value === null || value === undefined
    ? [label, "not available", "plain"]
    : [label, value, warn ? "bad" : ""];
  tiles.push(
    pcTile("PC CPU", sys.cpu_percent == null ? null : Math.round(sys.cpu_percent) + "%",
           sys.cpu_percent != null && sys.cpu_percent >= 90),
    pcTile("Add-on CPU", sys.process_cpu_percent == null ? null : Math.round(sys.process_cpu_percent) + "%",
           sys.process_cpu_percent != null && sys.process_cpu_percent >= 90),
    pcTile("PC CPU temp", sys.cpu_temp_c == null ? null : Math.round(sys.cpu_temp_c) + "°C",
           sys.cpu_temp_c != null && sys.cpu_temp_c >= 80),
    pcTile("PC memory", sys.mem_percent == null ? null : Math.round(sys.mem_percent) + "%", false),
    pcTile("PC load (1 min)", sys.load1 == null ? null : sys.load1, false),
    ["PC GPU", sys.gpu_percent == null ? "not used" : Math.round(sys.gpu_percent) + "%", "plain"],
  );
  const sysEl = $("system");
  if (sysEl) sysEl.innerHTML = tiles.map(t =>
    '<div class="tile"><div class="k">' + esc(t[0]) + '</div>' +
    '<div class="v ' + t[2] + '">' + esc(t[1]) + '</div></div>').join("");
  renderSettings(s);
  renderTeach(s);
  renderAsk(s);
  renderTeachManual(s);
  renderTeachList(s);
  renderLessons(s);
  renderProgress(s);
  renderDiagnostics(s);
  renderSupport(s);
  renderBehaviour(s);
  renderActivityToggle(s);
  renderAiToggles(s);
  renderFeeding(s);
  cameraShift = s.camera_shift || null;
  objectMove = s.object_move || null;
  renderZones(s);
  renderCageObjects(s);
}
// Diagnostics, behaviour history, feeding (v1.10.0): rendered
// from the status tick. Diagnostics only change when the owner
// taps "Run all checks" (the result is cached server-side);
// behaviour/feeding show real tracker data, or an honest
// "no data yet" — never example numbers.
function renderDiagnostics(s){
  const el = $("diagnostics");
  if (!el) return;
  const d = s.diagnostics;
  let html = '<div>Camera status: <b>' + esc(s.camera_status || "unknown") + '</b></div>';
  html += '<div class="sub">Frame source now: ' + esc(s.frame_source || "none yet") +
    (s.frame_at ? ' (last frame ' + esc(s.frame_at) + ')' : '') +
    (s.stale ? ' — frame is stale' : '') + '.</div>';
  if (!d || !d.checks){
    html += '<div class="sub">Diagnostics not run yet — tap "Run all checks".</div>';
    el.innerHTML = html;
    return;
  }
  html += '<div class="sub">Last run: ' + esc(d.at || "") + ' — ' + esc(d.summary || "") + '.</div>';
  html += d.checks.map(c =>
    '<div><b>' + esc(c.label) + ':</b> ' + esc(c.status) + ' — ' + esc(c.detail) + '</div>').join("");
  const hist = s.source_history || [];
  if (hist.length){
    html += '<div class="sub">Frame source changes (newest first):</div>' +
      hist.slice().reverse().map(h =>
        '<div class="sub">' + esc(h.at || "") + ': ' + esc(String(h.from)) + ' → ' + esc(String(h.to)) + ' — ' + esc(h.reason || "") + '</div>').join("");
  }
  el.innerHTML = html;
}
function renderBehaviour(s){
  const el = $("behaviour");
  if (!el) return;
  const b = s.behaviour || {};
  const hourly = b.hourly || [];
  const trend = b.trend || [];
  const timeline = b.timeline || [];
  if (!hourly.length && !trend.length && !timeline.length){
    el.innerHTML = '<span class="sub">No behaviour history yet — activity tracking records it once __PET_NAME__ is seen.</span>';
    return;
  }
  // v1.12.65 honest display: a zone column appears only when
  // that zone is actually drawn — an undefined zone is named
  // once in words instead of printing a fake 0.0 forever — and
  // the counters that hold most real days (elsewhere / unknown /
  // rest) are shown instead of hidden.
  const zd = b.zones_defined || {basking: true, hide: true, feed: true};
  const zoneDefs = [["basking", "Basking"], ["hide", "Hide"], ["feed", "Feed"]];
  const shownZones = zoneDefs.filter(z => zd[z[0]]);
  const missingZones = zoneDefs.filter(z => !zd[z[0]]);
  const zoneHead = shownZones.map(z => z[0]).join(" / ");
  const zoneVals = (row) => shownZones.map(z =>
    z[0] + " " + (row[z[0] + "_s"] / 60).toFixed(1)).join(", ");
  let html = "";
  if (missingZones.length){
    html += missingZones.map(z => '<div class="sub">No ' + z[1] +
      ' zone drawn — ' + z[0] + ' time is not tracked.</div>').join("");
  }
  // Hide the empty report (owner's ask, 2026-10-27): when
  // nothing actually happened, the breakdown is a page of
  // zeros, so the tables and the timeline below do not render
  // at all — only the zone notes above (setup honesty, not
  // activity data) stay. Activity means any recorded zone /
  // active / rest time or basking visit in anything the report
  // would show (hourly rows and history days alike); unknown
  // time NEVER counts — a day the camera watched but
  // presence was never confirmed is still an empty day — and the
  // timeline alone does not count either: it renders only
  // when the counters show activity (a lone zone_exit on an
  // otherwise all-zero day is still an empty report, exactly
  // the screenshot that prompted this). Activity tracking OFF
  // is untouched: with it off there is no tracker and no rows,
  // so the "No behaviour history yet" case above already
  // covers it, and the explicit check here keeps that promise
  // even if rows were somehow present. The full report's
  // Behaviour section applies the same rule (see full_report).
  const actKeys = ["basking_s", "hide_s", "feed_s", "elsewhere_s",
                   "active_s", "rest_s"];
  const rowHasActivity = (row) =>
    actKeys.some(k => (Number(row[k]) || 0) > 0) ||
    (Number(row.basking_visits) || 0) > 0;
  const showReport =
    (s.settings && s.settings.activity_enabled === false) ||
    hourly.some(rowHasActivity) || trend.some(rowHasActivity);
  if (hourly.length && showReport){
    html += '<div class="sub">Today by hour (minutes' +
      (zoneHead ? " " + zoneHead : "") + ' / elsewhere / unknown):</div>' +
      hourly.map(h => '<div>' + String(h.hour).padStart(2, "0") + ':00 — ' +
        (shownZones.length ? zoneVals(h) + ', ' : '') +
        'elsewhere ' + (h.elsewhere_s / 60).toFixed(1) +
        ', unknown ' + (h.unknown_s / 60).toFixed(1) + '</div>').join("");
  }
  if (trend.length && showReport){
    html += '<div class="sub">Last ' + trend.length + ' days (minutes' +
      (zoneHead ? " " + zoneHead : "") + ' / elsewhere / unknown / active / rest):</div>' +
      trend.map(d => '<div>' + esc(d.date) + ' — ' +
        (shownZones.length ? zoneVals(d) + ', ' : '') +
        'elsewhere ' + (d.elsewhere_s / 60).toFixed(1) +
        ', unknown ' + (d.unknown_s / 60).toFixed(1) +
        ', active ' + (d.active_s / 60).toFixed(1) +
        ', rest ' + (d.rest_s / 60).toFixed(1) + '</div>').join("");
  }
  if (timeline.length && showReport){
    html += '<div class="sub">Timeline (newest first):</div>' +
      timeline.slice(0, 10).map(e => '<div>' + esc(e.ts || "") + ' — ' + esc(e.type) +
        (e.zone ? ' (' + esc(e.zone) + ')' : '') + ' — ' + esc(e.detail || "") + '</div>').join("");
  }
  el.innerHTML = html;
}
// Activity tracking ON/OFF toggle (v1.12.22): synced from the
// 3-second status tick's settings.activity_enabled — the same
// value renderToday reads for "Activity tracking is off." — so
// the switch, the Today tiles, and the full report always agree.
// The tick never fights a click in progress (activeElement guard).
function renderActivityToggle(s){
  const tg = $("activity-enabled-toggle");
  const tx = $("activity-status-text");
  const on = !!(s.settings && s.settings.activity_enabled);
  if (tg && document.activeElement !== tg) tg.checked = on;
  if (tx) tx.textContent = on
    ? "Activity tracking is on — behaviour history records as __PET_NAME__ is seen."
    : "Activity tracking is off.";
}
function renderFeeding(s){
  const el = $("feeding");
  if (!el) return;
  const f = s.feeding || {};
  const events = f.events || [];
  let html = "";
  if (events.length){
    html += '<div class="sub">Possible feeding events (labelled possible — not proof __PET_NAME__ ate):</div>' +
      events.map(e => '<div>' + esc(e.ts || "") + ' — possible feeding' +
        (typeof e.confidence === "number" ? ' (confidence ' + e.confidence.toFixed(2) + ')' : '') +
        ' — verdict: ' + esc(e.verdict || "not answered") +
        ' <button type="button" class="askbtn" data-feed-yes="' + e.id + '">Yes, that was feeding</button>' +
        ' <button type="button" class="askbtn no" data-feed-no="' + e.id + '">No, not feeding</button></div>').join("");
  } else {
    html += '<div class="sub">No possible feeding events yet.</div>';
  }
  el.innerHTML = html;
  el.querySelectorAll("[data-feed-yes]").forEach(b => b.addEventListener("click", () => confirmFeeding(b.getAttribute("data-feed-yes"), "yes")));
  el.querySelectorAll("[data-feed-no]").forEach(b => b.addEventListener("click", () => confirmFeeding(b.getAttribute("data-feed-no"), "no")));
}
function renderSupport(s){
  const dl = $("support-download");
  if (dl) dl.href = "api/diagnostics-bundle?token=" + encodeURIComponent(FORM_TOKEN);
  const stateEl = $("support-diag-state");
  if (stateEl){
    const d = s.diagnostics;
    if (!d || !d.at) stateEl.textContent = "Diagnostics: not run yet — tap Copy support report, so the report is current.";
    else stateEl.textContent = "Diagnostics last run: " + d.at + " — " + (d.summary || "");
  }
}
async function copySupportReport(){
  const msg = $("supportmsg");
  if (msg) msg.textContent = "Running checks…";
  try {
    const out = await postForm("diagnostics/run", {});
    if (!out.ok) throw new Error(out.message || "checks failed");
  } catch (e) {
    if (msg) msg.textContent = "Could not run the checks — the report was not copied.";
    return;
  }
  try {
    const r = await fetch("api/diagnostics-bundle?token=" + encodeURIComponent(FORM_TOKEN), {cache: "no-store"});
    if (!r.ok) throw new Error("bundle unavailable");
    const text = await r.text();
    if (navigator.clipboard && navigator.clipboard.writeText){
      await navigator.clipboard.writeText(text);
    } else {
      const ta = document.createElement("textarea");
      ta.value = text; document.body.appendChild(ta);
      ta.select(); document.execCommand("copy"); ta.remove();
    }
    if (msg) msg.textContent = "Copied — paste it to your AI or attach it to a bug report.";
  } catch (e) {
    if (msg) msg.textContent = "Could not copy the report.";
  }
  tick();
}
async function postForm(path, fields){
  const body = new URLSearchParams(fields);
  body.set("token", FORM_TOKEN);
  const r = await fetch(path, {method: "POST", body});
  return r.json();
}
async function testConnection(){
  const msg = $("support-connmsg");
  if (msg) msg.textContent = "Testing camera…";
  try {
    const out = await postForm("test-connection", {});
    if (msg) msg.textContent = out.ok ? out.detail : out.detail;
  } catch (e) { if (msg) msg.textContent = "Could not test the connection."; }
}
async function confirmFeeding(id, verdict){
  const msg = $("feedmsg");
  try {
    const out = await postForm("feeding/confirm", {event_id: id, verdict});
    if (msg) msg.textContent = out.ok ? "Saved." : (out.message || "Could not save.");
  } catch (e) { if (msg) msg.textContent = "Could not save."; }
  tick();
}

// Support reports (consolidation): every report the panel
// offers is the one diagnostics bundle, and the only control
// for it is Settings → Help & support → Copy support report
// (buildSupportCard), which runs the checks fresh before it
// copies. The /api/report and /api/learn-report endpoints
// stay server-side for compatibility.
const PAIRING_GROUP_TITLE = "Connect Dragon Learner";
const LEARNER_GROUP_TITLE = "Get the Dragon Learner app";
const SETTINGS_GROUPS = [
  {title: "Your pet", keys: ["pet_name"]},
  {title: "Camera & scanning", keys: ["source_mode", "camera_entity", "secondary_camera_entity", "scan_interval", "snapshot_url", "http_jpeg_scan_interval", "http_jpeg_timeout_seconds", "http_jpeg_frozen_seconds", "analysis_width", "live_stream_url", "use_vaapi", "audio_enabled", "audio_threshold", "show_live_overlays", "show_cage_object_outlines"]},
  {title: "Motion", keys: ["motion_enabled"]},
  {title: "AI model", keys: []},
  {title: "Snapshots & storage", keys: ["snapshot_on_event", "max_snapshots", "retention_days_observations", "retention_days_summaries", "retention_days_snapshots"]},
  {title: "Connection (MQTT)", keys: ["mqtt_host", "mqtt_port", "mqtt_use_tls", "mqtt_username", "mqtt_password", "discovery_prefix"]},
  {title: "Connect Dragon Learner", keys: []},
  {title: "Notifications", keys: ["notify_service", "notify_events", "quiet_hours_start", "quiet_hours_end"]},
  {title: "Get the Dragon Learner app", keys: []},
  {title: "System", keys: ["log_level"]},
];
function fieldHtmlFor(f, st){
  const label = k => k.replace(/_/g, " ");
  const k = f.key, v = st[k];
  if (f.kind === "bool"){
    // v1.12.4: the VA-API toggle's label says what it does in
    // plain words — the option name alone ("use vaapi") would
    // not. The warning next to it is the plain-words version
    // of the rule: only a host whose container can see a GPU
    // may turn this on.
    const displayLabel = k === "use_vaapi"
      ? "Use VA-API hardware decode"
      : k === "motion_enabled" ? "Motion detection"
      : k === "show_live_overlays" ? "Show outlines on Live"
      : k === "show_cage_object_outlines" ? "Show cage-object outlines"
      : k === "use_home_model" ? "Use my photos model"
      : k === "use_internet_model" ? "Use internet photos model"
      : label(k);
    return '<div class="field check"><input type="checkbox" id="f_' + k +
      '" name="' + k + '"' + (v && !(k === "use_internet_model" && !internetModelInstalled) ? " checked" : "") + (k === "use_internet_model" && !internetModelInstalled ? " disabled" : "") + '><label for="f_' + k +
      '">' + esc(displayLabel) + '</label></div>' +
      (k === "motion_enabled"
        ? '<div class="hint">The backup detector that runs when ' +
          'the AI model can\'t load — it reports movement ' +
          'only, never the animal itself. This switch never ' +
          'affects the AI\'s own picture checks. Off: if the ' +
          'model can\'t load, detection shows as unavailable ' +
          'instead of falling back to motion.</div>'
        : k === "audio_enabled"
        ? '<div class="hint">Listen to the camera\'s microphone ' +
          'for handling noises. Off by default — no audio is ' +
          'recorded or stored. In HTTP-JPEG mode the AI hears a separate audio-only RTSP listener while video stays on HTTP-JPEG.</div>'
        : k === "use_vaapi"
        ? '<div class="hint">Only turn this on if your Home Assistant host has a supported GPU (/dev/dri available). On older hardware without one, turning it on will break the camera feed (no picture) until you turn it off again.</div>'
        : k === "show_live_overlays"
        ? '<div class="hint">On: the Live picture draws a box around your pet when a check finds it, and a named outline around each cage object it is watching \u2014 a dashed red outline means that object has moved. Off: the Live picture is plain, with no outlines. Detection itself is the same either way.</div>'
        : k === "use_home_model"
        ? '<div class="hint">The model trained on your own photos and lessons (Teach and Learn). On by default. Off: this model never runs \u2014 the detector behaves exactly as if it were not installed. This switch never deletes your model, your lessons, or any training data.</div>'
        : k === "use_internet_model"
        ? (internetModelInstalled
          ? '<div class="hint">A second model, trained on internet photos of this exact species \u2014 the bearded dragon (Pogona vitticeps). It checks the same picture right after your photos model and only ever adds dragon finds; the cage objects stay with their watched-spot checks. Off by default.</div>'
          : '<div class="hint">Not installed yet \u2014 no internet model file is set for this add-on, so this switch stays off. Once the internet model file is in place (its file path set in the add-on configuration), this switch can be turned on.</div>')
        : "");
  } else if (f.kind === "password"){
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="password" id="f_' + k + '" name="' + k +
      '" autocomplete="new-password" placeholder="' +
      (v === "set" ? "saved" : "not set") + '">' +
      '<div class="hint">' + (v === "set" ? "Saved. " : "") +
      'Leave blank to keep the current value.</div>' +
      (k === "live_stream_url"
        ? '<div class="hint">The ONLY source for the picture and ' +
          'detection — the camera\'s RTSP stream URL, with the ' +
          'camera-account login from the Tapo app. Blank means ' +
          'no picture and no detection. This connection ' +
          'permanently uses one of the camera\'s two stream ' +
          'slots.</div>'
        : "") + '</div>';
  } else if (f.kind === "log_level" || f.kind === "source_mode" || f.kind === "model_version"){
    const opts = (f.choices || []).map(c =>
      '<option value="' + esc(c) + '"' + (c === v ? " selected" : "") +
      '>' + esc(c === "direct_rtsp" ? "Direct RTSP stream"
        : c === "home_assistant_camera" ? "Home Assistant camera"
        : c === "http_jpeg" ? "HTTP-JPEG (go2rtc frame.jpeg)"
        : c === "v1" ? "v1 (the original model)"
        : c === "v3" ? "v3 (newer 640px retrain)"
        : c) + '</option>').join("");
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><select id="f_' + k + '" name="' + k + '">' + opts +
      '</select></div>' +
      (f.kind === "source_mode"
        ? '<div class="hint">Which feed detection reads from — you find the camera yourself, there is no auto-detect. Direct RTSP stream: paste the camera\'s RTSP URL below (the healthy go2rtc feed). Home Assistant camera: one exact camera through Home Assistant (held stream, then snapshots) — type its entity id below. HTTP-JPEG: poll the snapshot URL below every http_jpeg_scan_interval seconds (default 2s) — no RTSP reader, no extra stream slot; the URL is shown exactly, never masked. Auto-detect was removed: if your config still says auto-detect, pick one of these two instead.</div>'
        : f.kind === "model_version"
        ? '<div class="hint">Which AI model detection runs. v1 is the default — and the fallback: if v3 isn\'t downloaded yet, v1 runs instead and the panel says so. v3 is the newer 640px retrain: better on __PET_NAME__\'s photo, lower overall accuracy.</div>'
        : "");
  } else if (f.kind === "int" || f.kind === "float" || f.kind === "port"){
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="number" step="' + (f.kind === "float" ? "any" : "1") +
      '" id="f_' + k + '" name="' + k + '" value="' +
      esc(v === null || v === undefined ? "" : v) + '"></div>' +
      (k === "audio_threshold"
        ? '<div class="hint">How loud (RMS 0.01–0.9) a noise must ' +
          'be to count — lower hears quieter noises.</div>'
        : "");
  } else if (f.kind === "zone"){
    // Not rendered anywhere since v1.6.0 (the owner's
    // draw-only ruling): zone values are drawn in the Zones
    // section, whose form submits only the three zone keys,
    // and the settings menus show no zone numbers at all.
    // This branch stays only so a zone field can never render
    // as a bare text box by accident — it renders disabled.
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="text" id="f_' + k + '" name="' + k + '" value="' +
      esc(Array.isArray(v) ? v.join(",") : "") + '" disabled data-zone-field="1">' +
      '<div class="hint">x1,y1,x2,y2 — fractions of the frame, 0 to 1.</div>' +
      '<div class="hint">Draw these in the Zones section below.</div></div>';
  } else if (f.kind === "zones_json"){
    // Zones v2 storage (v1.7.0): never rendered as a field —
    // the Zones section edits it by drawing, exactly like the
    // classic zone keys. Disabled, like the zone branch, so
    // it can never appear as a bare text box by accident.
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="text" id="f_' + k + '" name="' + k +
      '" value="" disabled data-zones-json-field="1">' +
      '<div class="hint">Draw these in the Zones section below.</div></div>';
  } else if (f.kind === "strlist"){
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="text" id="f_' + k + '" name="' + k + '" value="' +
      esc(Array.isArray(v) ? v.join(", ") : "") + '">' +
      '<div class="hint">Comma-separated list.</div></div>';
  } else {
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="text" id="f_' + k + '" name="' + k + '" value="' +
      esc(v === null || v === undefined ? "" : v) + '"></div>';
  }
}
// "What to look for" chooser (v1.5.3; in the bottom "Teach the
// AI" spot since v1.5.4): model_path as a dropdown of the model
// files actually in the app's folder, or the plain text field as
// fallback when there are none, plus the read-only AI status
// lines. It renders inside the teach spot's own mini-form and
// posts as model_path through the same POST /settings — no new
// endpoint, no new write path.
// AI state in plain words (v1.12.58): three honest states —
// the model is running, motion is the detector, or (motion
// switched off and no model running) detection is unavailable.
// No surface may call the third state "motion only".
function aiStateText(ai){
  if (ai && ai.ai_on) return "ON — model";
  if (ai && ai.mode === "unavailable")
    return "OFF — AI unavailable — motion is off";
  return "OFF — motion only";
}
function modelChooserHtml(s, st, byKey){
  const ai = s.ai_status || {};
  const files = Array.isArray(s.model_files) ? s.model_files : [];
  const current = st["model_path"] || "";
  const statusLines =
    '<div class="hint">AI detection: ' +
    aiStateText(ai) + '</div>' +
    '<div class="hint">Looking for: ' +
    (ai.classes && ai.classes.length
      ? esc(ai.classes.join(", ")) : "class names unavailable") +
    '</div>';
  const pickedVersion = st["model_version"] === "v3" ? "v3" : "v1";
  const pickedName = pickedVersion === "v3"
    ? "bearded_dragon_v3.onnx" : "bearded_dragon.onnx";
  if (!files.length){
    const fmp = byKey["model_path"];
    return (fmp ? fieldHtmlFor(fmp, st) : "") +
      '<div class="hint">No model files in the app folder yet — the AI has nothing to look for.</div>' +
      (s.model_download_available
        ? '<button type="button" class="savebtn" id="modeldownload" data-version="' +
          pickedVersion + '">Download __PET_NAME__\'s ' + pickedVersion +
          ' model</button><div id="dlmsg"></div>'
        : "") +
      statusLines;
  }
  const opts = ['<option value=""' + (current ? "" : " selected") +
    '>' + (ai.mode === "unavailable"
      ? "None — no model (motion is off)"
      : "None — motion only") + '</option>'];
  let matched = false;
  for (const mf of files){
    const sel = mf.path === current;
    if (sel) matched = true;
    opts.push('<option value="' + esc(mf.path) + '"' +
      (sel ? " selected" : "") + '>' + esc(mf.name) + '</option>');
  }
  if (current && !matched){
    // The saved model lives outside the scanned folder: keep it
    // selectable so saving never silently drops it.
    opts.push('<option value="' + esc(current) + '" selected>' +
      esc(String(current).split("/").pop()) + ' (current)</option>');
  }
  const havePicked = files.some(mf => mf.name === pickedName);
  return '<div class="field"><label for="f_model_path">' +
    'What to look for</label>' +
    '<select id="f_model_path" name="model_path">' + opts.join("") +
    '</select>' +
    // Next-step hint (v1.5.5 hotfix): a downloaded model just
    // sits on "None" otherwise and the owner cannot tell it
    // arrived or what to do with it.
    (current ? "" :
      '<div class="hint">Model downloaded — pick it here and ' +
      'tap Save choice.</div>') +
    // v1.12.3: the picked version's file is missing, so v1 is
    // running instead — offer the download for that version.
    ((!havePicked && s.model_download_available)
      ? '<div class="hint">' + pickedVersion +
        ' is picked in Settings (AI model) but isn\'t downloaded ' +
        'yet — v1 is running instead.</div>' +
        '<button type="button" class="savebtn" id="modeldownload" data-version="' +
        pickedVersion + '">Download __PET_NAME__\'s ' + pickedVersion +
        ' model</button><div id="dlmsg"></div>'
      : "") +
    statusLines + '</div>';
}
// Everyday Settings needs to answer one question: which model is actually
// running? The legacy v1/v3 selector and the optional second internet model
// remain in configuration for compatibility, but are not competing choices
// for a normal owner. The active local model is what matters here.
function modelSettingsSummaryHtml(s, st){
  const ai = s.ai_status || {};
  const path = String(ai.model_path || st.model_path || "");
  const name = path ? path.split("/").pop() : "No model selected";
  const classes = Array.isArray(ai.classes) && ai.classes.length
    ? ai.classes.join(", ") : "class names unavailable";
  const state = ai.ai_on ? "Loaded and running" : "Not running";
  return '<div class="field"><label>Active model</label>' +
    '<div class="hint"><strong>' + esc(name) + '</strong> — ' +
      esc(state) + '</div>' +
    '<div class="hint">Looking for: ' + esc(classes) + '</div>' +
    '<div class="hint">This is the single model trained from the photos ' +
      'and boxed lessons you give in Teach. The optional internet-photo ' +
      'model is not installed or active here.</div></div>';
}
// Save-recovery helpers (v1.5.5 hotfix). A settings save
// restarts the app; if the save's own answer is cut off by
// that restart (the browser sees a broken or non-JSON reply),
// the page must NOT print the raw exception. Instead it polls
// status until the app answers again and checks whether the
// submitted values actually landed; only then does it claim
// the save. The restart itself is deferred server-side so
// this stays a rare path, not the normal one.
function sleepMs(ms){ return new Promise(r => setTimeout(r, ms)); }
function zonesJsonEqual(a, b){
  // Compare two zones_json strings by parsed value, with
  // numbers rounded the way the save writes them — the raw
  // strings can differ in spacing or float spelling.
  try {
    const norm = raw => JSON.stringify(JSON.parse(raw || "[]"),
      (key, val) => typeof val === "number"
        ? Math.round(val * 10000) / 10000 : val);
    return norm(a) === norm(b);
  } catch (e) { return false; }
}
function settingsLanded(s, pairs){
  const st = s.settings || {};
  for (const [k, v] of pairs){
    if (k === "token" || k === "_form") continue;
    if (k === "zones_json"){
      if (!zonesJsonEqual(st[k], v)) return false;
      continue;
    }
    // Password-kind values are masked in status ("set"), so
    // they cannot be compared — they are not proof either way.
    if (k === "mqtt_password" || k === "live_stream_url") continue;
    if (!(k in st)) continue;
    const cur = st[k];
    if (Array.isArray(cur)){
      const want = String(v).split(",").map(x => parseFloat(x));
      if (cur.length !== want.length) return false;
      for (let i = 0; i < cur.length; i++)
        if (Math.abs(Number(cur[i]) - want[i]) > 0.001) return false;
    } else if (typeof cur === "boolean"){
      if (cur !== (v === "on" || v === "true")) return false;
    } else if (typeof cur === "number"){
      if (isNaN(Number(v)) || Math.abs(cur - Number(v)) > 1e-9)
        return false;
    } else if (String(cur) !== String(v)) return false;
  }
  return true;
}
async function recoverSave(msg, pairs){
  if (msg){ msg.className = "";
    msg.textContent = "The app is restarting — checking your save…"; }
  for (let i = 0; i < 24; i++){
    await sleepMs(1000);
    try {
      const r = await fetch("api/status", {cache: "no-store"});
      if (!r.ok) continue;
      const s = await r.json();
      if (s.form_token) FORM_TOKEN = s.form_token;
      if (settingsLanded(s, pairs)){
        if (msg){ msg.className = "ok";
          msg.textContent = "Saved — the app restarted to apply it"; }
        return;
      }
    } catch (e) { /* still restarting — keep polling */ }
  }
  if (msg){ msg.className = "err";
    msg.textContent = "Save didn't finish — reload the page and " +
      "check the setting before trying again."; }
}

// AI toggles card (v1.12.28, narrowed scope: switches ONLY).
// The two AI on/off switches that used to live in other tabs —
// Learning (Teach -> Learn) and Activity tracking (Presence ->
// Behaviour history) — now live in one card in Settings, and
// nowhere else. Model choice (v1/v3 + Download), Kaggle sign-in,
// and Prepare/Start/Approve buttons were NOT moved: they stay
// where they were. The switches keep their old ids and their
// old endpoints (/api/learn/toggle, /api/activity/toggle) and
// their old Supervisor-options paths, so there is still one
// source of truth per switch. They have no name attribute, so
// they are never settings-form fields: a Settings save can
// never carry or clear them, exactly as before. The card is
// built once by renderSettings (the Settings pane itself is
// built on demand), so its handlers must be bound here, not
// at script load when the pane does not exist yet.
function bindAiToggles(){
  const card = $("ai-toggles-card");
  if (!card || card.dataset.bound) return;
  card.dataset.bound = "1";
  const lt = $("learn-enabled-toggle");
  if (lt) lt.addEventListener("change", async () => {
    const want = lt.checked;
    const params = new URLSearchParams();
    params.set("learn_enabled", want ? "true" : "false");
    const msgEl = $("ai-learn-msg") || $("learnmsg");
    const out = await learnPost("api/learn/toggle", params, msgEl);
    if (out.ok) setTimeout(loadLearn, 3000); else { lt.checked = !want; loadLearn(); }
  });
  // Auto-promote (v1.12.53): same pattern as the Learning
  // switch — its own toggle endpoint, its own Supervisor
  // options key, no name attribute so a Settings save can
  // never carry or clear it. Turning it on does not start
  // a cycle and installs nothing by itself.
  const ap = $("learn-auto-promote-toggle");
  if (ap) ap.addEventListener("change", async () => {
    const want = ap.checked;
    const params = new URLSearchParams();
    params.set("learn_auto_promote", want ? "true" : "false");
    const msgEl = $("ai-learn-msg") || $("learnmsg");
    const out = await learnPost("api/learn/auto-promote", params, msgEl);
    if (out.ok) setTimeout(loadLearn, 3000); else { ap.checked = !want; loadLearn(); }
  });
  const at = $("activity-enabled-toggle");
  if (at) at.addEventListener("change", async () => {
    const want = at.checked;
    const params = new URLSearchParams();
    params.set("activity_enabled", want ? "true" : "false");
    const out = await learnPost("api/activity/toggle", params, $("activitymsg"));
    if (out.ok){
      const tx = $("activity-status-text");
      if (tx) tx.textContent = want
        ? "Activity tracking is on — behaviour history records as __PET_NAME__ is seen."
        : "Activity tracking is off.";
      setTimeout(tick, 3000);
    } else { at.checked = !want; tick(); }
  });
}
function renderAiToggles(s){
  const st = (s && s.settings) || {};
  const lt = $("learn-enabled-toggle");
  if (lt && document.activeElement !== lt && typeof st.learn_enabled !== "undefined")
    lt.checked = !!st.learn_enabled;
  const ap = $("learn-auto-promote-toggle");
  if (ap && document.activeElement !== ap && typeof st.learn_auto_promote !== "undefined")
    ap.checked = !!st.learn_auto_promote;
  const at = $("activity-enabled-toggle");
  if (at && document.activeElement !== at && typeof st.activity_enabled !== "undefined")
    at.checked = !!st.activity_enabled;
}
function buildAiTogglesCard(){
  const host = $("settings");
  if (!host || $("ai-toggles-card")) return;
  const card = document.createElement("div");
  card.className = "panelbox"; card.id = "ai-toggles-card";
  card.innerHTML =
    '<h2>AI toggles</h2>' +
    '<p class="sub">All AI on/off switches in one place. Model choice, Kaggle sign-in, and retrain buttons stay where they were — only the switches moved here.</p>' +
    '<div class="field check"><input type="checkbox" id="learn-enabled-toggle"><label for="learn-enabled-toggle">Learning on — send learning pictures to Kaggle for retraining</label></div>' +
    '<div class="hint">Turn learning on only after signing in to Kaggle (Teach → Sign in to Kaggle). Turning it on does not start training by itself and does not install any model — it only enables the Learn cycle; a new model still waits for your approval unless Auto-promote below is on. Turning it off stops sending learning pictures.</div>' +
    '<p class="sub" id="ai-learn-msg"></p>' +
    '<div class="field check"><input type="checkbox" id="learn-auto-promote-toggle"><label for="learn-auto-promote-toggle">Auto-promote on — install a new model automatically when it cleanly passes the gate</label></div>' +
    '<div class="hint">Off by default, and only you can turn it on. With it on, the app retrains overnight and a model that cleanly passes the gate installs itself (old model kept, app restarts to apply it). A model that fails the gate or needs a human review never installs — it stays uninstalled and the morning record in Teach → Learn says why. Turning it on starts no training and installs nothing by itself.</div>' +
    '<div class="field check"><input type="checkbox" id="activity-enabled-toggle"><label for="activity-enabled-toggle">Activity tracking on — record behaviour history as __PET_NAME__ is seen</label></div>' +
    '<div class="hint">Turning it on starts recording behaviour history going forward — it does not backfill the past, and it changes nothing about detection, presence, lessons, or Learn. Turning it off stops recording. Like a Settings save, the app restarts to apply it.</div>' +
    '<p class="sub" id="activitymsg"></p>';
  host.appendChild(card);
  bindAiToggles();
}
function buildSupportCard(){
  // Help & support: the panel's one logging/reporting home.
  // Built like the AI-toggles card — a non-form card appended
  // to the settings host, AFTER the settings <form>, so a
  // Settings save can never see or clobber it. Handlers bind
  // here, once, at build time.
  const host = $("settings");
  if (!host || $("support-card")) return;
  const card = document.createElement("div");
  card.className = "panelbox"; card.id = "support-card";
  card.innerHTML =
    '<h2>Help &amp; support</h2>' +
    '<p class="sub">One tap copies a full report of how the app is running — settings, camera, checks and recent problems, with no passwords — ready to paste to your AI or attach to a bug report.</p>' +
    '<div class="reportrow"><button type="button" id="support-copy" class="savebtn">Copy support report</button><span class="sub" id="supportmsg"></span></div>' +
    '<p class="sub"><a id="support-download" href="api/diagnostics-bundle">or download it as a file</a></p>' +
    '<div class="reportrow"><button type="button" id="support-testconn" class="savebtn outline">Test camera connection</button><span class="sub" id="support-connmsg"></span></div>' +
    '<div id="diagnostics"><span class="sub">Not run yet.</span></div>' +
    '<p class="sub" id="support-diag-state">Diagnostics: not run yet.</p>' +
    '<p class="sub"><a id="frame-download" href="frame.jpg" download="bearded-dragon-latest-frame.jpg">Download latest frame</a> — the frame the detector last saw, evidence to send with the report. 404 when no frame yet; never a faked picture.</p>';
  host.appendChild(card);
  const copyBtn = $("support-copy");
  if (copyBtn) copyBtn.addEventListener("click", copySupportReport);
  const connBtn = $("support-testconn");
  if (connBtn) connBtn.addEventListener("click", testConnection);
  const dl = $("support-download");
  if (dl) dl.href = "api/diagnostics-bundle?token=" + encodeURIComponent(FORM_TOKEN);
}
function renderSettings(s){
  // Settings lives behind its tab (v1.12.2): until the owner
  // taps Settings, its pane does not exist — the tick must
  // not build it, and must not throw on the missing host.
  const host = $("settings");
  if (!host) return;
  const st = s.settings || {};
  const form = s.settings_form || {};
  if (!form.enabled || !form.fields || !form.fields.length){
    const stKeys = Object.keys(st).sort();
    const fmtVal = v => Array.isArray(v) ? v.join(", ")
      : (v === null || v === undefined ? "—" : String(v));
    host.innerHTML = stKeys.length ? stKeys.map(k =>
      '<div class="kv"><span class="kk">' + esc(k.replace(/_/g, " ")) + '</span>' +
      '<span class="vv">' + esc(fmtVal(st[k])) + '</span></div>').join("")
      : '<span class="sub">No settings to show.</span>';
    return;
  }
  internetModelInstalled = s.internet_model_installed === true;
  if (formBuilt) return;  // never rebuild under the user's edits
  formBuilt = true;
  const fieldHtml = f => fieldHtmlFor(f, st);
  const byKey = {};
  for (const f of form.fields) byKey[f.key] = f;
  const rendered = new Set();
  // model_path is NOT a settings-menu field: since v1.5.4 it
  // renders once in the "Teach the AI" spot at the bottom of
  // the page (renderTeach) and saves through its own
  // mini-form. Marking it rendered here keeps it out of the
  // leftover "Other" menu, and the save handler skips it when
  // a settings post does not carry it — a settings save can
  // never clear the chooser's value.
  if (byKey["model_path"]) rendered.add("model_path");
  // The three zone keys are NOT settings-menu fields either
  // (v1.6.0, the owner's draw-only ruling): zones are drawn
  // in the Zones section and saved through its own scoped
  // form — no numbers for zones are shown or typed anywhere
  // in the settings menus. Marking them rendered keeps them
  // out of the leftover "Other" menu; the save handler skips
  // them when absent, so a settings save can never clear a
  // drawn zone. Their stored values are unchanged — the
  // drawer reads and produces them.
  for (const zk of ["basking_zone", "hide_zone", "feed_zone"])
    if (byKey[zk]) rendered.add(zk);
  // zones_json (v1.7.0) is the Zones drawer's storage, not a
  // settings-menu field either — same fence as the zone keys.
  if (byKey["zones_json"]) rendered.add("zones_json");
  // panel_enabled is NOT a settings-menu field (v1.9.4, the
  // owner's "don't need live view and panel"): the panel is
  // the app itself, so it is not a setting to change from
  // inside the panel. Marking it rendered keeps it out of
  // the leftover "Other" menu; the save handler skips it
  // when absent, so a settings save can never clear it (an
  // absent bool would parse as False and switch the panel
  // off — see _save_settings). live_stream_url IS a field
  // again (v1.11.0, RTSP mode in v1.12.0): in RTSP mode it
  // is the source for picture and detection, so it sits in
  // Camera & scanning.
  for (const lk of ["panel_enabled"])
    if (byKey[lk]) rendered.add(lk);
  // Keep these settings compatible for existing installs, but do not expose
  // them as competing everyday model choices.
  for (const mk of ["model_version", "use_home_model", "use_internet_model",
    "internet_model_path", "internet_labelmap_path", "internet_model_sha256",
    "learn_backend"])
    if (byKey[mk]) rendered.add(mk);
  // The Detection / Zones & behaviour / AI model menus are
  // gone (v1.10.4, the owner's call) — their 12 options are
  // NOT settings-menu fields any more, but they stay in the
  // add-on's options and the detector keeps using them.
  // Marking them rendered keeps them out of the leftover
  // "Other" menu; the save handler skips them when absent,
  // so a settings save can never clear them (an absent bool
  // would parse as False, an absent number would fail the
  // save — see _save_settings).
  for (const fk of ["motion_threshold", "min_blob_area",
    "confidence_threshold", "moving_motion_threshold",
    "basking_settle_seconds", "hide_timeout_minutes",
    "activity_enabled", "activity_gap_seconds",
    "track_grace_seconds", "feeding_settle_seconds",
    "model_sha256", "labelmap_path"])
    if (byKey[fk]) rendered.add(fk);
  // Learn on its own keys are NOT settings-menu fields either
  // (in-app Kaggle auto-retrain): they live in the Learn
  // section's own form (see learn_panel_fragment.html) and
  // are saved through that form only. Marking them rendered
  // keeps them out of the leftover "Other" menu; the save
  // handler skips them when absent, so a settings save can
  // never clear a sign-in or switch learning off by accident
  // (an absent bool would parse as False, an absent number
  // would fail the save — see _save_settings).
  for (const lk of ["learn_enabled", "learn_kaggle_username",
    "learn_kaggle_api_key", "learn_trigger_min_new",
    "learn_trigger_min_boxed", "learn_trigger_min_days",
    "learn_time_cap_days", "learn_auto_promote"])
    if (byKey[lk]) rendered.add(lk);
  const parts = ['<form id="settingsform">',
    '<input type="hidden" name="_form" value="settings">'];
  SETTINGS_GROUPS.forEach((group, gi) => {
    if (group.title === PAIRING_GROUP_TITLE){
      // v1.12.59: the phone-pairing group has no settings
      // fields at all — its content is rendered server-side
      // (the pairing payload must never ride in /api/status)
      // and moved into this slot by the pairing script. It
      // carries no form controls, so a settings save can
      // never see or clobber pairing state.
      parts.push('<div class="menu" data-group="' + esc(group.title) + '">');
      parts.push('<button type="button" class="menu-head" data-menu-toggle="' +
        esc(group.title) + '" aria-expanded="false"><span>' +
        esc(group.title) + '</span>' +
        '<span class="chev" aria-hidden="true">\u25b8</span></button>');
      parts.push('<div class="menu-body" data-menu-body="' +
        esc(group.title) + '" hidden><div id="dl-pairing-slot"></div></div>');
      parts.push('</div>');
      return;
    }
    if (group.title === LEARNER_GROUP_TITLE){
      // The download group has no settings fields either —
      // its content (a download button resolved server-side
      // from the phone app's update feed) is moved into this
      // slot by the section's own script. It carries no form
      // controls, so a settings save can never see or touch
      // it.
      parts.push('<div class="menu" data-group="' + esc(group.title) + '">');
      parts.push('<button type="button" class="menu-head" data-menu-toggle="' +
        esc(group.title) + '" aria-expanded="false"><span>' +
        esc(group.title) + '</span>' +
        '<span class="chev" aria-hidden="true">\u25b8</span></button>');
      parts.push('<div class="menu-body" data-menu-body="' +
        esc(group.title) + '" hidden><div id="dl-learner-slot"></div></div>');
      parts.push('</div>');
      return;
    }
    if (group.title === "AI model"){
      parts.push('<div class="menu" data-group="AI model">');
      parts.push('<button type="button" class="menu-head" data-menu-toggle="AI model" ' +
        'aria-expanded="false"><span>AI model</span>' +
        '<span class="chev" aria-hidden="true">▸</span></button>');
      parts.push('<div class="menu-body" data-menu-body="AI model" hidden>');
      parts.push(modelSettingsSummaryHtml(s, st));
      parts.push('</div></div>');
      return;
    }
    const groupFields = group.keys.map(k => byKey[k]).filter(Boolean);
    if (!groupFields.length) return;
    const open = gi === 0;
    parts.push('<div class="menu' + (open ? " open" : "") +
      '" data-group="' + esc(group.title) + '">');
    parts.push('<button type="button" class="menu-head" data-menu-toggle="' +
      esc(group.title) + '" aria-expanded="' + (open ? "true" : "false") +
      '"><span>' + esc(group.title) + '</span>' +
      '<span class="chev" aria-hidden="true">' + (open ? "▾" : "▸") + '</span></button>');
    parts.push('<div class="menu-body" data-menu-body="' + esc(group.title) + '"' +
      (open ? "" : " hidden") + '>');
    for (const f of groupFields){ rendered.add(f.key); parts.push(fieldHtml(f)); }
    parts.push('</div></div>');
  });
  const leftover = form.fields.filter(f => !rendered.has(f.key));
  if (leftover.length){
    parts.push('<div class="menu" data-group="Other">');
    parts.push('<button type="button" class="menu-head" data-menu-toggle="Other" ' +
      'aria-expanded="false"><span>Other</span>' +
      '<span class="chev" aria-hidden="true">▸</span></button>');
    parts.push('<div class="menu-body" data-menu-body="Other" hidden>');
    for (const f of leftover) parts.push(fieldHtml(f));
    parts.push('</div></div>');
  }
  parts.push('<input type="hidden" name="token" value="' + esc(FORM_TOKEN) + '">');
  parts.push('<button type="submit" class="savebtn">Save settings</button></form>');
  host.innerHTML = parts.join("");
  buildAiTogglesCard();
  buildSupportCard();
  document.querySelectorAll("[data-menu-toggle]").forEach(btn => {
    btn.addEventListener("click", () => {
      const body = btn.parentElement
        ? btn.parentElement.querySelector(".menu-body") : null;
      if (!body) return;
      const open = body.hidden;
      body.hidden = !open;
      if (btn.parentElement)
        btn.parentElement.classList.toggle("open", open);
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      const chev = btn.querySelector(".chev");
      if (chev) chev.textContent = open ? "▾" : "▸";
    });
  });
  $("settingsform").addEventListener("submit", async ev => {
    ev.preventDefault();
    const msg = $("savemsg");
    msg.className = ""; msg.textContent = "Saving…";
    const fd = new FormData(ev.target);
    const params = new URLSearchParams(fd);
    // The CURRENT token (v1.5.5): the hidden field in this
    // build-once form holds the token from when the page was
    // served, which dies at the first restart.
    params.set("token", FORM_TOKEN);
    try {
      const r = await fetch("settings", {method: "POST", body: params});
      const out = await r.json();
      msg.className = out.ok ? "ok" : "err";
      msg.textContent = out.message || (out.ok ? "Saved." : "Save failed.");
    } catch (e) {
      // Never print the raw exception (v1.5.5): a cut-off
      // answer usually means the restart — poll and verify.
      await recoverSave(msg, [...fd.entries()]);
    }
  });
}
// "Teach the AI" spot (v1.5.4): its own section on the page
// (before Zones; Settings sits at the bottom since v1.10.1) —
// the owner's placement ruling — NOT a settings
// menu and NOT inside the settings form. It holds the "What to
// look for" chooser as its own mini-form (marked _form=teach so
// the server parses ONLY model_path out of its post; a chooser
// save can never touch another setting) plus the ask spot
// (renderAsk, a sibling div). Built once, like the settings
// form, so the 3-second refresh never rebuilds it under the
// user; the ask card below it manages its own rebuild rule.
function renderTeach(s){
  if (teachBuilt) return;
  const st = s.settings || {};
  const form = s.settings_form || {};
  teachBuilt = true;
  if (form.enabled && form.fields && form.fields.length){
    const byKey = {};
    for (const f of form.fields) byKey[f.key] = f;
    $("teach").innerHTML =
      '<form id="teachform">' + modelChooserHtml(s, st, byKey) +
      '<input type="hidden" name="token" value="' + esc(FORM_TOKEN) + '">' +
      '<input type="hidden" name="_form" value="teach">' +
      '<button type="submit" class="savebtn">Save choice</button></form>' +
      '<div id="teachmsg"></div>';
    $("teachform").addEventListener("submit", async ev => {
      ev.preventDefault();
      const msg = $("teachmsg");
      msg.className = ""; msg.textContent = "Saving…";
      const fd = new FormData(ev.target);
      const params = new URLSearchParams(fd);
      params.set("token", FORM_TOKEN);  // current token (v1.5.5)
      try {
        const r = await fetch("settings", {method: "POST", body: params});
        const out = await r.json();
        msg.className = out.ok ? "ok" : "err";
        msg.textContent = out.message || (out.ok ? "Saved." : "Save failed.");
      } catch (e) {
        await recoverSave(msg, [...fd.entries()]);  // v1.5.5
      }
    });
    // One-tap model download (v1.5.4; versioned v1.12.3):
    // present when the chooser found no model files, or when
    // the picked version's file is missing and a downloader
    // is wired. On success the spot is rebuilt so the
    // chooser appears with the downloaded model in it — no
    // manual reload.
    const dl = $("modeldownload");
    if (dl) dl.addEventListener("click", async () => {
      const msg = $("dlmsg");
      dl.disabled = true;
      if (msg){ msg.className = ""; msg.textContent = "Downloading __PET_NAME__'s model…"; }
      try {
        const r = await fetch("model/download", {method: "POST",
          body: new URLSearchParams({token: FORM_TOKEN,
            version: dl.dataset.version || "v1"})});
        const out = await r.json();
        if (out.ok){
          teachBuilt = false;  // rebuild: the chooser takes over
          tick();
        } else {
          if (msg){
            msg.className = "err";
            msg.textContent = out.message ||
              "Download didn't finish — check the box's internet and try again.";
          }
          dl.disabled = false;
        }
      } catch (e) {
        if (msg){
          msg.className = "err";
          msg.textContent = "Download didn't finish — check the box's internet and try again.";
        }
        dl.disabled = false;
      }
    });
  } else {
    // No save callback (read-only deployments): the spot still
    // says, in plain words, what the AI is set to look for.
    const ai = s.ai_status || {};
    const current = st.model_path || "";
    $("teach").innerHTML =
      '<div class="field"><label>What to look for</label><div>' +
      (current ? esc(String(current).split("/").pop())
               : ai.mode === "unavailable"
                 ? "None — no model (motion is off)"
                 : "None — motion only")
      + '</div></div>' +
      '<div class="hint">AI detection: ' +
      aiStateText(ai) + '</div>' +
      '<div class="hint">Looking for: ' +
      (ai.classes && ai.classes.length
        ? esc(ai.classes.join(", ")) : "class names unavailable") +
      '</div>';
  }
}
// Teach live card (v1.6.0; detection overlay v1.7.1): the
// Teach the AI section OPENS with the live view — the same
// live.mjpg stream the hero uses (the panel's one live
// plumbing; no second stream path). The worker's detections
// are drawn over it with the shared painter (paintDetections,
// the same three states as the hero: solid boxes for
// threshold detections, a dashed amber "maybe" box for the
// unsure candidate, nothing when nothing was seen), plus
// the "from the <time> check" caption — the moving picture
// is newer than the scan the boxes came from. No live
// stream configured means a plain, honest state — never a
// faked feed. The skeleton is built once per live-mode
// change; the overlay is updated in place each refresh.
let teachLiveMode = "";
let teachSnapFrameAt = "";
// Teach live retry (v1.12.2): the live card's <img> is built
// once per live-mode change, so — like the hero — one failed
// live.mjpg load left a broken image until the mode changed.
// The error handler records the failure; while it stands the
// card falls back to its snapshots picture (a real frame,
// labelled as snapshots), and after LIVE_RETRY_MS the live
// mode is tried again (the flag clears, the skeleton is
// rebuilt with a fresh live.mjpg img).
let teachLiveFailed = false;
let teachLiveFailedAt = 0;
let teachLiveCreatedAt = 0;
let teachParserAbort = null;
let teachParserRunning = false;
let teachParserFrameAt = 0;
let teachParserBackoffUntil = 0;
let teachSnapWarming = false;
let teachSnapWarmSrc = "";
let lastTeachStatus = null;
function pinTeachHeight(){
  try {
    const t = $("teachlive");
    if (t && t.offsetHeight > 0) t.style.minHeight = t.offsetHeight + "px";
  } catch (e) { /* a stub DOM without layout must not break the page */ }
}
function abortTeachParser(){
  if (teachParserAbort){ try { teachParserAbort.abort(); } catch (e) {} }
}
// Teach MJPEG rescue (same logic as the v1.12.16 hero rescue,
// scoped to the Teach card): when the plain <img> MJPEG cannot
// decode through Ingress, fetch the same live.mjpg body and
// parse JPEG frames with mjpegExtractFrames, feeding them to
// the Teach card's own img as blob URLs -- live-rate video,
// hint still "Live through RTSP stream", never scan-rate
// frame.jpg and never the snaps gallery. Only the newest
// frame of a buffered chunk is blobbed (burst slowness fix).
// The parser runs ONLY while the Teach tab is active: the
// page renders every tab on every 3s tick, so an ungated
// Teach parser would double the hero parser on the Live tab.
// An abort (tab switch) is not a failure: no backoff.
async function runTeachParser(){
  if (teachParserRunning) return;
  teachParserRunning = true;
  const ctrl = (typeof AbortController !== "undefined") ? new AbortController() : null;
  teachParserAbort = ctrl;
  try {
    if (typeof liveParserAbort !== "undefined" && liveParserAbort){ try { liveParserAbort.abort(); } catch (e) {} }
  } catch (e) {}
  try {
    const r = await fetch("live.mjpg", {cache: "no-store", signal: ctrl ? ctrl.signal : undefined});
    if (!r.ok || !r.body) throw new Error("teach parser fetch failed");
    const reader = r.body.getReader();
    const state = {buf: []};
    let prevBlob = null;
    while (true){
      if (typeof activeTab !== "undefined" && activeTab !== "teach") break;
      const step = await reader.read();
      if (step.done) break;
      if (!step.value) continue;
      const frames = mjpegExtractFrames(step.value, state);
      if (!frames.length) continue;
      const f = frames[frames.length - 1];
      let url;
      try {
        const blob = new Blob([f], {type: "image/jpeg"});
        url = URL.createObjectURL(blob);
      } catch (e) {
        let bin = "";
        for (let i = 0; i < f.length; i++) bin += String.fromCharCode(f[i]);
        url = "data:image/jpeg;base64," + btoa(bin);
      }
      const img = $("teachliveimg");
      if (!img) break;
      img.src = url;
      teachParserFrameAt = Date.now();
      pinTeachHeight();
      if (prevBlob && typeof URL !== "undefined" && URL.revokeObjectURL){
        try { URL.revokeObjectURL(prevBlob); } catch (e) {}
      }
      prevBlob = (url.indexOf("blob:") === 0) ? url : null;
    }
  } catch (e) {
    if (!(e && e.name === "AbortError")){
      teachParserBackoffUntil = Date.now() + 30000;
      teachLiveFailed = true; teachLiveFailedAt = Date.now();
    }
  } finally {
    teachParserRunning = false; teachParserAbort = null;
  }
}
function maybeStartTeachParser(s){
  if (teachParserRunning) return;
  if (Date.now() < teachParserBackoffUntil) return;
  if (typeof activeTab !== "undefined" && activeTab !== "teach") return;
  if (!s || (!s.live && s.live_mode === "none")) return;
  runTeachParser();
}
function renderTeachLive(s){
  lastTeachStatus = s;
  // Tab gate (slowness): the page renders every tab on every
  // tick, so a Teach parser left running on the Live tab
  // would double the hero parser. Pause it off-tab.
  if (typeof activeTab !== "undefined" && activeTab !== "teach" && teachParserRunning)
    abortTeachParser();
  // Live-source modes (v1.12.0): "live" is the chosen
  // source (RTSP stream or Home Assistant camera);
  // "snapshots" is the honest fallback when that source
  // didn't answer — the newest scan pictures,
  // auto-refreshed and labelled as snapshots, never dressed
  // up as a feed; "nolive" is no source at all (no URL set
  // in RTSP mode, no camera chosen in HA mode).
  // The v1.7.1 overlay paints on both picture modes:
  // stream=true on the stream, stream=false (frame-paired
  // boxes only) on snapshots.
  if (teachLiveFailed &&
      Date.now() - teachLiveFailedAt > LIVE_RETRY_MS)
    teachLiveFailed = false;
  // v1.12.5: like the hero, the Teach live card must not
  // tear its stream down on a transient gap — once it is
  // showing the live stream it stays live until the img
  // itself fails (or there is no source at all). The server
  // keeps the stream fed through gaps; only a truly dead
  // source ends it, which fires onerror and flips the card
  // to its snapshots picture.
  const stayingLive = teachLiveMode.indexOf("live:") === 0 &&
    !teachLiveFailed && s.live_mode !== "none";
  // v1.12.24 HTTP-JPEG: there is no live source object, so
  // live_mode is "none" and the old code fell to "nolive"
  // even with fresh polled frames — the exact "Live view
  // isn't available right now" the owner saw. HTTP-JPEG
  // gets its own stills mode: the latest polled frame.jpg,
  // refreshed on the tick and labelled by frame time, never
  // "LIVE" and never live.mjpg. No frame yet gets an honest
  // polling state, not a broken image.
  const isHttpJpeg = s.source_mode === "http_jpeg";
  const mode = ((s.live && !teachLiveFailed) || stayingLive) ? "live"
    : (isHttpJpeg && s.has_frame) ? "httpjpeg"
    : isHttpJpeg ? "httpjpeg-noframe"
    : (s.live_mode === "snapshots" || teachLiveFailed
      ? "snapshots" : "nolive");
  const key = mode + ":" + (s.live_source || "");
  if (key !== teachLiveMode){
    // Snapshots warm-up: if a live picture is showing, do
    // NOT rebuild it away for a still that has not decoded
    // yet -- warm the still hidden first, keep the live
    // picture this tick, and rebuild only once it loads.
    // A failed warm still keeps the live picture and retries
    // next tick; a broken icon is never promoted. No live
    // picture to keep (first build) rebuilds at once.
    if (mode === "snapshots" && teachLiveMode.indexOf("live:") === 0 && !teachSnapWarming && !teachSnapWarmSrc){
      teachSnapWarming = true;
      const warm = document.createElement("img");
      warm.style.visibility = "hidden"; warm.style.position = "absolute";
      warm.onerror = function(){
        teachSnapWarming = false;
        if (warm) warm.remove();
      };
      warm.onload = function(){
        teachSnapWarming = false;
        teachSnapWarmSrc = warm.src;
        if (warm) warm.remove();
      };
      $("teachlive").appendChild(warm);
      warm.src = "frame.jpg";
      return;
    }
    teachLiveMode = key;
    teachSnapFrameAt = "";
    if (mode === "live"){
      $("teachlive").innerHTML =
        '<div class="livewrap"><img id="teachliveimg" src="live.mjpg" ' +
        'alt="Live camera view">' +
        '<div class="detoverlay" id="teachoverlay"></div>' +
        '<div class="detcaption" id="teachdetcaption" hidden></div></div>' +
        '<div class="hint">' +
        (s.live_source === "rtsp"
          ? 'Live through RTSP stream'
          : s.live_source === "ha"
          ? 'Live through Home Assistant camera'
          : 'Live view') +
        ' — when the AI spots your ' +
        'animal, the box is drawn on the picture: solid when ' +
        'it\'s sure, dashed amber when it\'s only maybe.</div>';
      teachLiveCreatedAt = Date.now();
      teachParserBackoffUntil = 0;
      teachParserFrameAt = 0;
      const _tl = $("teachliveimg");
      if (_tl){
        // An <img> error no longer flips straight to
        // snapshots: through Ingress a plain MJPEG img can
        // fail while the stream itself is fine, so try the
        // parser first. Only a parser failure sets
        // teachLiveFailed, and only then does the card fall
        // back to snapshots on the next tick.
        _tl.onerror = function(){ maybeStartTeachParser(lastTeachStatus); };
        _tl.onload = function(){ pinTeachHeight(); };
      };
    } else if (mode === "snapshots"){
      abortTeachParser();
      $("teachlive").innerHTML =
        '<div class="livewrap"><img id="teachliveimg" ' +
        'alt="Latest picture the detector saw">' +
        '<div class="detoverlay" id="teachoverlay"></div>' +
        '<div class="detcaption" id="teachdetcaption" hidden></div></div>' +
        '<div class="hint">Snapshots — the camera\'s stream ' +
        'didn\'t answer, showing the newest pictures instead. ' +
        'When the AI spots your animal, the box is drawn on ' +
        'the picture it was worked out from.</div>';
    } else if (mode === "httpjpeg"){
      abortTeachParser();
      $("teachlive").innerHTML =
        '<div class="livewrap"><img id="teachliveimg" ' +
        'alt="Latest HTTP-JPEG frame the detector saw">' +
        '<div class="detoverlay" id="teachoverlay"></div>' +
        '<div class="detcaption" id="teachdetcaption" hidden></div></div>' +
        '<div class="hint" id="teachlivehint">Latest frame — HTTP-JPEG</div>';
    } else if (mode === "httpjpeg-noframe"){
      abortTeachParser();
      $("teachlive").innerHTML =
        '<div class="livewrap"><div class="noframe">' +
        'No frame yet — HTTP-JPEG polling</div></div>' +
        '<div class="hint">Polling the HTTP-JPEG snapshot URL — the latest frame will appear here as soon as one arrives. You can still teach from the photos below.</div>';
    } else {
      abortTeachParser();
      $("teachlive").innerHTML =
        '<div class="livewrap"><div class="noframe">' +
        'Live view isn\'t available right now</div></div>' +
        '<div class="hint">You can still teach from the photos below.</div>';
    }
  }
  if (drawState) return;
  if (mode === "live"){
    paintDetections($("teachoverlay"), $("teachdetcaption"), s, true);
    const timg = $("teachliveimg");
    if (timg){
      if (timg.naturalWidth > 0){
        pinTeachHeight();
        if (teachLiveCreatedAt > 0 &&
            Date.now() - teachLiveCreatedAt > 60000 &&
            teachParserFrameAt === 0 && !teachParserRunning)
          maybeStartTeachParser(s);
      } else if (teachLiveCreatedAt > 0 &&
                 Date.now() - teachLiveCreatedAt > LIVE_MJPEG_PROOF_MS){
        maybeStartTeachParser(s);
      }
      if (teachParserFrameAt > 0){
        if (Date.now() - teachParserFrameAt > 10000){
          if (teachParserRunning && Date.now() - teachParserFrameAt > 30000)
            abortTeachParser();
          else if (!teachParserRunning)
            maybeStartTeachParser(s);
        }
      }
    }
  } else if (mode === "snapshots" || mode === "httpjpeg"){
    const img = $("teachliveimg");
    if (img && s.has_frame && (s.frame_at !== teachSnapFrameAt || teachSnapWarmSrc)){
      teachSnapFrameAt = s.frame_at;
      img.src = teachSnapWarmSrc || ("frame.jpg?t=" + Date.now());
      teachSnapWarmSrc = "";
      img.onerror = function(){ teachSnapFrameAt = ""; };
    }
    if (img && img.naturalWidth > 0) pinTeachHeight();
    paintDetections($("teachoverlay"), $("teachdetcaption"), s, false);
    if (mode === "httpjpeg"){
      const hint = $("teachlivehint");
      if (hint) hint.textContent = "Latest frame — HTTP-JPEG" +
        (s.frame_at ? " — " + new Date(s.frame_at).toLocaleTimeString() : "");
    }
  }
}
// The ask's focused picture (v1.6.0; teach list + any
// snapshot in v1.9.0). One ask, three kinds of
// picture: the live moment, an uncertain still from the teach
// list, or ANY snapshot from the gallery. focusedAsk is what the owner
// tapped; when it is null (or its picture has gone away) the
// ask defaults to the live moment when the detector is unsure
// about it, else the newest uncertain still — the v1.5.4
// behaviour. drawState is set while the owner is drawing a
// box: renders must not rebuild under the drawing.
let focusedAsk = null;  // {kind, filename} | null
let drawState = null;   // {target, box, freezeId} while drawing
// A completed live review suppresses only its exact detector frame.  The
// next camera frame is a new review and may show its automatic box straight
// away; suppressing until the animal vanished hid useful follow-up pictures.
let liveAskSuppressedFrame = "";
let pendingLiveAdvance = false;
function liveTarget(s){
  const cand = s.live_candidate;
  const dets = Array.isArray(s.detections) ? s.detections : [];
  const sure = dets.find(d => d.label === "bearded_dragon");
  const hasLive = !!(sure || (cand && cand.uncertain));
  // v1.12.24 HTTP-JPEG: no live source, so s.live is false
  // even with fresh polled frames — but a frame-paired
  // detection on the latest polled frame is the same live
  // moment as RTSP. PanelState clears detections when a
  // newer frame arrives without them, so require the
  // frame-pair match when both times are known: the ask
  // is then about exactly the frame the draw would freeze.
  const isHttpJpeg = s.source_mode === "http_jpeg";
  const framePaired = !(s.detection_frame_at && s.frame_at &&
    s.detection_frame_at !== s.frame_at);
  const hasLiveMoment = !!(s.live ||
    (isHttpJpeg && s.has_frame && framePaired));
  const frameKey = s.detection_frame_at || s.frame_at || "";
  if (!hasLiveMoment || !hasLive){
    liveAskSuppressedFrame = "";
    return null;
  }
  if (liveAskSuppressedFrame && liveAskSuppressedFrame === frameKey) return null;
  if (cand && cand.uncertain){
    return {kind: "live", filename: "live", timestamp: null,
            confidence: cand.confidence, label: cand.label, box: cand.box,
            sure: false};
  }
  if (sure){
    return {kind: "live", filename: "live", timestamp: null,
            confidence: sure.confidence, label: sure.label, box: sure.box,
            sure: true};
  }
  return null;
}
function askTarget(s){
  const ask = s.ask || {frames: [], next: null};
  const frames = ask.frames || [];
  if (focusedAsk){
    if (focusedAsk.kind === "uncertain"){
      const f = frames.find(fr => fr.filename === focusedAsk.filename);
      if (f) return {kind: "uncertain", filename: f.filename,
                     timestamp: f.timestamp, confidence: f.confidence};
    }
    if (focusedAsk.kind === "snapshot" &&
        s.snapshots && s.snapshots.includes(focusedAsk.filename)){
      return {kind: "snapshot", filename: focusedAsk.filename,
              timestamp: null, confidence: null};
    }
    focusedAsk = null;  // the tapped picture is gone; fall back
  }
  const live = liveTarget(s);
  if (live) return live;
  if (ask.next){
    return {kind: "uncertain", filename: ask.next.filename,
            timestamp: ask.next.timestamp,
            confidence: ask.next.confidence};
  }
  return null;
}
function normRect(r){
  const cx = v => Math.min(1, Math.max(0, v));
  const x1 = cx(Math.min(r[0], r[2])), x2 = cx(Math.max(r[0], r[2]));
  const y1 = cx(Math.min(r[1], r[3])), y2 = cx(Math.max(r[1], r[3]));
  return [x1, y1, x2, y2];
}
// The picture's real rectangle inside a drawing wrap, in
// the wrap's own CSS pixels (enlarged-view fix,
// v1.12.64): a drawing <img> normally fills its wrap
// exactly, but the enlarged drawing views make the wrap a
// fixed full-screen box and letterbox the picture inside
// it (object-fit: contain) — the visible picture is then
// a centred band of the wrap, and fractions mapped
// against the whole wrap put outlines up in the black
// bars at the wrong scale (owner screenshot 2026-10-27:
// the Basking outline sat in the letterbox, ~3x too
// tall). Returns null when the picture fills the wrap
// (every non-enlarged surface) or has not loaded yet, so
// callers fall back to the wrap box — the exact
// behaviour every surface had before this fix.
function imgContentBox(wrap){
  if (!wrap || typeof wrap.querySelector !== "function") return null;
  const img = wrap.querySelector("img");
  if (!img || !img.naturalWidth || !img.naturalHeight) return null;
  const ww = wrap.clientWidth, wh = wrap.clientHeight;
  const iw = img.clientWidth, ih = img.clientHeight;
  if (!ww || !wh || !iw || !ih) return null;
  const scale = Math.min(iw / img.naturalWidth, ih / img.naturalHeight);
  const cw = img.naturalWidth * scale, ch = img.naturalHeight * scale;
  if (Math.abs(cw - ww) < 1.5 && Math.abs(ch - wh) < 1.5) return null;
  return {left: (img.offsetLeft || 0) + (iw - cw) / 2,
    top: (img.offsetTop || 0) + (ih - ch) / 2,
    width: cw, height: ch};
}
// Pin an absolutely-positioned overlay layer onto the
// picture's content box (see imgContentBox): inline px
// geometry while the picture is letterboxed, cleared
// back to the stylesheet's inset: 0 when it fills the
// wrap, so surfaces that were right stay exactly as
// they were.
function fitOverlayToPicture(wrap, el){
  if (!wrap || !el) return;
  const cb = imgContentBox(wrap);
  if (cb){
    el.style.left = cb.left + "px"; el.style.top = cb.top + "px";
    el.style.width = cb.width + "px"; el.style.height = cb.height + "px";
  } else {
    el.style.left = ""; el.style.top = "";
    el.style.width = ""; el.style.height = "";
  }
}
// One resize hook for the drawing views (v1.12.64): a
// rotation or resize while a drawing view is enlarged
// changes the letterbox, so repaint that view's overlays
// against the new picture rectangle. Registered once,
// the first time a drawing section builds.
let drawResizeHooked = false;
function noteDrawResizeHook(){
  if (drawResizeHooked) return;
  drawResizeHooked = true;
  if (typeof window === "undefined" ||
      typeof window.addEventListener !== "function") return;
  window.addEventListener("resize", () => {
    if (typeof zonesDrawingEnlarged !== "undefined" &&
        zonesDrawingEnlarged) paintZones();
    if (typeof cageDrawingEnlarged !== "undefined" &&
        cageDrawingEnlarged){
      paintCageProposal();
      if (typeof paintCageBox === "function")
        paintCageBox($("cagewrap"));
    }
  });
}
function wrapFrac(wrap, ev){
  const r = wrap.getBoundingClientRect();
  const cb = (typeof imgContentBox === "function")
    ? imgContentBox(wrap) : null;
  if (cb){
    // Map through the picture's content box, not the
    // whole wrap: in the enlarged views a tap in the
    // black band clamps to the picture's edge instead
    // of landing inside the frame (v1.12.64).
    const cx = Math.min(1, Math.max(0,
      (ev.clientX - r.left - cb.left) / cb.width));
    const cy = Math.min(1, Math.max(0,
      (ev.clientY - r.top - cb.top) / cb.height));
    return [cx, cy];
  }
  const cx = Math.min(1, Math.max(0, (ev.clientX - r.left) / r.width));
  const cy = Math.min(1, Math.max(0, (ev.clientY - r.top) / r.height));
  return [cx, cy];
}
// Ask spot: "Is this __PET_NAME__?" — since v1.6.0 the question sits
// directly under the live picture and is about the live view
// when the detector is unsure about it right now; the teach
// list's stills and any snapshot open the same ask on
// that photo. Three answers: Yes / No / draw the box. Rebuilt
// ONLY when what it shows changes (askKey): the 3-second
// refresh must not yank a picture mid-answer, so while the
// same question is up only the counts line is refreshed.
function renderAsk(s){
  if (drawState || (typeof objectDrawState !== "undefined" && objectDrawState)) return;  // never rebuild under a drawing owner
  const ask = s.ask || {awaiting: 0, yes: 0, no: 0, boxed: 0, next: null};
  const ai = s.ai_status || {};
  const countsText = "Waiting to ask: " + ask.awaiting +
    " · Lessons saved: " + ask.yes + " yes, " + ask.no + " no, " +
    (ask.boxed || 0) + " boxed";
  let key, html;
  const currentTarget = askTarget(s);
  if (currentTarget && currentTarget.kind === "live") pendingLiveAdvance = false;
  // Keep the saved box visible while the detector produces a genuinely new
  // frame.  This prevents the ugly saved -> empty -> next-picture double hop.
  if (pendingLiveAdvance && !currentTarget && !pinnedLiveReview) return;
  let target = currentTarget;
  let reviewStatus = s;
  if (typeof pinnedLiveReview !== "undefined" && pinnedLiveReview){
    target = pinnedLiveReview.target;
    reviewStatus = pinnedLiveReview.status;
  } else if (currentTarget && currentTarget.kind === "live") {
    pinnedLiveReview = {target: currentTarget, status: s};
    reviewStatus = s;
  }
  if (target){
    // One card, two honest captions (v1.5.5 hotfix): with the
    // AI on, the frame's score is the AI's and the caption says
    // so. With the AI OFF the frame was set aside by MOVEMENT
    // (the queue files motion-scored frames too) — the card
    // must never claim an AI verdict that does not exist. The
    // question and answers work the same either way: answers
    // save as lessons for the next training.
    // Teach is deliberately a still-picture workflow.  The moving camera
    // belongs on Live; this key pins one review frame until the owner has
    // answered it, rather than replacing the picture under their controls.
    key = (ai.ai_on ? "ask:" : "ask-motion:") + target.kind +
      ":" + target.filename + ":" +
      (target.kind === "live" ? (target.sure ? "sure" : "unsure") : "");
    const meta = [];
    let imgHtml = "";
    if (target.kind === "uncertain"){
      imgHtml = '<img class="askimg" src="uncertain/' +
        encodeURIComponent(target.filename) +
        '" alt="A picture waiting for an answer">';
      if (target.timestamp) meta.push(fmtTime(target.timestamp));
    } else if (target.kind === "snapshot"){
      imgHtml = '<img class="askimg" src="snapshots/' +
        encodeURIComponent(target.filename) +
        '" alt="A snapshot">';
      meta.push(!target.filename.includes("_secondary_") && s.snapshots && s.snapshots[0] === target.filename
        ? "The latest snapshot"
        : "A snapshot — " + snapCaption(target.filename));
    } else {
      imgHtml = '<div class="askreview"><img class="askimg" id="askliveimg" data-frame="' +
        esc(reviewStatus.detection_frame_at || reviewStatus.frame_at || "") + '" src="frame.jpg?t=' +
        encodeURIComponent(reviewStatus.detection_frame_at || reviewStatus.frame_at || Date.now()) +
        '" alt="The still picture being reviewed"><div class="detoverlay" id="askliveoverlay"></div></div>';
      meta.push(s.source_mode === "http_jpeg"
        ? "Still picture from the latest HTTP-JPEG check"
        : "Still picture from the latest camera check");
    }
    if (target.kind === "live" && target.sure){
      meta.push("the AI thinks this is __PET_NAME__ — is that right?");
      if (target.confidence !== null && target.confidence !== undefined)
        meta.push("the AI was " + Math.round(target.confidence * 100) +
                  "% sure");
    } else if (ai.ai_on){
      if (target.confidence !== null && target.confidence !== undefined)
        meta.push("the AI was " + Math.round(target.confidence * 100) +
                  "% sure — not sure enough");
    } else {
      meta.push("Movement set this one aside — the AI isn't on yet");
    }
    html = '<div class="asktitle">Review this picture — Is this __PET_NAME__?</div>' + imgHtml +
      (meta.length ? '<div class="askmeta">' + esc(meta.join(" · ")) +
                     '</div>' : "") +
      (ai.ai_on ? "" :
        '<div class="sub">Your answers still save as lessons ' +
        'for the next training.</div>') +
      '<div class="askbtns">' +
      (target.box
        ? '<button type="button" class="askbtn" id="askaccept">' +
          '__PET_NAME_CAP__ is there — box is good</button>' +
          '<button type="button" class="askbtn draw" id="askdraw">' +
          '__PET_NAME_CAP__ is elsewhere — draw correct box</button>'
        : '<button type="button" class="askbtn draw" id="askdraw">' +
          '__PET_NAME_CAP__ is there — draw box</button>') +
      '<button type="button" class="askbtn no" id="askno">No</button>' +
      '<button type="button" class="askbtn" id="askobject">' +
      'Teach an object on this picture</button>' +
      '</div><div id="askmsg"></div>' +
      '<div class="askcounts">' + esc(countsText) + '</div>';
  } else if (!ai.ai_on){
    key = "off";
    html = '<div class="asktitle">Is this __PET_NAME__?</div>' +
      '<div class="sub">The ask spot needs AI detection on. Right ' +
      (ai.mode === "unavailable"
        ? 'now the AI is unavailable — motion is off — so it ' +
          'never gets unsure '
        : 'now the AI is off (motion only), so it never gets ' +
          'unsure ') +
      'about a picture. Pick a model above and, once the AI is ' +
      'running, the pictures it is not sure about will show up ' +
      'here.</div>' +
      '<div class="askcounts">' + esc(countsText) + '</div>';
  } else {
    key = "empty";
    html = '<div class="asktitle">Is this __PET_NAME__?</div>' +
      '<div class="sub">Nothing to ask right now — when the AI ' +
      'isn\'t sure about a picture, it will show up here.</div>' +
      '<div class="askcounts">' + esc(countsText) + '</div>';
  }
  if (key !== askKey){
    askKey = key;
    $("askspot").innerHTML = html;
    const accept = $("askaccept"), no = $("askno"), draw = $("askdraw");
    if (accept && target)
      accept.addEventListener("click", () =>
        answerAsk(target, "boxed", normRect(target.box)));
    if (no && target)
      no.addEventListener("click", () => answerAsk(target, "no"));
    if (draw && target)
      // The candidate was wrong: keep the same frozen picture, but begin a
      // fresh tight label around the pet rather than making the owner wrestle
      // the incorrect giant rectangle into place.
      draw.addEventListener("click", () => startDraw(target));
    const objBtn = $("askobject");
    if (objBtn && target)
      objBtn.addEventListener("click", () => startObjectDraw(target));
    if (target && target.kind === "live")
      paintDetections($("askliveoverlay"), null, reviewStatus, false);
  } else {
    const box = $("askspot").querySelector(".askcounts");
    if (box) box.textContent = countsText;
    // A Teach question is a decision on one picture.  Do not replace that
    // picture or redraw a box from a newer detector pass while the owner is
    // reading it, choosing an answer, or adjusting its box.  The next frame
    // becomes eligible only after answerAsk() clears askKey (or Cancel does).
  }
}
// Teach both-ways (v1.12.49): the owner-initiated half of Teach.
// The AI-asks mode (renderAsk) is unchanged: uncertain frames
// still ask "Is this __PET_NAME__?" with yes/no/draw. This second,
// owner-initiated mode lives in the SAME Teach section only
// (never Live, never Zones): when no question is waiting the
// owner can still draw around the animal on the latest live frame
// and save it as a boxed lesson. It reuses startDraw +
// /answer source=live verdict=boxed, so the lesson files
// exactly like a boxed ask answer: the frozen live frame,
// YOLO class 0 from the frozen Teach registry
// (feedback.TEACH_CLASSES[0] = bearded_dragon), verdicts.jsonl
// index, lessons count, watermarked for Learn like every
// other boxed lesson. No auto-train, no Learn cycle start,
// model unchanged. The class does NOT depend on the panel
// labelmap display: if the panel says class names unavailable,
// this still files as bearded_dragon, and says so plainly.
let teachManualKey = "";
let teachManualFrameAt = "";
function renderTeachManual(s){
  // PERSISTENT manual Teach (owner correction 2026-10-26 21:49):
  // the uncertain pop-up appeared ONCE (lesson 44, 21:39) and
  // then never again, because the queue is 0 when the AI is
  // not unsure. That must never gate manual teaching again.
  // This block is NOT queue-dependent: it renders on every
  // tick, in Teach only, whether waiting is 0 or not, whether
  // an ask is showing or not, and it stays after every save
  // so the owner can draw, save, and draw again, again and
  // again. The preview is the latest scan frame (frame.jpg,
  // refreshed only when frame_at changes, same pattern as the
  // Teach live snapshots card) — day colour frames and dark
  // night IR frames alike; nothing here restricts by light,
  // mode, or time of day. Drawing still freezes liveframe.jpg
  // at tap time via startDraw, so the saved lesson is the
  // frame that was drawn on, never a later one.
  if (drawState || (typeof objectDrawState !== "undefined" && objectDrawState)) return;
  const el = $("teachmanual");
  if (!el) return;
  // A queued review owns the Teach screen.  Showing a second, unrelated
  // picture immediately below it made "Adjust box" look like it belonged to
  // the wrong image.  Manual teaching returns as soon as the review is done.
  if ((typeof pinnedLiveReview !== "undefined" && pinnedLiveReview) || askTarget(s)){
    teachManualKey = "";
    teachManualFrameAt = "";
    el.innerHTML = "";
    return;
  }
  if (teachManualKey !== "manual" || !$("teachmanualdraw")){
    teachManualKey = "manual";
    el.innerHTML =
      '<div class="asktitle">You tell the AI — always here</div>' +
      '<div class="sub">This does not wait for a question. ' +
      'Draw a box around __PET_NAME__ on the latest frame below and ' +
      'save it as a lesson, as often as you like — day or ' +
      'night. This is __PET_NAME__ (bearded_dragon), not a lamp and ' +
      'not an object. It files exactly like a boxed answer, ' +
      'counts in Lessons you\'ve given, and waits for Learn ' +
      'like every other boxed lesson. It does not train a ' +
      'model by itself and does not change the running model.</div>' +
      '<div class="sub">If the panel says class names unavailable, ' +
      'this still files as bearded_dragon — the class comes ' +
      'from the frozen Teach registry (class 0), not from the ' +
      'panel labelmap display.</div>' +
      '<img class="askimg" id="teachmanualimg" alt="Latest frame to teach from">' +
      '<div class="sub" id="teachmanualcap">No frame yet — the latest frame will appear here as soon as one arrives.</div>' +
      '<div class="askbtns"><button type="button" class="askbtn draw" ' +
      'id="teachmanualdraw">Draw around __PET_NAME__ on this frame</button></div><div id="teachmanualmsg"></div>';
    const btn = $("teachmanualdraw");
    if (btn) btn.addEventListener("click", async () => {
      const msg = $("teachmanualmsg");
      if (msg){ msg.className = ""; msg.textContent = "Freezing the latest live frame…"; }
      await startDraw({kind: "live", filename: "live"});
      if (drawState && msg){ msg.className = ""; msg.textContent = ""; }
    });
  }
  const img = $("teachmanualimg");
  const cap = $("teachmanualcap");
  if (img && s.has_frame && s.frame_at && s.frame_at !== teachManualFrameAt){
    teachManualFrameAt = s.frame_at;
    img.src = "frame.jpg?t=" + Date.now();
    if (cap) cap.textContent = "Latest frame — " + s.frame_at;
  } else if (img && !s.has_frame){
    img.style.display = "none";
  } else if (img){
    img.style.display = "block";
  }
}
// Teach list (v1.9.0, replacing the v1.6.0 review strip): the
// waiting pictures as a full list under the ask — every
// unanswered uncertain still, newest first, one row per
// picture with a comfortably sized thumbnail, its time, and
// what the app thought (AI confidence when the AI is on —
// the v1.5.5 caption rule — the honest "from motion" label
// when it isn't). The heading count is the ask's awaiting
// count, the SAME source as the "Frames to label" tile.
// Tapping a row focuses the SAME ask on that picture (all
// three answers, the same /answer filing). Rebuilt only when
// the queue changes (or the AI on/off caption rule flips),
// so a refresh never yanks a picture mid-answer; answering
// files the lesson server-side, the frame leaves the queue,
// and the next tick rebuilds the list without that row —
// no page reload.
let teachListKey = "";
function renderTeachList(s){
  if (drawState || (typeof objectDrawState !== "undefined" && objectDrawState)) return;  // never rebuild under a drawing owner
  const ask = s.ask || {frames: [], awaiting: 0};
  const frames = ask.frames || [];
  const ai = s.ai_status || {};
  const key = frames.map(f => f.filename).join(",") + "|" +
    (ai.ai_on ? "ai" : "motion") + "|" +
    (focusedAsk && focusedAsk.kind === "uncertain"
      ? focusedAsk.filename : "");
  if (key === teachListKey) return;
  teachListKey = key;
  let html = '<div class="striplabel">Teach list — pictures ' +
    'waiting (' + frames.length + ')</div>';
  if (!frames.length){
    html += '<div class="sub">No pictures waiting to teach ' +
      'from right now — when the app isn\'t sure about a ' +
      'picture, it will wait here.</div>';
  } else {
    html += '<div class="teachlist">' + frames.map(f => {
      const what = ai.ai_on
        ? (f.confidence !== null && f.confidence !== undefined
            ? "the AI was " + Math.round(f.confidence * 100) +
              "% sure — not sure enough"
            : "no score recorded")
        : ai.mode === "unavailable"
        ? "set aside earlier, while motion was on — the AI " +
          "isn't on now (motion is off)"
        : "from motion — Movement set this one aside — " +
          "the AI isn't on yet";
      const focused = focusedAsk &&
        focusedAsk.kind === "uncertain" &&
        focusedAsk.filename === f.filename;
      return '<div class="teachrow' + (focused ? " focused" : "") +
        '" data-teach="' + esc(f.filename) +
        '" title="Tap to answer about this picture">' +
        '<img src="uncertain/' + encodeURIComponent(f.filename) +
        '" alt="A picture waiting for an answer">' +
        '<div><div class="twhen">' +
        (f.timestamp ? esc(fmtTime(f.timestamp)) : "Time not recorded") +
        '</div><div class="twhat">' + esc(what) + '</div></div></div>';
    }).join("") + '</div>';
  }
  $("teachlist").innerHTML = html;
  document.querySelectorAll("[data-teach]").forEach(row => {
    row.addEventListener("click", () => {
      focusedAsk = {kind: "uncertain",
                    filename: row.getAttribute("data-teach")};
      teachListKey = ""; askKey = ""; tick();
    });
  });
}
// Lessons you've given (v1.9.0): a READ-ONLY list of the
// lessons already filed, newest first, from status.lessons
// (verdicts.jsonl + the filed pictures, via feedback.py).
// Capped server-side; when there are more than shown, a line
// says so. No undo, no buttons — display only. Rebuilt only
// when the lessons change. Collapsed by default (v1.11.0:
// the owner found 25 big thumbnails too congested and long)
// — a header row with the count, tap to expand/collapse.
// Collapsing hides the list only; the lessons themselves
// (verdicts + filed pictures) are training data and are
// never deleted.
let lessonsKey = "";
let lessonsOpen = false;
// Progress (v1.12.77): the phone app's Progress block,
// mirrored from THIS app's own records (status.progress,
// computed server-side from the feedback store, the ask
// and the learn state) \u2014 lessons filed with their
// verdict split and the phone-app share, questions still
// waiting for answers, the running model and the learn
// state. The phone's own queue figures (waiting to send,
// sent, answers on their way) have no counterpart here
// and are omitted, never invented; the caption says why.
let progressKey = "";
function renderProgress(s){
  const host = $("progress");
  if (!host) return;
  const p = s.progress || {};
  const key = JSON.stringify(p) + "|" +
    JSON.stringify(s.ai_status || {}) + "|" +
    ((s.settings || {}).model_version || "");
  if (key === progressKey) return;
  progressKey = key;
  const L = p.lessons || {};
  const T = p.teach || {};
  const total = L.total || 0;
  const tile = (k, v, cls) =>
    '<div class="tile"><div class="k">' + k +
    '</div><div class="v ' + (cls || "") + '">' + v +
    '</div></div>';
  let html = '<div class="sub" style="margin-bottom:6px">Lessons</div>';
  if (!total){
    html += '<p class="sub">No lessons filed yet \u2014 teach in ' +
      'this panel or from the phone app, and they will ' +
      'count up here.</p>';
  } else {
    html += '<div class="tiles">' +
      tile("Lessons filed", total, "") +
      tile("From the phone app", L.phone || 0, "") +
      '</div><div class="tiles" style="margin-top:8px">' +
      tile("In the picture", L.yes || 0, "") +
      tile("Not there", L.no || 0, "plain") +
      tile("With an outline", L.boxed || 0, "") +
      '</div>';
  }
  html += '<div class="sub" style="margin:10px 0 6px">Teach</div>' +
    '<div class="tiles">' +
    tile("Questions waiting for answers", T.awaiting || 0,
         (T.awaiting || 0) ? "amber" : "") +
    tile("Snapshots waiting to teach",
         T.snapshots_waiting || 0, "") +
    '</div>';
  const ai = s.ai_status || {};
  const modelFile = String(ai.model_path || (s.settings || {}).model_path || "")
    .split("/").pop() || "unknown file";
  html += '<p class="sub" style="margin-top:10px">Running model: ' +
    (ai.ai_on
      ? '<strong>' + esc(modelFile) + '</strong>' +
        (ai.sha_verified ? " \u00b7 fingerprint verified" : "")
      : "not running \u2014 detection is " +
        (ai.mode === "unavailable" ? "unavailable" : "motion only")) +
    '</p>';
  const ln = p.learn || {};
  const learnWords = {
    off: "Learning is off.",
    signed_out: "Learning: not signed in to Kaggle yet.",
    signed_in_ready: "Learning is on and ready.",
    triggered: "Learning: enough new lessons \u2014 ready to send to Kaggle to teach.",
    prepared: "Learning: a lesson package is staged, not yet sent.",
    training: "Learning: a retrain is training on Kaggle now.",
    awaiting_approval: "Learning: a new model is waiting for your approval, in the Learn section below.",
    promoted: "Learning: a new model was promoted and is running.",
    refused: "Learning: the last candidate was refused \u2014 the running model stayed.",
    failed: "Learning: the last cycle failed.",
    rolled_back: "Learning: rolled back to the previous model."};
  html += '<p class="sub">' +
    (learnWords[ln.status] || "Learning is off.") + '</p>';
  if (ln.nightly_text)
    html += '<p class="sub">' + esc(ln.nightly_text) + '</p>';
  html += '<p class="sub">These counts are this detector\'s ' +
    'own records. The phone app keeps its own sending ' +
    'queue \u2014 lessons still waiting on the phone to be ' +
    'sent are counted there, not here.</p>';
  host.innerHTML = html;
}
function renderLessons(s){
  const lessons = Array.isArray(s.lessons) ? s.lessons : [];
  const total = s.lessons_total || 0;
  const key = lessons.map(l => l.verdict + ":" + l.stored_name +
    ":" + l.ts).join(",") + "|" + total + "|" +
    (lessonsOpen ? "open" : "shut");
  if (key === lessonsKey) return;
  lessonsKey = key;
  let html = '<div class="striplabel"><button type="button" ' +
    'class="strip-toggle" data-lessons-toggle aria-expanded="' +
    (lessonsOpen ? "true" : "false") + '">' +
    'Lessons you\'ve given (' + total + ')' +
    '<span class="chev" aria-hidden="true">' +
    (lessonsOpen ? "▾" : "▸") + '</span></button></div>';
  if (!lessons.length){
    html += '<div class="sub">No lessons yet — answers you ' +
      'give above will show up here.</div>';
  } else if (!lessonsOpen){
    html += '<div class="sub">Collapsed — tap above to see the ' +
      'latest ' + lessons.length + ' lessons.</div>';
  } else {
    if (total > lessons.length)
      html += '<div class="sub">Showing latest ' +
        lessons.length + ' of ' + total + ' lessons</div>';
    const words = {yes: "Yes — that's __PET_NAME__", no: "No",
                   boxed: "Boxed"};
    html += lessons.map(l =>
      '<div class="lessonrow"><img src="lessons/' +
      encodeURIComponent(l.verdict) + '/' +
      encodeURIComponent(l.stored_name) +
      '" alt="A lesson you gave">' +
      '<div><div class="lverdict">' +
      esc(words[l.verdict] || l.verdict) +
      (l.classes && l.classes.length
        ? ' — ' + l.classes.map(c => esc(c)).join(", ") : '') + '</div>' +
      '<div class="lwhen">' + (l.ts ? esc(fmtTime(l.ts)) : "") +
      '</div></div></div>').join("");
  }
  $("lessons").innerHTML = html;
  const btn = document.querySelector("[data-lessons-toggle]");
  if (btn) btn.addEventListener("click", () => {
    lessonsOpen = !lessonsOpen;
    lessonsKey = "";  // force a rebuild with the new state
    renderLessons(s);
  });
}
// Draw the box (v1.6.0): the third answer. Drawing happens on
// a STILL — for a live question the current live frame is
// frozen first (the server hands out that one frame plus its
// freeze id, and the save must present the same id, so the
// lesson is the moment that was drawn on, never a later one).
// Drag in empty space to draw; drag a visible corner to resize; then Save.
async function startDraw(target, initialBox=null){
  drawState = {target: target,
               box: initialBox ? normRect(initialBox) : null,
               freezeId: null};
  let src;
  if (target.kind === "live"){
    try {
      const r = await fetch("liveframe.jpg", {cache: "no-store"});
      if (!r.ok) throw new Error("no live frame");
      drawState.freezeId = r.headers.get("X-Freeze-Id");
      src = URL.createObjectURL(await r.blob());
    } catch (e) {
      drawState = null;
      const msg = $("askmsg");
      if (msg){
        msg.className = "err";
        msg.textContent = "Could not freeze the live view — try again.";
      }
      const mm = $("teachmanualmsg");
      if (mm){
        mm.className = "err";
        mm.textContent = "Could not freeze the live view — try again.";
      }
      return;
    }
  } else if (target.kind === "snapshot"){
    src = "snapshots/" + encodeURIComponent(target.filename);
  } else {
    src = "uncertain/" + encodeURIComponent(target.filename);
  }
  askKey = "draw:" + target.kind + ":" + target.filename;
  $("askspot").innerHTML =
    '<div class="asktitle">' + (initialBox
      ? 'Confirm or adjust the box' : 'Draw a box around him') + '</div>' +
    '<div class="drawwrap" id="drawwrap">' +
    '<img id="drawimg" src="' + src + '" alt="Draw on this picture">' +
    '<div class="drawrect" id="drawrect"></div>' +
    '<span class="handle" id="drawh0"></span>' +
    '<span class="handle" id="drawh1"></span>' +
    '<span class="handle" id="drawh2"></span>' +
    '<span class="handle" id="drawh3"></span></div>' +
    '<div class="askmeta">' +
    (target.kind === "live"
      ? 'This is a frozen frame from the live view. The AI\'s box is ' +
        (initialBox ? 'already filled in — adjust it only if needed.' :
         'not filled in; drag a rectangle around him.')
      : (initialBox ? 'The AI\'s box is already filled in — adjust it only if needed.' :
         'Drag a rectangle around him; drag again to redo it.')) +
    '</div>' +
    '<div class="askbtns">' +
    '<button type="button" class="askbtn" id="drawsave" disabled>' +
    (initialBox ? 'Use this box</button>' : 'Save the box</button>') +
    '<button type="button" class="askbtn no" id="drawcancel">' +
    'Cancel</button></div><div id="askmsg"></div>';
  const wrap = $("drawwrap"), rect = $("drawrect");
  const save = $("drawsave");
  const paint = () => {
    if (!drawState.box){ rect.style.display = "none"; return; }
    const b = normRect(drawState.box);
    rect.style.display = "block";
    rect.style.left = (b[0] * 100) + "%";
    rect.style.top = (b[1] * 100) + "%";
    rect.style.width = ((b[2] - b[0]) * 100) + "%";
    rect.style.height = ((b[3] - b[1]) * 100) + "%";
    const corners = [[b[0], b[1]], [b[2], b[1]], [b[0], b[3]], [b[2], b[3]]];
    corners.forEach((c, i) => {
      const h = $("drawh" + i);
      h.style.display = "block";
      h.style.left = (c[0] * 100) + "%";
      h.style.top = (c[1] * 100) + "%";
    });
    const nb = normRect(drawState.box);
    save.disabled = (nb[2] - nb[0]) < 0.01 || (nb[3] - nb[1]) < 0.01;
    const dm = $("askmsg");
    if (dm){
      if (save.disabled){
        dm.className = "err";
        dm.textContent = "That rectangle is too small — drag a bigger one.";
      } else {
        dm.className = "ok";
        dm.textContent = "Rectangle ready — tap Save the box.";
      }
    }
  };
  let drag = null;
  const startResize = (corner, ev) => {
    ev.preventDefault();
    ev.stopPropagation();
    const b = normRect(drawState.box);
    // Keep the diagonal corner fixed. Moving a handle changes only
    // its own corner, so the already drawn box never disappears.
    const opposite = [[b[2], b[3]], [b[0], b[3]],
                      [b[2], b[1]], [b[0], b[1]]][corner];
    drag = {kind: "resize", fixed: opposite};
    try { wrap.setPointerCapture(ev.pointerId); } catch (e) {}
  };
  [0, 1, 2, 3].forEach(corner => {
    $("drawh" + corner).addEventListener("pointerdown", ev =>
      startResize(corner, ev));
  });
  rect.addEventListener("pointerdown", ev => {
    // A drag inside an existing selection moves the whole selection.  It is
    // deliberately separate from empty-space drawing, so a normal attempt to
    // reposition the box cannot erase it.
    ev.preventDefault();
    ev.stopPropagation();
    const b = normRect(drawState.box);
    drag = {kind: "move", start: wrapFrac(wrap, ev), box: b};
    try { wrap.setPointerCapture(ev.pointerId); } catch (e) {}
  });
  wrap.addEventListener("pointerdown", ev => {
    // A handle press is stopped above and resizes the existing box.
    if (ev.target && ev.target.classList &&
        ev.target.classList.contains("handle")) return;
    ev.preventDefault();
    try { wrap.setPointerCapture(ev.pointerId); } catch (e) {}
    const start = wrapFrac(wrap, ev);
    drag = {kind: "new", start: start};
    drawState.box = [start[0], start[1], start[0], start[1]];
    paint();
  });
  wrap.addEventListener("pointermove", ev => {
    if (!drag) return;
    const p = wrapFrac(wrap, ev);
    if (drag.kind === "resize") {
      drawState.box = [drag.fixed[0], drag.fixed[1], p[0], p[1]];
    } else if (drag.kind === "move") {
      const dx = p[0] - drag.start[0], dy = p[1] - drag.start[1];
      const b = drag.box, w = b[2] - b[0], h = b[3] - b[1];
      const left = Math.max(0, Math.min(1 - w, b[0] + dx));
      const top = Math.max(0, Math.min(1 - h, b[1] + dy));
      drawState.box = [left, top, left + w, top + h];
    } else {
      drawState.box = [drag.start[0], drag.start[1], p[0], p[1]];
    }
    paint();
  });
  const finishDrag = () => { drag = null; };
  wrap.addEventListener("pointerup", finishDrag);
  wrap.addEventListener("pointercancel", finishDrag);
  // A detected box was accepted above: show it immediately and make the
  // confirmation button usable without forcing the owner to redraw it.
  if (drawState.box) paint();
  save.addEventListener("click", () => {
    if (drawState && drawState.box)
      answerAsk(drawState.target, "boxed",
                normRect(drawState.box), drawState.freezeId);
  });
  $("drawcancel").addEventListener("click", () => {
    drawState = null; pinnedLiveReview = null; askKey = ""; tick();
  });
}
async function answerAsk(target, verdict, box, freezeId){
  const msg = $("askmsg");
  if (msg){ msg.className = ""; msg.textContent = "Saving…"; }
  const params = {token: FORM_TOKEN, verdict: verdict,
                  source: target.kind, frame: target.filename};
  if (box) params.box = box.map(v => v.toFixed(4)).join(",");
  if (freezeId) params.freeze_id = freezeId;
  try {
    const r = await fetch("answer", {method: "POST",
      body: new URLSearchParams(params)});
    const out = await r.json();
    if (out.ok){
      if (target.kind === "live"){
        liveAskSuppressedFrame = (pinnedLiveReview && pinnedLiveReview.status)
          ? (pinnedLiveReview.status.detection_frame_at || pinnedLiveReview.status.frame_at || "")
          : "";
        pendingLiveAdvance = true;
      }
      drawState = null; focusedAsk = null; pinnedLiveReview = null; askKey = "";
      // Let the normal status tick bring in the next camera frame.  Fetching
      // immediately normally returns the same frame and causes a flash.
    } else if (msg){
      msg.className = "err";
      msg.textContent = out.message || "Could not save that answer.";
    }
  } catch (e) {
    // No raw exception text (v1.5.5): if the app was mid-
    // restart the answer may still have landed — say so.
    if (msg){ msg.className = "err";
      msg.textContent = "Could not save that answer — if the " +
        "app just restarted, check the counts before tapping again."; }
  }
}
// Teach a cage object (v1.12.34): owner-initiated ONLY —
// never auto-generated, because nothing detects objects yet.
// Same Teach workflow as the animal (picture, draw box, file a
// lesson, same Learn cycle) but with a class picker and
// MULTI-box filing: one frozen frame, one box per taught
// thing visible in it, each with its frozen class id. The
// title is never "Is this __PET_NAME__?" and there are NO Yes/No
// buttons here — a "No" for one object cannot be expressed
// in a YOLO label file (empty means nothing is in the
// picture at all), so object asks offer boxes only. The
// confirmation checkbox is mandatory, not a hint: saving
// without drawing every taught object visible would teach
// the unlabelled ones as background.
const TEACH_CLASSES = ["bearded_dragon", "rock", "stick",
  "basket", "cinder_block", "dish"];
const TEACH_OBJECT_CLASSES = TEACH_CLASSES.slice(1);
let objectDrawState = null;
function objectClassFromName(name){
  const n = (name || "").toLowerCase();
  if (n.includes("cinder") || n.includes("block")) return "cinder_block";
  if (n.includes("basket")) return "basket";
  if (n.includes("dish")) return "dish";
  if (n.includes("stick") || n.includes("branch")) return "stick";
  if (n.includes("rock")) return "rock";
  return null;
}
function objectBoxesValid(){
  const st = objectDrawState;
  if (!st || !st.boxes.length) return false;
  if (st.boxes.some(b => !b.class)) return false;
  if (st.boxes.some(b => TEACH_OBJECT_CLASSES.includes(b.class))
      && !st.confirm) return false;
  return true;
}
async function startObjectDraw(target, startingBox, startingName){
  objectDrawState = {target: target, boxes: [], freezeId: null,
    currentClass: null, confirm: false, preview: null};
  if (startingBox && startingBox.length === 4){
    objectDrawState.boxes.push({class: objectClassFromName(startingName),
      box: normRect(startingBox)});
  }
  let src;
  if (target.kind === "live"){
    try {
      const r = await fetch("liveframe.jpg", {cache: "no-store"});
      if (!r.ok) throw new Error("no live frame");
      objectDrawState.freezeId = r.headers.get("X-Freeze-Id");
      src = URL.createObjectURL(await r.blob());
    } catch (e) {
      objectDrawState = null;
      const msg = $("askmsg");
      if (msg){ msg.className = "err";
        msg.textContent = "Could not freeze the live view — try again."; }
      return;
    }
  } else if (target.kind === "snapshot"){
    src = "snapshots/" + encodeURIComponent(target.filename);
  } else {
    src = "uncertain/" + encodeURIComponent(target.filename);
  }
  askKey = "objectdraw:" + target.kind + ":" + target.filename;
  const paintBoxes = () => {
    const st = objectDrawState;
    if (!st) return;
    const layer = $("objboxlayer");
    if (layer) layer.innerHTML = st.boxes.map(b => {
      const r = normRect(b.box);
      return '<div class="drawrect" style="display:block;left:' +
        (r[0] * 100) + '%;top:' + (r[1] * 100) + '%;width:' +
        ((r[2] - r[0]) * 100) + '%;height:' + ((r[3] - r[1]) * 100) +
        '%"></div>';
    }).join("");
    const list = $("objboxlist");
    if (list) list.innerHTML = st.boxes.length ? st.boxes.map((b, i) =>
      '<div class="sub">' + esc(b.class || "no class yet") +
      ' — box ' + (i + 1) +
      ' <button type="button" class="zoneremove" data-objremove="' + i +
      '">Remove</button></div>').join("") : "No boxes yet.";
    document.querySelectorAll("[data-objremove]").forEach(btn => {
      btn.addEventListener("click", () => {
        const idx = parseInt(btn.getAttribute("data-objremove"), 10);
        const removed = objectDrawState.boxes[idx];
        objectDrawState.boxes.splice(idx, 1);
        if (objectDrawState.preview === removed)
          objectDrawState.preview = null;
        paintBoxes(); refreshObjSave();
      });
    });
    refreshObjSave();
  };
  const refreshObjSave = () => {
    const save = $("objsave");
    if (save) save.disabled = !objectBoxesValid();
  };
  $("askspot").innerHTML =
    '<div class="asktitle">Teach a cage object</div>' +
    '<div class="sub">This is NOT __PET_NAME__\'s ask — there is no Yes or No ' +
    'here, only boxes. Pick a class, then drag a rectangle around ' +
    'that thing. Draw __PET_NAME__ too if in the picture (recommended, ' +
    'not required) — but draw every taught object you can see, or ' +
    'tick the confirmation below, or the save stays off: an ' +
    'unlabelled visible object would be taught as background.</div>' +
    '<div class="drawwrap" id="objdrawwrap">' +
    '<img id="drawimg" src="' + src + '" alt="Draw on this picture">' +
    '<div id="objboxlayer"></div></div>' +
    '<div class="askbtns" id="objclasses">' +
    TEACH_CLASSES.map(c =>
      '<button type="button" class="askbtn" data-objclass="' + c + '">' +
      esc(c === "bearded_dragon" ? "__PET_NAME_CAP__" : c) + '</button>').join("") +
    '</div>' +
    '<div class="sub" id="objclasshint">Pick a class first, then drag ' +
    'a rectangle around that thing.</div>' +
    '<div id="objboxlist"></div>' +
    '<label class="sub"><input type="checkbox" id="objconfirm"> ' +
    'I have drawn every taught object I can see in this picture, ' +
    'or none of the others are visible.</label>' +
    '<div class="askbtns">' +
    '<button type="button" class="askbtn" id="objsave" disabled>' +
    'Save these boxes</button>' +
    '<button type="button" class="askbtn no" id="objcancel">' +
    'Cancel</button></div><div id="askmsg"></div>';
  const wrap = $("objdrawwrap");
  document.querySelectorAll("[data-objclass]").forEach(btn => {
    btn.addEventListener("click", () => {
      const cls = btn.getAttribute("data-objclass");
      const st = objectDrawState;
      const unclassed = st.boxes.find(b => !b.class);
      if (unclassed) unclassed.class = cls;
      else st.currentClass = cls;
      const hint = $("objclasshint");
      if (hint) hint.textContent = "Class: " + cls +
        " — drag a rectangle around that thing, or pick another class.";
      paintBoxes();
    });
  });
  $("objconfirm").addEventListener("change", ev => {
    objectDrawState.confirm = ev.target.checked;
    refreshObjSave();
  });
  let dragStart = null;
  wrap.addEventListener("pointerdown", ev => {
    ev.preventDefault();
    try { wrap.setPointerCapture(ev.pointerId); } catch (e) {}
    if (!objectDrawState.currentClass &&
        !objectDrawState.boxes.some(b => !b.class)){
      const hint = $("objclasshint");
      if (hint) hint.textContent = "Pick a class first, then drag.";
      return;
    }
    dragStart = wrapFrac(wrap, ev);
  });
  wrap.addEventListener("pointermove", ev => {
    if (!dragStart) return;
    const p = wrapFrac(wrap, ev);
    const st = objectDrawState;
    const cls = st.currentClass ||
      (st.boxes.find(b => !b.class) || {}).class || null;
    if (!st.preview){
      st.preview = {class: cls, box: [dragStart[0], dragStart[1], p[0], p[1]]};
      st.boxes.push(st.preview);
    } else {
      st.preview.box = [dragStart[0], dragStart[1], p[0], p[1]];
      if (cls) st.preview.class = cls;
    }
    paintBoxes();
  });
  wrap.addEventListener("pointerup", () => {
    const st = objectDrawState;
    if (st && st.preview){
      const nb = normRect(st.preview.box);
      if ((nb[2] - nb[0]) < 0.01 || (nb[3] - nb[1]) < 0.01){
        st.boxes.splice(st.boxes.indexOf(st.preview), 1);
      } else {
        st.preview.box = nb;
      }
      st.preview = null;
      paintBoxes();
    }
    dragStart = null;
  });
  $("objsave").addEventListener("click", () => {
    if (objectDrawState) answerAskObject(objectDrawState.target,
      objectDrawState.boxes, objectDrawState.freezeId);
  });
  $("objcancel").addEventListener("click", () => {
    objectDrawState = null; askKey = ""; tick();
  });
  paintBoxes();
}
async function answerAskObject(target, boxes, freezeId){
  const msg = $("askmsg");
  if (msg){ msg.className = ""; msg.textContent = "Saving…"; }
  const params = {token: FORM_TOKEN, verdict: "boxed",
                  source: target.kind, frame: target.filename,
                  boxes: JSON.stringify(boxes.map(b => ({class: b.class,
                    box: normRect(b.box).map(v => +v.toFixed(4))}))),
                  confirm_all_visible: "1"};
  const first = boxes[0];
  if (first) params.box = normRect(first.box).map(v => v.toFixed(4)).join(",");
  if (freezeId) params.freeze_id = freezeId;
  try {
    const r = await fetch("answer", {method: "POST",
      body: new URLSearchParams(params)});
    const out = await r.json();
    if (out.ok){
      objectDrawState = null; focusedAsk = null; askKey = "";
      tick();
    } else if (msg){
      msg.className = "err";
      msg.textContent = out.message || "Could not save that answer.";
    }
  } catch (e) {
    if (msg){ msg.className = "err";
      msg.textContent = "Could not save that answer — if the " +
        "app just restarted, check the counts before tapping again."; }
  }
}
// Zones drawer (v1.6.0; Zones v2 in v1.7.0): its own
// section, NOT inside Settings. The canvas is a frozen
// frame from the live view when one is available, else the
// newest snapshot — the hint line says which. Zones v2:
// every zone can be removed, the owner can add their own
// named marks, and a zone is drawn either as a Rectangle
// (drag) or as an Outline (tap points around the thing;
// tap the first point again or Finish outline to close).
// Zones are drawn as filled outlines (an SVG polygon per
// zone, semi-transparent fill + strong stroke + name label)
// so they are unmistakable on the picture. All zones ride
// the existing settings endpoint as their own scoped form
// (_form: "zones", only zones_json — the server keeps the
// three classic options in sync with it). Built once per
// picture/values key so the 3-second refresh never yanks a
// drag or a half-drawn outline.
const ZONE_CLASSICS = [
  {classic: "basking", key: "basking_zone", name: "Basking", color: "#f0b95c"},
  {classic: "hide", key: "hide_zone", name: "Hide", color: "#8fa8bf"},
  {classic: "feed", key: "feed_zone", name: "Feed", color: "#63e6a4"},
];
// Kept for the settings-form fallback values and old names.
const ZONE_META = ZONE_CLASSICS;
const ZONE_DEFAULTS = {basking_zone: [0.55, 0.05, 0.95, 0.45],
  hide_zone: [0.02, 0.55, 0.30, 0.95],
  feed_zone: [0.40, 0.60, 0.60, 0.95]};
const ZONE_PALETTE = ["#e07856", "#d9a441", "#9db38a", "#c98a5e",
  "#a3b18a", "#b08968", "#8fa8bf", "#d9c29a"];
let zonesKey = "", zonesList = null, zonesActiveId = null;
// Camera-shift auto-move, phase 1: the latest server state
// (proposal / message / reference / undo) from api/status,
// refreshed on every tick by render().
let cameraShift = null;
let objectMove = null;
function cameraShiftKey(cs){
  if (!cs) return "none";
  return JSON.stringify([cs.proposal ? [cs.proposal.dx_frac,
    cs.proposal.dy_frac, cs.proposal.zones, cs.proposal.boxes]
    : null, cs.message || "", !!cs.can_undo]);
}
let zonesMode = "rect", zonesDraft = null, zonesPending = null;
let zonesAdvancedShow = false, zonesDrawingEnlarged = false;
let zonesRectDraft = null, zonesDragging = false, zonesDirty = false;
let zonesCanvasInfo = null, zonesNameDraft = "";
// Zones picture pin (fix for the 2026-10-26 17:56 live case):
// a manually updated live picture is PINNED, so the 3-second
// tick / renderZones can never swap it back to the server
// snapshot canvas while this page is open. The server-side
// zones_picture.jpg file (below) is what makes the same
// picture survive a reload; this flag is the in-page guard.
let zonesLivePinned = false;
function zonesPinnedKey(zones){
  let cs = "";
  try { cs = cameraShiftKey(cameraShift); } catch (e) { cs = ""; }
  return "live-pinned|" + JSON.stringify(zones || []) + "|" + cs;
}
// Zones manual picture update (v1.12.36): the Zones picture is a
// STILL, built once per page load and never auto-refreshed by the
// 3-second tick (renderZones keeps its key/dirty guards below) —
// that is why a daytime picture can still sit there at night.
// Update picture is the owner's manual tap to fetch the newest
// picture at that moment and re-render the drawer on it. It is
// NOT a live stream (no live.mjpg here), it never deletes,
// moves, or renames a zone or cage object, and it never drops
// an in-progress draft: zonesList, zonesDraft, zonesPending,
// zonesNameDraft and zonesDirty are all left exactly as they
// were — buildZones only reads them. zonesCameraMoved stays
// on until the owner taps Hide warning, so the warning cannot
// be lost by a rebuild.
let zonesCameraMoved = false;
// Zones drawing-window fix (v1.12.60): one builder for the
// drawing picture's URL, shared by buildZones (which renders
// the <img>) and renderZones (which retries ONLY this src
// while the img has never loaded — see there).
// Zones picture identity + src (steady-editor fix): the
// picture on show is a frozen still, so its identity is
// the source plus what names THIS still — the snapshot
// file (snapshot pictures) or the pinned frame's time
// (manual pictures). A live canvas keeps one identity
// for the still first built from it: refetching
// liveframe.jpg later would silently swap the picture
// under the drawn zones, which this editor never does.
// The src cache-buster is that identity, NOT Date.now():
// every rebuild used to mint a brand-new URL (and every
// panel response is no-store), so each rebuild — chip
// tap, mode switch, Add, Cancel, a tick whose key moved
// — forced the browser to download the picture again,
// and while it downloaded the wrap collapsed to the thin
// broken strip in the owner's 2026-10-27 recording. Same
// picture \u2192 same URL; a genuinely new picture (an
// Update picture pin, a newer snapshot) \u2192 a new URL.
function zonesPictureId(zc){
  if (!zc || !zc.source) return "";
  if (zc.source === "snapshot")
    return "snapshot|" + (zc.snapshot || "");
  if (zc.source === "manual")
    return "manual|" + (zc.frame_at || zc._picToken || "");
  return "live|still";
}
function zonesPictureSrc(zc){
  if (zc.source === "manual" || zc.source === "live"){
    if (!zc.frame_at && !zc._picToken)
      zc._picToken = String(Date.now());
    const tok = zc.frame_at
      ? String(new Date(zc.frame_at).getTime())
      : zc._picToken;
    return (zc.source === "manual"
      ? "saved-zones-picture.jpg?t=" : "liveframe.jpg?t=")
      + tok;
  }
  return "snapshots/" + encodeURIComponent(zc.snapshot);
}
function zonesPictureLabel(zc){
  if (!zc || !zc.source) return "No picture yet.";
  if (zc.source === "live" || zc.source === "manual")
    return zc.frame_at
      ? "Picture from " + fmtTime(zc.frame_at) +
        " — a still from the live view, not a moving stream."
      : "Picture from the live view just now — a still, not a moving stream.";
  return "Picture from " + snapCaption(zc.snapshot) +
    " — the newest snapshot, a still.";
}
async function updateZonesPicture(){
  // Zones drawer snapshot-fallback fix: do NOT trust
  // zones_canvas.source here. That field is "live" only when
  // live_ok is true at status time — live_ok is a 10-second
  // freshness window on the attached live source, and in
  // HTTP-JPEG mode there is no live source object at all, so
  // the canvas falls back to the newest motion snapshot even
  // though liveframe.jpg itself still serves a current frame
  // (freeze_live_frame, including its HTTP-JPEG _frame
  // fallback). On 2026-10-26 that meant tapping Update picture
  // "updated" to a 2026-10-24 snapshot and labelled it as the
  // newest, while Live showed the current view. So, like the
  // 1.12.37 cage fix, probe liveframe.jpg first, regardless of
  // the canvas source; fall back to a snapshot only when it is
  // a genuinely different file; otherwise say plainly that the
  // picture has NOT changed. Never rebuild on a failure, never
  // swap a live picture back to an old snapshot, never touch
  // zonesList, zonesDraft, zonesPending, zonesNameDraft or
  // zonesDirty — buildZones only reads them — and never turn
  // this into a stream (no tick refresh).
  const msg = $("zonesmsg");
  if (msg){ msg.className = ""; msg.textContent = "Updating picture…"; }
  let s;
  try {
    const r = await fetch("api/status", {cache: "no-store"});
    if (!r.ok) throw new Error("status");
    s = await r.json();
  } catch (e) {
    if (msg){ msg.className = "err";
      msg.textContent = "Could not update the picture — the panel did not answer. The picture has not changed."; }
    return;
  }
  const zc = s.zones_canvas || {source: null, snapshot: null};
  const old = zonesCanvasInfo;
  const oldLabel = (old && old.source) ? zonesPictureLabel(old) : "no picture yet";
  const hadDraft = !!(zonesDraft || zonesPending || zonesDirty);
  const notMoved = " Your zones and cage objects have NOT moved — they were drawn on the old view and no longer line up. Redraw each zone on this new picture and Save zones, and re-baseline your cage objects (see the warning above).";
  const draftNote = hadDraft ? " Your unfinished drawing is still there — check it against the new picture before saving." : "";
  // 1. Fresh live grab first, whatever the canvas said.
  let liveOk = false;
  try {
    const pr = await fetch("liveframe.jpg", {cache: "no-store"});
    liveOk = !!pr.ok;
  } catch (e) { liveOk = false; }
  if (liveOk){
    // Pin the live still server-side FIRST, so the picture on
    // show is a saved file, not a message: POST pin-picture freezes the current live frame to
    // zones_picture.jpg and returns its time. Only then swap
    // the drawer to it. If the server explicitly refuses to
    // save it, say plainly the picture has NOT changed —
    // never a new label on the old picture. (A probe-only
    // answer with no pin JSON — old test drivers — falls back
    // to the live canvas with the client pin below, so the
    // tick still cannot revert it in-page.)
    let pinFailed = false, pinnedOk = false, pinnedFrameAt = null;
    try {
      const pin = await fetch("api/camera-shift/pin-picture",
        {method: "POST", body: new URLSearchParams({token: FORM_TOKEN})});
      if (pin.ok){
        const out = await pin.json();
        if (out && out.ok === false) pinFailed = true;
        else if (out && out.ok){ pinnedOk = true; pinnedFrameAt = out.frame_at || null; }
      }
    } catch (e) { /* fall back to live canvas + client pin */ }
    if (pinFailed){
      if (msg){ msg.className = "err";
        msg.textContent = "Picture has NOT changed — the new live still could not be saved. Try Update picture again."; }
      return;
    }
    zonesCanvasInfo = {source: pinnedOk ? "manual" : "live", snapshot: null,
      frame_at: pinnedFrameAt || (zc.source === "live" ? zc.frame_at : (s.frame_at || zc.frame_at || null)),
      live_available: true};
    zonesLivePinned = true;
    zonesKey = zonesPinnedKey(s.zones || []);
    zonesCameraMoved = true;
    buildZones();
    // New picture, AI knows it AND AI reference moves to it:
    // note + shift check run against the OLD reference first
    // (so a proposal can still be offered), THEN the reference
    // is anchored to this new picture (see noteCheckThenAnchor).
    // Zones/boxes themselves do NOT move here — Confirm is
    // still required for any shift. If anchoring fails, the
    // message says so plainly and Save zones remains the
    // fallback anchor; the display picture is still the new one.
    let shiftNote = "", anchorNote = "";
    if (typeof noteCheckThenAnchor === "function"){
      try { const r = await noteCheckThenAnchor(
        zonesCanvasInfo.frame_at || s.frame_at || "live");
        shiftNote = r.shiftNote || ""; anchorNote = r.anchorNote || ""; }
      catch (e) { shiftNote = ""; anchorNote = ""; }
    } else if (typeof noteNewPictureAndCheck === "function"){
      try { shiftNote = await noteNewPictureAndCheck(
        zonesCanvasInfo.frame_at || s.frame_at || "live"); }
      catch (e) { shiftNote = ""; }
    }
    if (msg){ msg.className = "ok";
      msg.textContent = "Picture updated — " + zonesPictureLabel(zonesCanvasInfo) +
        shiftNote + anchorNote + notMoved + draftNote; }
    return;
  }
  // 2. Snapshot fallback only for a genuinely different file.
  // A snapshot that is already on show is not an update, and
  // swapping a live picture back to an old snapshot would be
  // a regression, not a fix.
  // Snapshot date, for the regression guard below: a snapshot
  // only counts as an update if it is newer than the picture
  // already on show. Server snapshots sort newest-first, but
  // never trust "different file" alone -- an old snapshot must
  // never replace a newer live picture.
  const snapTime = (name) => {
    const m = String(name || "").match(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_/);
    return m ? new Date(+m[1], +m[2]-1, +m[3], +m[4], +m[5], +m[6]).getTime() : null;
  };
  const oldTime = old && old.source === "live" && old.frame_at
    ? new Date(old.frame_at).getTime()
    : (old && old.source === "snapshot" ? snapTime(old.snapshot) : null);
  const newSnapTime = snapTime(zc.snapshot);
  if (zc.source === "snapshot" && zc.snapshot &&
      (oldTime === null || (newSnapTime !== null && newSnapTime > oldTime))){
    try {
      const pr = await fetch("snapshots/" + encodeURIComponent(zc.snapshot),
                             {cache: "no-store"});
      if (!pr.ok) throw new Error("picture");
    } catch (e) {
      if (msg){ msg.className = "err";
        msg.textContent = "The newest snapshot (" + zonesPictureLabel(zc) +
          ") could not be loaded — the picture has not changed. It is still the old picture (" + oldLabel + ")."; }
      return;
    }
    // The server manual picture (if any) must be cleared, or the
    // next tick's server canvas would swap this snapshot back
    // to the old manual still. A clear that explicitly fails
    // (ok:false JSON) is a plain failure, not an update; a
    // no-JSON answer (old drivers) proceeds with the client swap.
    let clearFailed = false;
    try {
      const cr = await fetch("api/camera-shift/clear-picture",
        {method: "POST", body: new URLSearchParams({token: FORM_TOKEN})});
      if (cr.ok){ const o = await cr.json(); if (o && o.ok === false) clearFailed = true; }
    } catch (e) {}
    if (clearFailed){
      if (msg){ msg.className = "err";
        msg.textContent = "Picture has NOT changed — the old saved picture could not be cleared. Try Update picture again."; }
      return;
    }
    zonesCanvasInfo = zc;
    zonesLivePinned = false;
    zonesKey = (zc.source || "none") + "|" + (zc.snapshot || "") +
      "|" + JSON.stringify(s.zones || []);
    zonesCameraMoved = true;
    buildZones();
    let shiftNoteSnap = "";
    if (typeof noteNewPictureAndCheck === "function"){
      try { shiftNoteSnap = await noteNewPictureAndCheck(zc.snapshot); }
      catch (e) { shiftNoteSnap = ""; }
    }
    if (msg){ msg.className = "ok";
      msg.textContent = "Picture updated to the newest snapshot — " +
        zonesPictureLabel(zc) +
        " — but no fresh live frame was available." + shiftNoteSnap + notMoved + draftNote; }
    return;
  }
  // 3. Honest failure: no rebuild, no relabelling, no false update.
  if (msg){ msg.className = "err";
    msg.textContent = "Picture has NOT changed — no fresh live frame right now, and the newest snapshot is still the old picture (" + oldLabel + "). Try Update picture again in a bit."; }
}
function hideZonesCameraWarning(){
  zonesCameraMoved = false;
  buildZones();
}
// Camera-shift auto-move, phase 1: one POST helper for the
// check / confirm / dismiss / undo endpoints. The server
// answers with the new camera_shift state; tick() re-renders
// both the Zones dashed view and the cage dashed boxes.
// Token-stale retry (v1.12.42 fix, same pattern as cagePost v1.12.31):
// FORM_TOKEN is per-process and rotates on every app restart, and
// every settings save restarts the app. A page left open across a
// restart/update can therefore post a stale token: the server
// answers 403 {"ok": false, "message": "invalid form token"}.
// Previously saveZones and cameraShiftPost displayed that message
// and stopped, with no retry, even though a fresh token was one
// api/status fetch away. This helper refreshes the token from
// api/status (no-store, no render, so drafts are untouched) and
// retries once with the fresh token; makeParams must rebuild the
// body on each call so the retry carries the new token.
async function refreshFormToken(){
  try {
    const sr = await fetch("api/status", {cache: "no-store"});
    if (sr.ok){ const s = await sr.json();
      if (s.form_token) FORM_TOKEN = s.form_token; }
  } catch (e) { /* proceed with the old token; retry below handles it */ }
}
async function postWithTokenRetry(path, makeParams){
  let r = await fetch(path, {method: "POST", body: makeParams()});
  let out = await r.json();
  const tokenBad = r.status === 403
    || (out && out.message
      && String(out.message).indexOf("invalid form token") >= 0);
  if (!tokenBad) return {status: r.status, out: out};
  await refreshFormToken();
  r = await fetch(path, {method: "POST", body: makeParams()});
  out = await r.json();
  return {status: r.status, out: out};
}
async function cameraShiftPost(path){
  const msg = $("zonesmsg");
  if (msg){ msg.className = ""; msg.textContent = "Checking…"; }
  try {
    const res = await postWithTokenRetry(path,
      () => new URLSearchParams({token: FORM_TOKEN}));
    const out = res.out;
    if (msg){ msg.className = out.ok ? "ok" : "err";
      msg.textContent = out.message || ""; }
  } catch (e) {
    if (msg){ msg.className = "err";
      msg.textContent = "The panel did not answer — nothing was moved."; }
  }
  tick();
}
// New-picture note (v1.12.42 fix): when Update picture actually
// gets a NEW picture, tell the server so the AI knows it is a
// new picture — without silently overwriting the scene
// reference. The server records new_picture_at and reports
// whether the reference still matches it; Save zones (now
// token-retry safe) is what anchors the reference to the new
// picture, and Check if camera moved is what proposes a shift
// against the OLD reference. Never moves zones/boxes here.
async function noteNewPicture(pictureAt){
  try {
    const res = await postWithTokenRetry(
      "api/camera-shift/new-picture",
      () => new URLSearchParams({token: FORM_TOKEN,
        picture_at: pictureAt || ""}));
    return res.out && res.out.message ? res.out.message : null;
  } catch (e) { return null; }
}
async function noteNewPictureAndCheck(pictureAt){
  const parts = [];
  try {
    const n = await noteNewPicture(pictureAt);
    if (n) parts.push(n);
  } catch (e) {}
  try {
    const res = await postWithTokenRetry("api/camera-shift/check",
      () => new URLSearchParams({token: FORM_TOKEN}));
    if (res.out && res.out.message)
      parts.push("Shift check: " + res.out.message);
    tick();
  } catch (e) {}
  return parts.length ? " " + parts.join(" ") : "";
}
// Zones Update picture, live branch only: note + shift check
// against the OLD reference, THEN anchor the AI reference to
// the new picture. Order matters — anchoring first would make
// the check compare the new picture against itself and find
// no shift, so no proposal could ever be offered. The stored
// proposal (if any) survives anchoring, and Confirm still
// moves zones/boxes; anchoring alone never moves a zone/box.
// A snapshot update does NOT call this — a snapshot is not
// the current live frame, so its message keeps saying Save
// zones to anchor the AI.
async function noteCheckThenAnchor(pictureAt){
  let shiftNote = "", anchorNote = "";
  try { await noteNewPicture(pictureAt); } catch (e) {}
  try {
    const res = await postWithTokenRetry("api/camera-shift/check",
      () => new URLSearchParams({token: FORM_TOKEN}));
    if (res.out && res.out.message)
      shiftNote = " Shift check: " + res.out.message;
    tick();
  } catch (e) {}
  try {
    const res = await postWithTokenRetry("api/camera-shift/anchor-picture",
      () => new URLSearchParams({token: FORM_TOKEN}));
    if (res.out && res.out.message) anchorNote = " " + res.out.message;
    else anchorNote = " AI reference NOT updated — Save zones on this new picture to anchor it.";
    tick();
  } catch (e) {
    anchorNote = " AI reference NOT updated — Save zones on this new picture to anchor it.";
  }
  return {shiftNote: shiftNote, anchorNote: anchorNote};
}
async function checkCameraShift(){
  await cameraShiftPost("api/camera-shift/check");
}
function zoneColor(z){
  const classic = ZONE_CLASSICS.find(c => c.classic === z.classic);
  if (classic) return classic.color;
  if (!zonesList) return ZONE_PALETTE[0];
  const customs = zonesList.filter(x => !x.classic);
  return ZONE_PALETTE[Math.max(0, customs.indexOf(z)) % ZONE_PALETTE.length];
}
function zonePointsAttr(points){
  return points.map(p => (p[0] * 100) + "," + (p[1] * 100)).join(" ");
}
function zoneRectPoints(r){
  return [[r[0], r[1]], [r[2], r[1]], [r[2], r[3]], [r[0], r[3]]];
}
function paintZones(){
  const svg = $("zonesvg"), labels = $("zonelabels");
  if (!svg || !labels || !zonesList) return;
  let shapes = "", chips = "";
  const drawShape = (points, color, active, dashed) => {
    shapes += '<polygon points="' + zonePointsAttr(points) +
      '" fill="' + color + '40" stroke="' + color +
      '" stroke-width="' + (active ? 1.1 : 0.6) +
      '" stroke-linejoin="round"' +
      (dashed ? ' stroke-dasharray="2,1.2"' : "") + '/>';
  };
  for (const z of zonesList){
    const color = zoneColor(z);
    const pts = z.shape === "rect"
      ? zoneRectPoints([z.points[0][0], z.points[0][1],
                        z.points[1][0], z.points[1][1]])
      : z.points;
    drawShape(pts, color, z.id === zonesActiveId && !zonesPending, false);
    const xs = pts.map(p => p[0]), ys = pts.map(p => p[1]);
    chips += '<span class="zonelabel" style="background:' + color +
      ';left:' + (Math.min(...xs) * 100) + '%;top:' +
      (Math.min(...ys) * 100) + '%">' + esc(z.name) + '</span>';
  }
  // Camera-shift proposal (phase 1): dashed outlines of where
  // the zones would move to. Nothing is saved until Confirm.
  const prop = cameraShift && cameraShift.proposal;
  if (prop && Array.isArray(prop.zones)){
    for (const z of prop.zones){
      const orig = (zonesList || []).find(x => x.id === z.id);
      const color = zoneColor(orig || z);
      const pts = z.shape === "rect"
        ? zoneRectPoints([z.points[0][0], z.points[0][1],
                          z.points[1][0], z.points[1][1]])
        : z.points;
      drawShape(pts, color, false, true);
    }
  }
  if (zonesRectDraft){
    const r = normRect(zonesRectDraft);
    drawShape(zoneRectPoints(r), "#ffffff", true, true);
  }
  if (zonesDraft && zonesDraft.points.length){
    const pts = zonesDraft.points;
    shapes += '<polyline points="' + zonePointsAttr(pts) +
      '" fill="rgba(255,255,255,0.10)" stroke="#ffffff" ' +
      'stroke-width="0.7" stroke-linejoin="round"/>';
    pts.forEach((p, i) => {
      shapes += '<circle cx="' + (p[0] * 100) + '" cy="' +
        (p[1] * 100) + '" r="' + (i === 0 ? 1.5 : 1.1) +
        '" fill="#ffffff" stroke="#08130c" stroke-width="0.3"/>';
    });
  }
  svg.innerHTML = shapes;
  labels.innerHTML = chips;
  // Enlarged-view fix (v1.12.64): in the enlarged
  // drawing view the wrap is the whole screen and the
  // picture is letterboxed inside it — pin the shape +
  // label layers onto the picture's real rectangle, or
  // the outlines render against the screen (up in the
  // black band, stretched). A no-op everywhere the
  // picture fills the wrap, which is every other state
  // of this drawer.
  if (typeof fitOverlayToPicture === "function"){
    const zw = $("zonewrap");
    fitOverlayToPicture(zw, svg);
    fitOverlayToPicture(zw, labels);
  }
  const finish = $("zonefinish");
  if (finish) finish.disabled = !zonesDraft || zonesDraft.points.length < 3;
  // Zones drawing-window fix (v1.12.60): the outline draft bar
  // belongs to outline drawing only — keep its hidden state in
  // sync here, where every draft change lands (first point,
  // undo-to-empty), not just at buildZones time.
  const draftBar = $("zonedraftbar");
  if (draftBar)
    draftBar.hidden = !(zonesMode === "outline" && zonesDraft);
}
function validateZoneName(name){
  const n = String(name || "").trim();
  if (!n) return "Give the mark a name first.";
  if (n.length > 40)
    return "That name is too long (40 characters max).";
  const reserved = ZONE_CLASSICS.find(
    c => c.name.toLowerCase() === n.toLowerCase());
  if (reserved && !(zonesList || []).some(z => z.classic === reserved.classic))
    return "That is one of the three tracked zones — use its Add button below instead.";
  const clash = (zonesList || []).some(
    z => z.name.toLowerCase() === n.toLowerCase());
  if (clash)
    return "There's already a mark called \"" + n +
      "\" — pick a different name.";
  return null;
}
function addCustomMark(){
  const msg = $("zonesmsg");
  const err = validateZoneName(zonesNameDraft);
  if (err){
    if (msg){ msg.className = "err"; msg.textContent = err; }
    return;
  }
  const name = zonesNameDraft.trim();
  zonesPending = {id: "custom-" + Date.now().toString(36) + "-" +
    Math.floor(Math.random() * 46656).toString(36),
    name: name, classic: null};
  zonesNameDraft = "";
  if (msg){ msg.className = ""; msg.textContent = "Now draw the " +
    name + " on the picture (" +
    (zonesMode === "outline" ? "tap points around it" : "drag a rectangle") +
    ")."; }
  buildZones();
}
function addClassicMark(classic){
  const meta = ZONE_CLASSICS.find(c => c.classic === classic);
  if (!meta) return;
  zonesPending = {id: meta.classic, name: meta.name, classic: meta.classic};
  const msg = $("zonesmsg");
  if (msg){ msg.className = ""; msg.textContent = "Now draw the " +
    meta.name + " zone on the picture."; }
  buildZones();
}
function cancelPending(){
  zonesPending = null; zonesDraft = null; zonesRectDraft = null;
  buildZones();
}
function removeZone(id){
  // Remove this zone: a classic becomes unset (it can be
  // drawn again from the Add row); a custom mark disappears.
  // The removal saves through the same scoped zones save.
  zonesList = (zonesList || []).filter(z => z.id !== id);
  if (zonesActiveId === id)
    zonesActiveId = zonesList.length ? zonesList[0].id : null;
  zonesDraft = null;
  zonesDirty = true;
  buildZones();
  saveZones();
}
function zonesTargetLabel(){
  if (zonesPending) return zonesPending.name;
  const z = (zonesList || []).find(x => x.id === zonesActiveId);
  return z ? z.name : null;
}
function commitDrawn(shape, points){
  if (zonesPending){
    zonesList = zonesList || [];
    zonesList.push({id: zonesPending.id, name: zonesPending.name,
      classic: zonesPending.classic, shape: shape, points: points});
    zonesActiveId = zonesPending.id;
    zonesPending = null;
  } else {
    const z = (zonesList || []).find(x => x.id === zonesActiveId);
    if (!z) return;
    z.shape = shape; z.points = points;
  }
  zonesDirty = true;
  const doneMsg = $("zonesmsg");
  if (doneMsg){ doneMsg.className = ""; doneMsg.textContent = ""; }
  buildZones();
}
function closeOutline(){
  // Finish the outline: at least 3 points, closed into a
  // polygon for the target zone (or the pending new mark).
  if (!zonesDraft) return;
  if (zonesDraft.points.length < 3){
    const msg = $("zonesmsg");
    if (msg){ msg.className = "err";
      msg.textContent = "An outline needs at least 3 points — " +
        "tap more points around it, or Cancel."; }
    return;
  }
  const points = zonesDraft.points.map(p => p.slice());
  zonesDraft = null;
  commitDrawn("poly", points);
}
function undoOutlinePoint(){
  if (!zonesDraft) return;
  zonesDraft.points.pop();
  if (!zonesDraft.points.length) zonesDraft = null;
  paintZones();
}
function cancelOutline(){
  zonesDraft = null;
  buildZones();
}

// Zone object counts (2026-10-26, owner: "Can we have it showing
// there? How many items the object in zone have in them?").
// Panel-only, computed from the status data already on the page
// (zones + cage objects) — no new server endpoint, no zone or
// object change, no draft/flash-guard change. An object counts
// for a zone only if its box CENTRE is inside that zone. A box
// straddling two zones therefore counts once, in the zone its
// centre is in — never double-counted. Objects whose centre is
// in no zone are listed separately, so per-zone counts plus
// "Not in a zone" always add up to the total.
let zoneCageObjects = [];
function zonePointInPolygon(x, y, pts){
  let inside = false;
  for (let i = 0, j = pts.length - 1; i < pts.length; j = i++){
    const xi = pts[i][0], yi = pts[i][1], xj = pts[j][0], yj = pts[j][1];
    if ((yi > y) !== (yj > y) &&
        x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}
function zoneContainsPoint(z, cx, cy){
  if (!z || !Array.isArray(z.points) || !z.points.length) return false;
  if (z.shape === "rect" && z.points.length >= 2){
    const xs = [z.points[0][0], z.points[1][0]];
    const ys = [z.points[0][1], z.points[1][1]];
    return cx >= Math.min(...xs) && cx <= Math.max(...xs) &&
      cy >= Math.min(...ys) && cy <= Math.max(...ys);
  }
  return zonePointInPolygon(cx, cy, z.points);
}
function zoneObjectCounts(zones, objs){
  const perZone = (zones || []).map(z => ({id: z.id, name: z.name, names: []}));
  const unzoned = [];
  for (const o of (objs || [])){
    const box = Array.isArray(o.box) && o.box.length >= 4 ? o.box : null;
    const name = String(o.name || "Unnamed");
    if (!box){ unzoned.push(name); continue; }
    const cx = (Number(box[0]) + Number(box[2])) / 2;
    const cy = (Number(box[1]) + Number(box[3])) / 2;
    let found = null;
    for (const pz of perZone){
      const z = (zones || []).find(zz => zz.id === pz.id);
      if (z && zoneContainsPoint(z, cx, cy)){ found = pz; break; }
    }
    if (found) found.names.push(name); else unzoned.push(name);
  }
  return {perZone: perZone, unzoned: unzoned,
    total: (objs || []).length};
}
function zoneObjectCountsHtml(zones, objs){
  const c = zoneObjectCounts(zones, objs);
  const lines = c.perZone.map(p =>
    p.names.length
      ? esc(p.name) + " — " + p.names.length + " object" +
        (p.names.length === 1 ? "" : "s") + ": " +
        p.names.map(n => esc(n)).join(", ")
      : esc(p.name) + " — 0 objects");
  if (c.unzoned.length)
    lines.push("Not in a zone — " + c.unzoned.length + " object" +
      (c.unzoned.length === 1 ? "" : "s") + ": " +
      c.unzoned.map(n => esc(n)).join(", "));
  lines.push("Cage objects total: " + c.total);
  return lines.join("<br>");
}
function updateZoneCountsEl(){
  const el = $("zonecounts");
  if (el) el.innerHTML = zoneObjectCountsHtml(zonesList, zoneCageObjects);
}
function buildZones(){
  const host = $("zones");
  if (!host || !zonesCanvasInfo || !zonesCanvasInfo.source) return;
  const zc = zonesCanvasInfo;
  const src = zonesPictureSrc(zc);
  // Steady picture (same fix): a rebuild must not tear
  // down the picture itself. If the wrap already shows
  // THIS picture, keep its loaded <img> element and swap
  // it into the rebuilt wrap below — no refetch, no
  // blank strip — and the marks repaint over the same
  // still. A different identity keeps the fresh <img>.
  const picId = zonesPictureId(zc);
  const oldWrap = $("zonewrap");
  const oldImg = oldWrap ? oldWrap.querySelector("img") : null;
  const keepImg = (oldImg && picId && oldImg.dataset &&
    oldImg.dataset.picid === picId) ? oldImg : null;
  const hint = (zc.source === "live" || zc.source === "manual")
    ? "Zones are drawn on a frozen frame from the live view."
    : "Zones are drawn on the newest snapshot — no live frame was available.";
  const missing = ZONE_CLASSICS.filter(
    c => !(zonesList || []).some(z => z.classic === c.classic));
  const active = (zonesList || []).find(z => z.id === zonesActiveId);
  host.innerHTML =
    '<div class="zonecontrols">' +
    '<button type="button" class="savebtn" id="zoneupdatepic">' +
    'Update picture</button>' +
    '<button type="button" class="zonemodebtn" id="zoneshiftcheck">' +
    'Check if camera moved</button>' +
    '<button type="button" class="zonemodebtn" id="zoneenlarge">' +
    (zonesDrawingEnlarged ? "Close enlarged picture" : "Enlarge picture") + '</button>' +
    '<span class="hint">' + esc(zonesPictureLabel(zc)) + '</span></div>' +
    '<div class="hint">Simple: tap a zone name, drag a rectangle on the picture, then Save zones. Advanced is tucked away below.</div>' +
    '<div class="zonecontrols"><button type="button" class="zonemodebtn" id="zonesadvancedtoggle">' +
    (zonesAdvancedShow ? "Hide advanced" : "Show advanced") + '</button></div>' +
    (zonesCameraMoved
      ? '<div class="hint"><strong>Camera moved?</strong> This new picture does not move your old zones or cage objects by itself. Your old zones and cage baselines were drawn on the old view and no longer line up. Tap a zone name, drag a new rectangle on this new picture, and Save zones — repeat for each zone. For cage objects, drag a new box first if it is now in the wrong place (re-baseline alone does not move a box), then re-baseline. ' +
        '<button type="button" class="zonemodebtn" id="zonerebaselineall">Re-baseline all cage objects</button>' +
        ' <button type="button" class="zonemodebtn" id="zonehidewarning">Hide warning</button></div>'
      : "") +
    // Camera-shift proposal banner (phase 1): dashed outlines
    // on the picture are the proposed new view; Confirm moves
    // zones AND cage boxes together, Undo restores the old
    // view. Nothing moves until Confirm is tapped.
    (cameraShift && cameraShift.proposal
      ? '<div class="hint"><strong>Camera moved — proposed new view.</strong> ' +
        'The dashed outlines on the picture are where your zones (and, ' +
        'below, your cage objects) would move to. ' +
        esc(cameraShift.message || "") + ' ' +
        '<button type="button" class="savebtn" id="zoneshiftconfirm">' +
        'Confirm moved view</button>' +
        ' <button type="button" class="zonemodebtn" id="zoneshiftdismiss">' +
        'Not right — keep old</button></div>'
      : (cameraShift && cameraShift.can_undo
        ? '<div class="hint">Last moved view kept for Undo. ' +
          '<button type="button" class="zonemodebtn" id="zoneshiftundo">' +
          'Undo last auto-move</button></div>'
        : "")) +
    '<div class="hint">' + esc(hint) + '</div>' +
    '<div class="hint">Basking, Hide and Feed are the ones the app ' +
    'tracks time in. Your other marks are labels on the picture — ' +
    'the app doesn\'t track time in them.</div>' +
    '<div class="zonechips">' + (zonesList || []).map(z =>
      '<button type="button" class="zonechipbtn' +
      (z.id === zonesActiveId && !zonesPending ? " active" : "") +
      '" data-zonechip="' + esc(z.id) + '">' +
      '<span class="dot" style="background:' + zoneColor(z) +
      '"></span>' + esc(z.name) + '</button>').join("") + '</div>' +
    '<div class="hint" id="zonecounts">' +
    zoneObjectCountsHtml(zonesList, zoneCageObjects) + '</div>' +
    '<div class="zonewrap" id="zonewrap"><img class="drawing-full" data-picid="' + esc(picId) + '" src="' + src +
    '" alt="Picture for drawing the cage zones">' +
    '<svg class="zonesvg" id="zonesvg" viewBox="0 0 100 100" ' +
    'preserveAspectRatio="none" aria-hidden="true"></svg>' +
    '<div class="zonelabels" id="zonelabels"></div>' +
    '<div class="enlarged-close"><button type="button" class="savebtn" id="zoneenlargeclose">Back — close enlarged picture</button></div></div>' +
    (zonesPending
      ? '<div class="hint">Drawing: <strong>' + esc(zonesPending.name) +
        '</strong> — ' +
        (zonesMode === "outline"
          ? "tap points around it on the picture, then Finish outline."
          : "drag a rectangle around it on the picture.") +
        ' <button type="button" class="zonemodebtn" id="zonecancelpending">' +
        'Cancel</button></div>'
      : "") +
    '<div id="zonesadvanced"' + (zonesAdvancedShow ? "" : ' style="display:none"') + '>' +
    '<div class="zonecontrols">' +
    '<span class="hint">Draw:</span>' +
    '<button type="button" class="zonemodebtn' +
    (zonesMode === "rect" ? " active" : "") +
    '" data-zonemode="rect">Rectangle</button>' +
    '<button type="button" class="zonemodebtn' +
    (zonesMode === "outline" ? " active" : "") +
    '" data-zonemode="outline">Outline</button>' +
    (active && !zonesPending
      ? '<button type="button" class="zoneremove" id="zoneremove">' +
        'Remove this zone</button>' : "") +
    '</div>' +
    // Outline-only bar (v1.12.60 fix): it renders hidden unless
    // an outline is actually being drawn in outline mode — a
    // draft left over in Rectangle mode (or no draft at all)
    // must never put Finish outline / Undo point / the outline
    // help on show next to the rectangle guidance.
    '<div class="zonedraftbar" id="zonedraftbar"' +
    (zonesMode === "outline" && zonesDraft ? "" : " hidden") + '>' +
    '<button type="button" class="askbtn" id="zonefinish">Finish outline</button>' +
    '<button type="button" class="zonemodebtn" id="zoneundo">Undo point</button>' +
    '<button type="button" class="zonemodebtn" id="zonecancel">Cancel drawing</button>' +
    '<span class="hint">Tap the first point again to close the outline.</span></div>' +
    '<div class="hint">' +
    (zonesMode === "outline"
      ? "Tap a zone name, then tap points around it on the picture. " +
        "Tap the first point again (or Finish outline) to close it."
      : "Tap a zone name, then drag a new rectangle for it on the picture.") +
    ' Repeat for each zone. Removals save right away; a newly drawn zone needs Save zones.</div>' +
    '<div class="zoneadd">' +
    '<input type="text" id="zonename" maxlength="40" ' +
    'placeholder="Name a mark — Rock, Log, Supply tub, Water dish…" ' +
    'value="' + esc(zonesNameDraft) + '">' +
    '<button type="button" class="savebtn" id="zoneadd">Add a mark</button>' +
    missing.map(c =>
      '<button type="button" class="zonemodebtn" data-addclassic="' +
      c.classic + '">Add ' + c.name + '</button>').join("") +
    '</div>' +
    '</div>' +
    '<button type="button" class="savebtn" id="zonessave">' +
    'Save zones</button>';
  if (keepImg){
    const newWrap = $("zonewrap");
    const newImg = newWrap ? newWrap.querySelector("img") : null;
    if (newImg && newImg !== keepImg)
      newWrap.replaceChild(keepImg, newImg);
  }
  paintZones();
  if (typeof noteDrawResizeHook === "function") noteDrawResizeHook();
  const zw0 = $("zonewrap");
  if (zw0 && zonesDrawingEnlarged) zw0.classList.add("drawing-enlarged");
  const advT = $("zonesadvancedtoggle");
  if (advT) advT.addEventListener("click", () => {
    zonesAdvancedShow = !zonesAdvancedShow; buildZones(); });
  const enlB = $("zoneenlarge");
  if (enlB) enlB.addEventListener("click", () => {
    zonesDrawingEnlarged = !zonesDrawingEnlarged;
    const zw = $("zonewrap");
    if (zw) zw.classList.toggle("drawing-enlarged", zonesDrawingEnlarged);
    enlB.textContent = zonesDrawingEnlarged ? "Close enlarged picture" : "Enlarge picture";
    paintZones(); });
  const enlClose = $("zoneenlargeclose");
  if (enlClose){
    enlClose.addEventListener("pointerdown", ev => ev.stopPropagation());
    enlClose.addEventListener("click", () => {
      zonesDrawingEnlarged = false;
      buildZones(); }); }
  document.querySelectorAll("[data-zonechip]").forEach(btn => {
    btn.addEventListener("click", () => {
      zonesActiveId = btn.getAttribute("data-zonechip");
      zonesPending = null; zonesDraft = null;
      buildZones();
    });
  });
  document.querySelectorAll("[data-zonemode]").forEach(btn => {
    btn.addEventListener("click", () => {
      zonesMode = btn.getAttribute("data-zonemode");
      zonesDraft = null; zonesRectDraft = null;
      buildZones();
    });
  });
  document.querySelectorAll("[data-addclassic]").forEach(btn => {
    btn.addEventListener("click", () =>
      addClassicMark(btn.getAttribute("data-addclassic")));
  });
  const nameInput = $("zonename");
  if (nameInput) nameInput.addEventListener("input", () => {
    zonesNameDraft = nameInput.value;
  });
  const addBtn = $("zoneadd");
  if (addBtn) addBtn.addEventListener("click", addCustomMark);
  const removeBtn = $("zoneremove");
  if (removeBtn) removeBtn.addEventListener("click", () => {
    if (zonesActiveId) removeZone(zonesActiveId);
  });
  const cancelPendingBtn = $("zonecancelpending");
  if (cancelPendingBtn)
    cancelPendingBtn.addEventListener("click", cancelPending);
  const finishBtn = $("zonefinish");
  if (finishBtn) finishBtn.addEventListener("click", closeOutline);
  const undoBtn = $("zoneundo");
  if (undoBtn) undoBtn.addEventListener("click", undoOutlinePoint);
  const cancelBtn = $("zonecancel");
  if (cancelBtn) cancelBtn.addEventListener("click", cancelOutline);
  const wrap = $("zonewrap");
  let dragStart = null;
  wrap.addEventListener("pointerdown", ev => {
    if (!zonesPending && !zonesActiveId){
      const msg = $("zonesmsg");
      if (msg){ msg.className = "";
        msg.textContent = "Add a mark or a zone first, then draw it."; }
      return;
    }
    ev.preventDefault();
    // A new draw starting retires the last message —
    // most visibly the "too small" error, which used to
    // outlive every later successful draw (nothing ever
    // cleared it), sitting under a correctly drawn zone
    // for the rest of the session.
    const drawMsg = $("zonesmsg");
    if (drawMsg){ drawMsg.className = ""; drawMsg.textContent = ""; }
    const p = wrapFrac(wrap, ev);
    if (zonesMode === "outline"){
      if (!zonesDraft) zonesDraft = {points: [p]};
      else if (zonesDraft.points.length >= 3 &&
               Math.hypot(p[0] - zonesDraft.points[0][0],
                          p[1] - zonesDraft.points[0][1]) < 0.035){
        // Tapping the first point again closes the outline.
        closeOutline();
        return;
      } else zonesDraft.points.push(p);
      const bar = $("zonedraftbar"); if (bar) bar.hidden = false;
      paintZones();
      return;
    }
    try { wrap.setPointerCapture(ev.pointerId); } catch (e) {}
    zonesDragging = true;
    dragStart = p;
    zonesRectDraft = [p[0], p[1], p[0], p[1]];
    paintZones();
  });
  wrap.addEventListener("pointermove", ev => {
    if (!dragStart || zonesMode !== "rect") return;
    const p = wrapFrac(wrap, ev);
    zonesRectDraft = [dragStart[0], dragStart[1], p[0], p[1]];
    paintZones();
  });
  wrap.addEventListener("pointerup", ev => {
    if (!dragStart || zonesMode !== "rect") return;
    const p = wrapFrac(wrap, ev);
    const r = normRect([dragStart[0], dragStart[1], p[0], p[1]]);
    dragStart = null; zonesDragging = false; zonesRectDraft = null;
    if (r[2] - r[0] < 0.01 || r[3] - r[1] < 0.01){
      const msg = $("zonesmsg");
      if (msg){ msg.className = "err";
        msg.textContent = "That rectangle is too small — drag a bigger one."; }
      paintZones();
      return;
    }
    commitDrawn("rect", [[r[0], r[1]], [r[2], r[3]]]);
  });
  wrap.addEventListener("pointercancel", () => {
    // An interrupted drag (system gesture, a second
    // finger, the wrap rebuilt mid-drag) used to strand
    // the drag state: zonesDragging stayed true — which
    // also freezes the tick's zones refresh — and the
    // draft rectangle stayed painted as a phantom on
    // every later repaint. Abandon it like a lift that
    // never lands: no commit, no state change, repaint
    // without the draft.
    dragStart = null; zonesDragging = false;
    zonesRectDraft = null;
    paintZones();
  });
  $("zonessave").addEventListener("click", saveZones);
  const updatePicBtn = $("zoneupdatepic");
  if (updatePicBtn)
    updatePicBtn.addEventListener("click", updateZonesPicture);
  const shiftCheckBtn = $("zoneshiftcheck");
  if (shiftCheckBtn)
    shiftCheckBtn.addEventListener("click", checkCameraShift);
  const shiftConfirmBtn = $("zoneshiftconfirm");
  if (shiftConfirmBtn)
    shiftConfirmBtn.addEventListener("click", async () => {
      await cameraShiftPost("api/camera-shift/confirm");
      zonesDirty = false; zonesKey = ""; cageKey = ""; tick();
    });
  const shiftDismissBtn = $("zoneshiftdismiss");
  if (shiftDismissBtn)
    shiftDismissBtn.addEventListener("click", async () => {
      await cameraShiftPost("api/camera-shift/dismiss");
    });
  const shiftUndoBtn = $("zoneshiftundo");
  if (shiftUndoBtn)
    shiftUndoBtn.addEventListener("click", async () => {
      await cameraShiftPost("api/camera-shift/restore");
      zonesDirty = false; zonesKey = ""; cageKey = ""; tick();
    });
  const hideWarnBtn = $("zonehidewarning");
  if (hideWarnBtn)
    hideWarnBtn.addEventListener("click", hideZonesCameraWarning);
  const rebaseAllBtn = $("zonerebaselineall");
  if (rebaseAllBtn)
    rebaseAllBtn.addEventListener("click", cageRebaselineAll);
}
function renderZones(s){
  if (zonesDragging) return;  // never rebuild mid-drag
  // Zones picture retry (v1.12.60 fix, the cage picture's
  // pattern): a Zones <img> that never loaded (complete with
  // naturalWidth 0 — its route answered 404 at build time)
  // used to stay broken for the whole session: the tick never
  // rebuilds on an unchanged key, and never at all while a
  // drawing is pending/dirty, so one failed load was the
  // broken thin strip in the owner's 2026-10-27 screenshot.
  // Retry ONLY the img src with a fresh cache-buster — no
  // rebuild, so zonesList, zonesDraft, zonesPending and
  // zonesDirty are untouched — and only while it has never
  // loaded: a loaded picture stays a still, never refreshed.
  const zwrapRetry = $("zonewrap");
  const zimgRetry = zwrapRetry ? zwrapRetry.querySelector("img") : null;
  if (zimgRetry && zimgRetry.complete && zimgRetry.naturalWidth === 0 &&
      zonesCanvasInfo && zonesCanvasInfo.source){
    zimgRetry.src = zonesPictureSrc(zonesCanvasInfo);
  }
  zoneCageObjects = Array.isArray(s.cage_objects) ? s.cage_objects : [];
  if (typeof updateZoneCountsEl === "function") updateZoneCountsEl();
  const zc = s.zones_canvas || {source: null, snapshot: null};
  const serverZones = Array.isArray(s.zones) ? s.zones : [];
  // Pinned live picture (see Update picture): the tick
  // must NEVER overwrite it with the server snapshot canvas.
  // In HTTP-JPEG mode the server canvas is always "snapshot"
  // (no live source object), which is exactly how the
  // 2026-10-26 17:56 case reverted: message said Oct 26 live,
  // tick rebuilt the drawer on the Oct 24 snapshot, and the
  // message (outside the rebuilt drawer) stayed. While pinned,
  // only a zones / camera-shift change rebuilds, and it
  // rebuilds on the SAME pinned picture, never on zc.
  if (zonesLivePinned){
    if (zonesDirty || zonesDraft || zonesPending || zonesNameDraft){
      if (!zonesCanvasInfo && zc.source){
        zonesCanvasInfo = zc; zonesLivePinned = false;
        buildZones();
      }
      return;
    }
    const pkey = zonesPinnedKey(serverZones);
    if (pkey === zonesKey) return;
    zonesKey = pkey;
    zonesList = serverZones.map(z => ({
      id: String(z.id), name: String(z.name),
      classic: z.classic || null, shape: z.shape,
      points: (z.points || []).map(p => [Number(p[0]), Number(p[1])]),
    }));
    if (!zonesList.some(z => z.id === zonesActiveId))
      zonesActiveId = zonesList.length ? zonesList[0].id : null;
    if (!zonesCanvasInfo || !zonesCanvasInfo.source){
      zonesCanvasInfo = zc; zonesLivePinned = false;
    }
    buildZones();
    return;
  }
  const key = (zc.source || "none") + "|" + (zc.snapshot || "") +
    "|" + JSON.stringify(serverZones) + "|" +
    cameraShiftKey(cameraShift);
  if (zonesDirty || zonesDraft || zonesPending || zonesNameDraft){
    // Local work in progress wins over the 3-second refresh.
    if (!zonesCanvasInfo && zc.source){
      zonesCanvasInfo = zc;
      buildZones();
    }
    return;
  }
  if (key === zonesKey) return;
  zonesKey = key;
  zonesCanvasInfo = zc;
  if (zc.source === "manual"){
    zonesLivePinned = true;
    zonesKey = zonesPinnedKey(serverZones);
  }
  zonesList = serverZones.map(z => ({
    id: String(z.id), name: String(z.name),
    classic: z.classic || null, shape: z.shape,
    points: (z.points || []).map(p => [Number(p[0]), Number(p[1])]),
  }));
  if (!zonesList.some(z => z.id === zonesActiveId))
    zonesActiveId = zonesList.length ? zonesList[0].id : null;
  if (!zc.source){
    $("zones").innerHTML =
      '<div class="sub">No picture yet — once the camera has ' +
      'taken a snapshot, you can draw the cage zones here.</div>';
    return;
  }
  buildZones();
}
// Cage objects (held feature): named things in the cage the
// owner marks on the latest frame, remembered by box + baseline
// (see app/cage_objects.py). The AI does NOT identify these —
// the name is the owner's, the identity is the drawn box, and
// "moved" means the box's picture changed and a similar patch
// was found elsewhere. "Not seen" can also mean the animal is
// standing in front of it or the light changed a lot — the hint
// says so. Drawing here never touches zones: zones keep their
// own drawer, own save, and own storage.
let cageKey = "", cageDraft = null, cageDragging = false,
  cageAdvancedShow = false, cageDrawingEnlarged = false,
  cageNameDraft = "";
function cageStatusText(o){
  return o.status === "in_place" ? "In place"
    : o.status === "moved" ? "Moved"
    : o.status === "not_seen" ? "Not seen" : "No baseline yet";
}
function cageStatusClass(o){
  return o.status === "in_place" ? "ok"
    : o.status === "moved" ? "warn"
    : o.status === "not_seen" ? "err" : "";
}
// v1.12.33 cage-flash fix: the cage section used to rebuild its whole
// host.innerHTML on every 3-second tick. Its key was
// JSON.stringify(cage_objects), and public_view() includes last_checked,
// which check_all() stamps on EVERY scan even when the status is
// unchanged — so the key changed on every tick, the cagewrap <img>
// was destroyed and recreated with a fresh frame.jpg?t= timestamp,
// it loaded blank then expanded (no reserved height), the page
// jumped, and the name input was recreated losing focus/cursor.
// The guard below only protected a drag already drawn, not typing
// a name before drawing or the state after a save cleared the draft.
// This is the root-cause fix, not a height mask or tick throttle:
// (1) the key uses ONLY fields the list actually displays — id,
// name, box, status, moved_to, has_baseline, plus the suggestion
// fields displayed — never last_checked or status_at; and
// (2) the section is built ONCE, as separate persistent containers,
// so a list/status change updates only the list/suggestion text
// in place and NEVER recreates the cagewrap img or the cagename
// input. The cage picture is therefore a stable drawing frame
// (like the Zones frozen frame), not a reloading still: it is
// created once per page load and only retried while it has never
// loaded at all (naturalWidth 0), never refreshed once it has.
function cageStableKey(objs, suggs){
  return JSON.stringify(objs.map(o => [
    o.id || "", o.name || "", o.box || [], o.status || "",
    o.moved_to || null, !!o.has_baseline])) + "|" +
    JSON.stringify((suggs || []).map(g => [
      g.object_name || "", g.suggested_name || "",
      typeof g.score === "number" ? g.score : null]));
}
// Fast remove: ids whose Remove POST is still unanswered, and
// the suggestions list last rendered (for stable keys). A tap
// removes the card at once (optimistic), and a status tick
// that lands before the POST settles must not bring the card
// back: renderCageObjects renders cageVisibleObjects() only,
// so an in-flight removal stays gone until the server's
// answer settles it — ok keeps it gone, not-ok restores it.
let cageRemovalsInFlight = {}, cageSuggsShown = [];
function cageVisibleObjects(objs){
  return (objs || []).filter(o =>
    !cageRemovalsInFlight[String((o && o.id) || "")]);
}
function cageListHtml(objs){
  return objs.length ? objs.map(o =>
    '<div class="card"><div class="name">' + esc(o.name) + '</div>' +
    '<div class="verdict ' + cageStatusClass(o) + '">' +
    esc(cageStatusText(o)) + '</div>' +
    (o.status === "moved" && o.moved_to
      ? '<div class="meta">Found somewhere else in the picture — '
        + 'check where it is now.</div>'
      : o.status === "not_seen"
      ? '<div class="meta">Not in its remembered place. It may '
        + 'have been moved, removed, or covered — check the picture.</div>'
      : o.status === "no_baseline"
      ? '<div class="meta">No picture was showing when it was '
        + 'saved — re-baseline it below.</div>' : "") +
    '<div class="zonecontrols">' +
    '<button type="button" class="zonemodebtn" data-cage-teach="' +
    esc(o.id) + '" data-cage-box="' + esc(JSON.stringify(o.box || [])) +
    '" data-cage-name="' + esc(o.name || "") +
    '">Teach this object</button>' +
    '<button type="button" class="zonemodebtn" data-cage-rebaseline="' +
    esc(o.id) + '">This is where it is now</button>' +
    '<button type="button" class="zoneremove" data-cage-remove="' +
    esc(o.id) + '">Remove</button></div></div>').join("")
    : '<div class="sub">No cage objects yet — drag a rectangle '
    + 'around something in the cage below, name it, and save it.</div>';
}
function cageSuggestionsHtml(suggs){
  return (Array.isArray(suggs) && suggs.length
    ? suggs.map(g =>
      '<div class="card"><div class="name">' + esc(g.object_name) + '</div>' +
      '<div class="meta">Suggestion only — not confirmed: may be ' +
      esc(g.suggested_name) + ' (bowl, ' +
      Math.round(g.score * 100) + '%)</div>' +
      '<div class="meta">It did not rename or move your object.</div></div>').join("")
    : '<div class="sub">No object suggestions yet — tap Check objects.</div>');
}
function bindCageListButtons(){
  document.querySelectorAll("[data-cage-teach]").forEach(btn => {
    btn.addEventListener("click", () => {
      let box = null;
      try { box = JSON.parse(btn.getAttribute("data-cage-box") || "null"); }
      catch (e) { box = null; }
      startObjectDraw({kind: "live", filename: "live"},
        box, btn.getAttribute("data-cage-name") || "");
      const spot = $("askspot");
      if (spot) spot.scrollIntoView({block: "nearest"});
    });
  });
  document.querySelectorAll("[data-cage-rebaseline]").forEach(btn => {
    btn.addEventListener("click", async () => {
      const msg = $("cageobjectsmsg");
      if (!cageDraft){
        if (msg){ msg.className = "err";
          msg.textContent = "Drag a rectangle around where it is now "
            + "first, then tap this button again."; }
        return;
      }
      const r = await fetch("api/cage-objects/rebaseline", {method: "POST",
        body: new URLSearchParams({token: FORM_TOKEN,
          id: btn.getAttribute("data-cage-rebaseline"),
          box: JSON.stringify(cageDraft)})});
      const out = await r.text().then(x => { try { return JSON.parse(x); }
        catch (e) { return {ok: false,
          message: "Server did not return JSON (HTTP " + r.status + ")."}; } });
      if (msg){ msg.className = out.ok ? "ok" : "err";
        msg.textContent = out.message || ""; }
      if (out.ok){ cageDraft = null; const b = $("cagebox");
        if (b) b.style.display = "none"; cageKey = ""; tick(); }
    });
  });
  document.querySelectorAll("[data-cage-remove]").forEach(btn => {
    btn.addEventListener("click", async () => {
      const id = btn.getAttribute("data-cage-remove");
      if (cageRemovalsInFlight[id]) return;
      cageRemovalsInFlight[id] = true;
      const msg = $("cageobjectsmsg");
      // Optimistic removal: the button shows it is working
      // and the card leaves the screen NOW, on the tap — it
      // no longer sits there while the POST and then a whole
      // extra status tick make their slow way back. The
      // server's answer is still the word: not-ok or a failed
      // request restores the card below, with the error shown.
      btn.disabled = true;
      btn.textContent = "Removing\u2026";
      const card = btn.closest ? btn.closest(".card") : null;
      const nextCard = card ? card.nextElementSibling : null;
      if (card && card.parentNode) card.parentNode.removeChild(card);
      if (msg){ msg.className = ""; msg.textContent = "Removing\u2026"; }
      let out;
      try {
        const r = await fetch("api/cage-objects/remove", {method: "POST",
          body: new URLSearchParams({token: FORM_TOKEN, id: id})});
        out = await r.text().then(x => { try { return JSON.parse(x); }
          catch (e) { return {ok: false,
            message: "Server did not return JSON (HTTP " + r.status + ")."}; } });
      } catch (e) {
        out = {ok: false, message: "Remove failed — panel connection "
          + "dropped. If the object is still in the list, try again."};
      }
      delete cageRemovalsInFlight[id];
      if (msg){ msg.className = out.ok ? "ok" : "err";
        msg.textContent = out.message || ""; }
      if (out.ok){
        // Settle from the POST's own answer: the route returns
        // the post-removal list, so the page does not wait for
        // a whole extra status fetch + full render cycle.
        if (Array.isArray(out.cage_objects)){
          const settled = cageVisibleObjects(out.cage_objects);
          const listEl = $("cagelist");
          if (listEl) listEl.innerHTML = cageListHtml(settled);
          cageKey = cageStableKey(settled, cageSuggsShown);
          bindCageListButtons();
        } else { cageKey = ""; tick(); }
      } else {
        // Honest restore: the server still has the object, so
        // its card comes back (same place when the list was
        // not rebuilt meanwhile, button live again) and a
        // tick reconciles the list with fresh status.
        if (card){
          btn.disabled = false;
          btn.textContent = "Remove";
          const listEl = $("cagelist");
          if (listEl && !card.parentNode){
            let already = false;
            listEl.querySelectorAll("[data-cage-remove]").forEach(b => {
              if (b.getAttribute("data-cage-remove") === id) already = true;
            });
            if (!already){
              if (nextCard && nextCard.parentNode === listEl)
                listEl.insertBefore(card, nextCard);
              else listEl.appendChild(card);
            }
          }
        }
        cageKey = ""; tick();
      }
    });
  });
}
async function cageRebaselineAll(){
  const msg = $("cageobjectsmsg");
  if (msg){ msg.className = ""; msg.textContent = "Re-baselining…"; }
  try {
    const res = await cagePost("api/cage-objects/rebaseline-all",
      () => new URLSearchParams({token: FORM_TOKEN}));
    const out = res.out;
    if (msg){ msg.className = out.ok ? "ok" : "err";
      msg.textContent = (out.message || (out.ok ? "Done." : "Failed.")); }
    if (out.ok){ cageKey = ""; tick(); }
  } catch (e) {
    if (msg){ msg.className = "err";
      msg.textContent = "Re-baseline failed — panel connection dropped. Nothing was changed; try again."; }
  }
}
// The scan-frame time the cage picture on show was taken from,
// or null until the cage section is first built. See the note
// on updateCagePicture: never updated by a tick.
let cagePicFrameAt = null;
let cagePicSource = "frame";  // picture on show: frame.jpg at load, liveframe.jpg after a live update
async function updateCagePicture(){
  const msg = $("cageobjectsmsg");
  if (msg){ msg.className = ""; msg.textContent = "Updating picture…"; }
  const wrap = $("cagewrap");
  const img = wrap ? wrap.querySelector("img") : null;
  const notMoved = " Your cage objects have NOT moved — drag a new box first if one is now in the wrong place, then re-baseline.";
  // 1. Fresh live grab first: prove liveframe.jpg serves right
  // now (cache: no-store, so a cached old frame cannot pass).
  // A served live frame IS the current camera view, even if
  // the scan frame has not caught up with a moved camera.
  try {
    const pr = await fetch("liveframe.jpg", {cache: "no-store"});
    if (pr.ok){
      if (img) img.src = "liveframe.jpg?t=" + Date.now();
      cagePicSource = "live";
      let cageNote = "";
      if (typeof noteNewPicture === "function"){
        try { const n = await noteNewPicture("live"); if (n) cageNote = " " + n; }
        catch (e) { cageNote = ""; }
      }
      if (msg){ msg.className = "ok";
        msg.textContent = "Cage picture updated — a new still from the live view just now." + cageNote + notMoved; }
      // Camera-shift trigger (phase 1): same as the Zones picture tap.
      if (typeof checkCameraShift === "function") checkCameraShift();
      return;
    }
  } catch (e) { /* no live frame: fall through to the scan check */ }
  // 2. No live frame: scan frame only if it actually changed.
  let s = null;
  try {
    const r = await fetch("api/status", {cache: "no-store"});
    if (r.ok) s = await r.json();
  } catch (e) { s = null; }
  if (!s || !s.has_frame){
    if (msg){ msg.className = "err";
      msg.textContent = "No live frame right now — the cage picture has not changed. Try Update picture again in a bit."; }
    return;
  }
  // Never regress a live still back to the scan frame: the live
  // picture on show has no scan time to compare against, so a
  // scan frame_at "change" would not prove the scan picture
  // differs from the live picture — it could be the old view.
  if (cagePicSource === "live"){
    if (msg){ msg.className = "err";
      msg.textContent = "Cage picture has not changed — no live frame right now, and the picture on show is still the live still from just now. Try Update picture again in a bit."; }
    return;
  }
  // cagePicFrameAt null = no picture was on show yet (page loaded
  // before any scan frame), so a scan frame now IS a change.
  if (s.frame_at && (!cagePicFrameAt || s.frame_at !== cagePicFrameAt)){
    if (img) img.src = "frame.jpg?t=" + Date.now();
    cagePicFrameAt = s.frame_at;
    cagePicSource = "frame";
    let cageNoteScan = "";
    if (typeof noteNewPicture === "function"){
      try { const n = await noteNewPicture(s.frame_at); if (n) cageNoteScan = " " + n; }
      catch (e) { cageNoteScan = ""; }
    }
    if (msg){ msg.className = "ok";
      msg.textContent = "Cage picture updated — a new still from the scan frame (" + s.frame_at + ")." + cageNoteScan + notMoved; }
    if (typeof checkCameraShift === "function") checkCameraShift();
    return;
  }
  if (msg){ msg.className = "err";
    msg.textContent = "Cage picture has not changed — no live frame right now, and the scan frame is still from " + (cagePicFrameAt || "the picture on show") + ". Try Update picture again in a bit."; }
}
// Camera-shift proposal boxes on the cage picture (phase 1):
// dashed white outlines, updated in place — never recreating
// the cagewrap <img> or the name input (1.12.33 flash fix).
// Built with DOM calls only: the cage-picture update test
// pins that this slice never rebuilds DOM with HTML strings.
// #cagebox geometry (enlarged-view fix, v1.12.64): the
// drawn cage rectangle is positioned in % of the wrap —
// convert a fraction rect through the picture's content
// box so the % lands on the picture even when the wrap
// is the letterboxed enlarged view. Identical to the
// plain fraction % whenever the picture fills the wrap.
function cageBoxCss(wrap, r){
  const cb = (typeof imgContentBox === "function")
    ? imgContentBox(wrap) : null;
  if (!cb) return {left: (r[0] * 100) + "%", top: (r[1] * 100) + "%",
    width: ((r[2] - r[0]) * 100) + "%",
    height: ((r[3] - r[1]) * 100) + "%"};
  const ww = wrap.clientWidth, wh = wrap.clientHeight;
  return {
    left: ((cb.left + r[0] * cb.width) / ww * 100) + "%",
    top: ((cb.top + r[1] * cb.height) / wh * 100) + "%",
    width: ((r[2] - r[0]) * cb.width / ww * 100) + "%",
    height: ((r[3] - r[1]) * cb.height / wh * 100) + "%"};
}
// Reposition the settled cage draft box (used when the
// enlarged view opens/closes under an existing draft).
function paintCageBox(wrap){
  const b = $("cagebox");
  if (!b || !wrap || typeof cageDraft === "undefined" || !cageDraft) return;
  const css = cageBoxCss(wrap, cageDraft);
  b.style.left = css.left; b.style.top = css.top;
  b.style.width = css.width; b.style.height = css.height;
}
function paintCageProposal(){
  const wrap = $("cagewrap");
  if (!wrap) return;
  // Slice-safe (older JS-extraction tests run this function
  // with stub DOMs): no createElement, no overlay at all.
  if (typeof document === "undefined" ||
      typeof document.createElement !== "function") return;
  // cameraShift is declared with the Zones globals; a slice
  // that extracts only the cage section must not throw on it.
  const cs = (typeof cameraShift !== "undefined") ? cameraShift : null;
  let ov = $("cageproposal");
  if (!ov){
    ov = document.createElement("div");
    ov.id = "cageproposal";
    ov.style.cssText = "position:absolute;inset:0;pointer-events:none;";
    wrap.appendChild(ov);
  }
  // Enlarged-view fix (v1.12.64): same letterbox as the
  // Zones drawer — pin the proposal layer onto the
  // picture's real rectangle (a no-op when the picture
  // fills the wrap, every non-enlarged state).
  if (typeof fitOverlayToPicture === "function")
    fitOverlayToPicture(wrap, ov);
  while (ov.firstChild) ov.removeChild(ov.firstChild);
  const prop = cs && cs.proposal;
  const om = (typeof objectMove !== "undefined") ? objectMove : null;
  const omProps = (om && Array.isArray(om.proposals)) ? om.proposals : [];
  omProps.forEach(b => {
    const d = document.createElement("div");
    d.style.cssText = "position:absolute;border:2px dashed #ffd23f;" +
      "border-radius:8px;left:" + (b.box[0] * 100) + "%;top:" +
      (b.box[1] * 100) + "%;width:" + ((b.box[2] - b.box[0]) * 100) +
      "%;height:" + ((b.box[3] - b.box[1]) * 100) + "%;";
    const s = document.createElement("span");
    s.style.cssText = "position:absolute;top:2px;left:4px;" +
      "background:#ffd23f;color:#08130c;font-size:11px;" +
      "font-weight:700;padding:1px 6px;border-radius:999px;" +
      "white-space:nowrap;";
    s.textContent = b.name + " — may have moved here";
    d.appendChild(s);
    ov.appendChild(d);
  });
  if ((!prop || !Array.isArray(prop.boxes)) && !omProps.length) return;
  if (!prop || !Array.isArray(prop.boxes)) return;
  prop.boxes.forEach(b => {
    const d = document.createElement("div");
    d.style.cssText = "position:absolute;border:2px dashed #ffffff;" +
      "border-radius:8px;left:" + (b.box[0] * 100) + "%;top:" +
      (b.box[1] * 100) + "%;width:" + ((b.box[2] - b.box[0]) * 100) +
      "%;height:" + ((b.box[3] - b.box[1]) * 100) + "%;";
    const s = document.createElement("span");
    s.style.cssText = "position:absolute;top:2px;left:4px;" +
      "background:#ffffff;color:#08130c;font-size:11px;" +
      "font-weight:700;padding:1px 6px;border-radius:999px;" +
      "white-space:nowrap;";
    s.textContent = b.name + (b.flagged ? " (mostly off picture)" : "");
    d.appendChild(s);
    ov.appendChild(d);
  });
}
function renderCageObjects(s){
  if (cagePicFrameAt === null && s && s.frame_at)
    cagePicFrameAt = s.frame_at;
  const host = $("cageobjects");
  if (!host) return;
  renderObjectMoveProposals();
  if (cageDraft || cageDragging) return;  // never yank a drag
  const objs = cageVisibleObjects(
    Array.isArray(s.cage_objects) ? s.cage_objects : []);
  const suggs = Array.isArray(s.object_suggestions) ? s.object_suggestions : [];
  cageSuggsShown = suggs;
  if (!host.dataset.built){
    host.dataset.built = "1"; cageKey = "";
    host.innerHTML =
      '<div id="cagependinghint"></div>' +
      '<div class="hint">Cage objects remember where things are, so '
      + 'the app can tell you when one moved. This only works because '
      + 'the camera stays in one fixed place. The AI does not recognise '
      + 'these objects by name — you name them, and the app watches '
      + 'the place you drew. A big light change can also read as moved; '
      + 're-baseline after you move something on purpose.</div>' +
      '<div id="cagelist"></div>' +
      '<div id="objectmoveproposals"></div>' +
      '<div class="hint">Simple: drag a box on the picture, name it, then Save object. Advanced is tucked away below.</div>' +
      '<div class="zoneadd"><button type="button" class="zonemodebtn" id="cageadvancedtoggle">Show advanced</button>' +
      '<button type="button" class="zonemodebtn" id="cageenlarge">Enlarge picture</button></div>' +
      '<div id="cageadvanced" style="display:none">' +
      '<div class="hint">Object check (suggestion only): tap Check '
      + 'objects and the app runs a small bowl detector once on '
      + 'this picture. It can only suggest dishes (bowl) — rocks, '
      + 'basket, branch and cinder blocks have no AI class here and '
      + 'stay drawn-baseline only. A suggestion never renames or '
      + 'moves your object, and bowl detection is unproven on a '
      + 'real cage frame until you test it here.</div>' +
      '<div id="objectsuggestions"></div>' +
      '<div class="zoneadd"><button type="button" class="savebtn" '
      + 'id="objectcheck">Check objects</button>'
      + '<span class="sub" id="objectsuggestmsg"></span></div></div>'
      + '<div class="zoneadd"><button type="button" class="savebtn" '
      + 'id="cageupdatepic">Update picture</button>'
      + '<button type="button" class="zonemodebtn" '
      + 'id="cagerebaselineall">Re-baseline all cage objects</button></div>' +
      '<div class="zonewrap" id="cagewrap"><img class="drawing-full" src="frame.jpg?t=' +
      Date.now() + '" alt="Latest frame for marking cage objects">' +
      '<div class="zonebox" id="cagebox" style="display:none"></div>' +
      '<div class="enlarged-close"><button type="button" class="savebtn" id="cageenlargeclose">Back — close enlarged picture</button></div></div>' +
      '<div class="hint">Drag a rectangle around an object on the '
      + 'picture, then name it and save it.</div>' +
      '<div class="zoneadd"><input type="text" id="cagename" maxlength="60" '
      + 'placeholder="Name it — Water bowl, Hide, Branch…" value="'
      + esc(cageNameDraft) + '">'
      + '<button type="button" class="savebtn" id="cagesave">Save object</button>'
      + '<button type="button" class="zonemodebtn" id="cagecancel">Cancel</button></div>';
    const cageAdvT = $("cageadvancedtoggle");
    if (cageAdvT) cageAdvT.addEventListener("click", () => {
      cageAdvancedShow = !cageAdvancedShow;
      const adv = $("cageadvanced");
      if (adv) adv.style.display = cageAdvancedShow ? "" : "none";
      cageAdvT.textContent = cageAdvancedShow ? "Hide advanced" : "Show advanced"; });
    const cageEnlB = $("cageenlarge");
    if (cageEnlB) cageEnlB.addEventListener("click", () => {
      cageDrawingEnlarged = !cageDrawingEnlarged;
      const cw = $("cagewrap");
      if (cw) cw.classList.toggle("drawing-enlarged", cageDrawingEnlarged);
      cageEnlB.textContent = cageDrawingEnlarged ? "Close enlarged picture" : "Enlarge picture";
      paintCageProposal();
      if (typeof paintCageBox === "function") paintCageBox($("cagewrap")); });
    const cageEnlClose = $("cageenlargeclose");
    if (cageEnlClose){
      cageEnlClose.addEventListener("pointerdown", ev => ev.stopPropagation());
      cageEnlClose.addEventListener("click", () => {
        cageDrawingEnlarged = false;
        const cw2 = $("cagewrap");
        if (cw2) cw2.classList.remove("drawing-enlarged");
        cageEnlB.textContent = "Enlarge picture";
        paintCageProposal();
        if (typeof paintCageBox === "function") paintCageBox($("cagewrap")); }); }
    const checkBtn = $("objectcheck");
    if (checkBtn) checkBtn.addEventListener("click", async () => {
      const msg = $("objectsuggestmsg");
      if (msg){ msg.className = ""; msg.textContent = "Checking…"; }
      try {
        const r = await fetch("api/object-suggest/check", {method: "POST",
          body: new URLSearchParams({token: FORM_TOKEN})});
        const out = await r.text().then(x => { try { return JSON.parse(x); }
          catch (e) { return {ok: false,
            message: "Check failed: server did not return JSON (HTTP " + r.status + ")."}; } });
        if (msg){ msg.className = out.ok ? "ok" : "err";
          msg.textContent = out.message || ""; }
        if (out.ok){ cageKey = ""; tick(); }
      } catch (e) {
        if (msg){ msg.className = "err";
          msg.textContent = "Check failed — try again."; }
      }
    });
    // Manual cage picture update (fix, after 1.12.36): the 1.12.36
    // version only checked api/status has_frame (a scan frame
    // exists, not a new one), then set img.src = frame.jpg?t=now
    // and always printed "Cage picture updated" — even when
    // frame.jpg was the same stale scan frame. frame.jpg is
    // PanelState._frame, updated only on a worker scan cycle;
    // liveframe.jpg is the live view's newest frame at tap time
    // (Live tab uses it, and it works after a camera move).
    // So: try a fresh live grab FIRST, prove it serves, and
    // only then swap and claim success. Fall back to the scan
    // frame ONLY if its frame_at actually changed since the
    // picture on show; otherwise say plainly the picture has
    // not changed. The built-once section, the name input, and
    // any draft are never rebuilt or cleared by this tap: only
    // the cage <img> src and the message change, exactly as
    // the 1.12.33 flash fix requires. cagePicFrameAt is set
    // ONCE at first cage build and on a successful update —
    // never on a tick, or the "changed" check would always
    // pass because the tick advances frame_at while the
    // picture stays put.
    const cagePicBtn = $("cageupdatepic");
    if (cagePicBtn)
      cagePicBtn.addEventListener("click", updateCagePicture);
    const cageRebaseAllBtn = $("cagerebaselineall");
    if (cageRebaseAllBtn)
      cageRebaseAllBtn.addEventListener("click", cageRebaselineAll);
    const nameInput = $("cagename");
    if (nameInput) nameInput.addEventListener("input", () => {
      cageNameDraft = nameInput.value;
    });
    const saveBtn = $("cagesave");
    if (saveBtn) saveBtn.addEventListener("click", saveCageObject);
    const cancelBtn = $("cagecancel");
    if (cancelBtn) cancelBtn.addEventListener("click", () => {
      cageDraft = null; const b = $("cagebox");
      if (b) b.style.display = "none"; cageKey = "";
      // Stale-message fix (v1.12.38): a cancelled drag must not
      // leave an old "too small" error on show either.
      const cm = $("cageobjectsmsg");
      if (cm){ cm.className = ""; cm.textContent = ""; }
    });
    const wrap = $("cagewrap");
    if (wrap){
      let dragStart = null;
      wrap.addEventListener("pointerdown", ev => {
        ev.preventDefault();
        // Stale-message fix (v1.12.38): a new drag invalidates
        // any verdict from a previous drag, so a first too-small
        // tap cannot stay on show while a second drag succeeds.
        const dm = $("cageobjectsmsg");
        if (dm){ dm.className = ""; dm.textContent = ""; }
        dragStart = wrapFrac(wrap, ev);
        cageDragging = true;
        const b = $("cagebox");
        if (b){ b.style.display = "block";
          const css = (typeof cageBoxCss === "function")
            ? cageBoxCss(wrap,
                [dragStart[0], dragStart[1], dragStart[0], dragStart[1]])
            : {left: (dragStart[0] * 100) + "%",
               top: (dragStart[1] * 100) + "%",
               width: "0%", height: "0%"};
          b.style.left = css.left; b.style.top = css.top;
          b.style.width = css.width; b.style.height = css.height; }
        try { wrap.setPointerCapture(ev.pointerId); } catch (e) {}
      });
      wrap.addEventListener("pointermove", ev => {
        if (!dragStart) return;
        const p = wrapFrac(wrap, ev);
        const r = normRect([dragStart[0], dragStart[1], p[0], p[1]]);
        const b = $("cagebox");
        if (b){ const css = (typeof cageBoxCss === "function")
            ? cageBoxCss(wrap, r)
            : {left: (r[0] * 100) + "%", top: (r[1] * 100) + "%",
               width: ((r[2] - r[0]) * 100) + "%",
               height: ((r[3] - r[1]) * 100) + "%"};
          b.style.left = css.left; b.style.top = css.top;
          b.style.width = css.width; b.style.height = css.height; }
      });
      wrap.addEventListener("pointerup", ev => {
        if (!dragStart) return;
        const p = wrapFrac(wrap, ev);
        const r = normRect([dragStart[0], dragStart[1], p[0], p[1]]);
        dragStart = null; cageDragging = false;
        const msg = $("cageobjectsmsg");
        if (r[2] - r[0] < 0.01 || r[3] - r[1] < 0.01){
          if (msg){ msg.className = "err";
            msg.textContent = "That rectangle is too small — drag a bigger one."; }
          const b = $("cagebox"); if (b) b.style.display = "none";
          return;
        }
        cageDraft = r;
        // Stale-message fix (v1.12.38): before this, the success
        // path never touched cageobjectsmsg, so a first too-small
        // drag left its error on show even after a second, large,
        // valid drag (owner screenshot 2026-10-26 13:52: large
        // Rock rectangle drawn, name typed, yet "too small"
        // still showing). A valid draft must not look like a
        // failure: say it is ready to save. Save itself was not
        // blocked by the stale text — saveCageObject overwrites
        // the message with "Saving…" and server validate_box
        // uses the same 0.01 threshold, which a large drag
        // passes — but the owner had no way to know that.
        if (msg){ msg.className = "ok";
          msg.textContent = "Rectangle ready — name it and tap Save object."; }
      });
    }
  }
  // Zones-pending hint: its own small container only, never the
  // picture or the input. It changes when zonesPending changes,
  // which previously rebuilt the whole cage section too.
  const hintEl = $("cagependinghint");
  if (hintEl){
    const zonesPendingName = (typeof zonesPending !== "undefined" && zonesPending)
      ? zonesPending.name : "";
    hintEl.innerHTML = zonesPendingName
      ? '<div class="hint">Note: you also have a Zones mark pending named "'
        + esc(zonesPendingName) + '" above — that is separate from cage '
        + 'objects. Save zones or Cancel it there, so you do not end up '
        + 'with two "' + esc(zonesPendingName) + '"s.</div>'
      : "";
  }
  // Draft cleared (save/cancel/rebaseline): hide the drawn box.
  // A live drag never reaches here — render returns early above.
  const boxEl = $("cagebox");
  if (boxEl && !cageDraft) boxEl.style.display = "none";
  // Name input: sync only when the user is not typing in it, so
  // a save/cancel clearing cageNameDraft clears the box, while a
  // tick never steals focus, cursor, or typed text.
  const nameEl = $("cagename");
  if (nameEl && document.activeElement !== nameEl && nameEl.value !== cageNameDraft)
    nameEl.value = cageNameDraft;
  // Picture retry, only while it has never loaded: a failed first
  // frame (no frame yet at page load) retries on the next tick,
  // exactly as before. A loaded picture is never refreshed here.
  const wrapEl = $("cagewrap");
  const imgEl = wrapEl ? wrapEl.querySelector("img") : null;
  if (imgEl && imgEl.complete && imgEl.naturalWidth === 0)
    imgEl.src = "frame.jpg?t=" + Date.now();
  // Camera-shift dashed boxes: update even when the object
  // list key is unchanged (a proposal is not a list change).
  paintCageProposal();
  if (typeof noteDrawResizeHook === "function") noteDrawResizeHook();
  // Stable-key list/suggestion update only. A last_checked or
  // status_at change alone leaves cageKey unchanged, so this
  // block — and every DOM node it touches — is skipped.
  const key = cageStableKey(objs, suggs);
  if (key === cageKey) return;
  cageKey = key;
  const listEl = $("cagelist");
  if (listEl) listEl.innerHTML = cageListHtml(objs);
  const suggEl = $("objectsuggestions");
  if (suggEl) suggEl.innerHTML = cageSuggestionsHtml(suggs);
  bindCageListButtons();
}
function renderObjectMoveProposals(){
  const el = $("objectmoveproposals");
  if (!el) return;
  if (typeof document === "undefined" ||
      typeof document.createElement !== "function") return;
  while (el.firstChild) el.removeChild(el.firstChild);
  const om = (typeof objectMove !== "undefined") ? objectMove : null;
  const props = (om && Array.isArray(om.proposals)) ? om.proposals : [];
  const msgs = (om && om.messages) ? om.messages : {};
  props.forEach(p => {
    const d = document.createElement("div");
    d.className = "hint";
    const s = document.createElement("strong");
    s.textContent = p.name + " may have moved here";
    d.appendChild(s);
    d.appendChild(document.createTextNode(" (dashed yellow box). "));
    const ok = document.createElement("button");
    ok.type = "button"; ok.className = "savebtn";
    ok.setAttribute("data-object-move-confirm", p.id);
    ok.textContent = "Confirm moved box";
    ok.addEventListener("click", async () => {
      await objectMovePost("api/object-move/confirm",
        ok.getAttribute("data-object-move-confirm"));
    });
    d.appendChild(ok);
    d.appendChild(document.createTextNode(" "));
    const no = document.createElement("button");
    no.type = "button"; no.className = "zonemodebtn";
    no.setAttribute("data-object-move-dismiss", p.id);
    no.textContent = "Not right";
    no.addEventListener("click", async () => {
      await objectMovePost("api/object-move/dismiss",
        no.getAttribute("data-object-move-dismiss"));
    });
    d.appendChild(no);
    el.appendChild(d);
  });
  const autos = (om && Array.isArray(om.auto_moved)) ? om.auto_moved : [];
  autos.forEach(a => {
    const d = document.createElement("div");
    d.className = "hint";
    const s = document.createElement("strong");
    s.textContent = a.name + " — AI moved this box itself";
    d.appendChild(s);
    d.appendChild(document.createTextNode(" to its new place and re-baselined it. "));
    const u = document.createElement("button");
    u.type = "button"; u.className = "zonemodebtn";
    u.setAttribute("data-object-move-revert-auto", a.id);
    u.textContent = "Undo AI move";
    u.addEventListener("click", async () => {
      await objectMovePost("api/object-move/revert-auto",
        u.getAttribute("data-object-move-revert-auto"));
    });
    d.appendChild(u);
    el.appendChild(d);
  });
  Object.keys(msgs).forEach(id => {
    if (props.some(p => String(p.id) === String(id))) return;
    const d = document.createElement("div");
    d.className = "sub";
    d.textContent = msgs[id];
    el.appendChild(d);
  });
}
async function objectMovePost(path, objId){
  const msg = $("cageobjectsmsg");
  if (msg){ msg.className = ""; msg.textContent = "Checking…"; }
  try {
    const r = await fetch(path, {method: "POST",
      body: new URLSearchParams({token: FORM_TOKEN, id: objId})});
    const out = await r.json();
    if (msg){ msg.className = out.ok ? "ok" : "err";
      msg.textContent = out.message || ""; }
  } catch (e) {
    if (msg){ msg.className = "err";
      msg.textContent = "The panel did not answer — nothing was moved."; }
  }
  tick();
}



// Cage POST helper (v1.12.31 fix): relative paths only (see Ingress note
// above), JSON-safe parsing, and one token-stale retry. A non-JSON reply
// or a dropped connection used to land in a generic catch that hid the
// real reason and hid a save that had actually succeeded server-side.
async function cagePost(path, makeParams){
  let r;
  try {
    r = await fetch(path, {method: "POST", body: makeParams()});
  } catch (e) {
    const err = new Error("network"); err.kind = "network"; throw err;
  }
  const text = await r.text();
  let out;
  try { out = JSON.parse(text); }
  catch (e) {
    const err = new Error("nonjson"); err.kind = "nonjson";
    err.status = r.status; throw err;
  }
  const tokenBad = r.status === 403
    || (out && out.message && String(out.message).indexOf("invalid form token") >= 0);
  if (tokenBad) {
    // Token stale after a restart/update: refresh it from status once,
    // then retry once with the new token (same pattern as recoverSave).
    try {
      const sr = await fetch("api/status", {cache: "no-store"});
      if (sr.ok){ const s = await sr.json();
        if (s.form_token) FORM_TOKEN = s.form_token; }
    } catch (e) { /* fall through to the token error below */ }
    try {
      r = await fetch(path, {method: "POST", body: makeParams()});
      const text2 = await r.text();
      out = JSON.parse(text2);
      return {status: r.status, out: out};
    } catch (e) {
      return {status: r.status, out: out};
    }
  }
  return {status: r.status, out: out};
}
async function refreshCageList(){
  // tick() swallows errors, so a saved object could stay hidden.
  // This returns the status (or null) so the caller can check it.
  try {
    const r = await fetch("api/status", {cache: "no-store"});
    if (!r.ok) return null;
    const s = await r.json(); render(s); return s;
  } catch (e) { return null; }
}
// Better way (v1.12.31 refinement): same recover pattern settings and Zones
// saves already use in recoverSave() — poll api/status, refresh the
// token, and check whether the object landed, instead of stopping at
// the first lost reply. Polling runs up to 24 s only while the panel
// itself is unreachable (restart / Ingress down, like recoverSave);
// once the panel answers and the object is not there, retry once
// with the refreshed token and then report the real reason fast.
async function recoverCageSave(name, msg, origErr){
  if (msg){ msg.className = "";
    msg.textContent = "Save reply was lost — checking if it landed…"; }
  let retried = false;
  for (let i = 0; i < 24; i++){
    if (i > 0) await sleepMs(1000);
    let s;
    try {
      const r = await fetch("api/status", {cache: "no-store"});
      if (!r.ok) continue;
      s = await r.json();
      if (s.form_token) FORM_TOKEN = s.form_token;
    } catch (e) { continue; }  // panel unreachable: keep polling
    const found = Array.isArray(s.cage_objects)
      && s.cage_objects.some(o => String(o.name).toLowerCase() === name.trim().toLowerCase());
    if (found){
      render(s); cageDraft = null; cageNameDraft = ""; cageKey = "";
      if (msg){ msg.className = "ok";
        msg.textContent = "Saved — \"" + name.trim() + "\" is in the list now "
          + "(the first reply was lost, so it looked failed)."; }
      return true;
    }
    if (!retried){
      retried = true;
      try {
        const res = await cagePost("api/cage-objects/save", () =>
          new URLSearchParams({token: FORM_TOKEN, name: name,
            box: JSON.stringify(cageDraft)}));
        if (res.out.ok){
          cageDraft = null; cageNameDraft = ""; cageKey = ""; await refreshCageList();
          if (msg){ msg.className = "ok";
            msg.textContent = res.out.message || "Saved."; }
          return true;
        }
        if (msg){ msg.className = "err";
          msg.textContent = res.out.message || "Save failed."; }
        return false;
      } catch (e2) {
        if (msg){ msg.className = "err";
          if (e2 && e2.kind === "network")
            msg.textContent = "Save failed: panel connection dropped "
              + "(Ingress reset / network). Reload the page, check the list, "
              + "then try again — the rectangle is still drawn.";
          else if (e2 && e2.kind === "nonjson")
            msg.textContent = "Save failed: server did not return JSON "
              + "(HTTP " + (e2.status || "?") + " — panel connection, not a "
              + "saved object). Reload the page, check the list, then try again.";
          else
            msg.textContent = "Save failed — check the panel and try again."; }
        return false;
      }
    }
    // Panel answered, object not there, retry already done: polling
    // further cannot help; fall through to the original reason below.
    break;
  }
  if (msg){ msg.className = "err";
    if (origErr && origErr.kind === "network")
      msg.textContent = "Save failed: panel connection dropped "
        + "(Ingress reset / network). Reload the page, check the list, "
        + "then try again — the rectangle is still drawn.";
    else if (origErr && origErr.kind === "nonjson")
      msg.textContent = "Save failed: server did not return JSON "
        + "(HTTP " + (origErr.status || "?") + " — panel connection, not a "
        + "saved object). Reload the page, check the list, then try again.";
    else
      msg.textContent = "Save failed — check the panel and try again."; }
  return false;
}
async function saveCageObject(){
  const msg = $("cageobjectsmsg");
  if (!cageDraft){
    if (msg){ msg.className = "err";
      msg.textContent = "Drag a rectangle around the object first."; }
    return;
  }
  const name = ($("cagename") || {}).value || cageNameDraft || "";
  if (!name.trim()){
    if (msg){ msg.className = "err";
      msg.textContent = "Give the object a name first."; }
    return;
  }
  if (msg){ msg.className = ""; msg.textContent = "Saving…"; }
  try {
    const res = await cagePost("api/cage-objects/save", () =>
      new URLSearchParams({token: FORM_TOKEN, name: name,
        box: JSON.stringify(cageDraft)}));
    const out = res.out;
    if (msg){ msg.className = out.ok ? "ok" : "err";
      msg.textContent = out.message || (out.ok ? "Saved." : "Save failed."); }
    if (out.ok){ cageDraft = null; cageNameDraft = ""; cageKey = ""; await refreshCageList(); }
  } catch (e) {
    // Better way: recover, like recoverSave() for settings and Zones —
    // poll status, refresh token, check the list, retry once.
    await recoverCageSave(name, msg, e);
    // cageDraft is deliberately kept on failure: the rectangle
    // stays drawn so the owner does not have to re-draw it to retry.
  }
}
async function saveZones(){
  const msg = $("zonesmsg");
  if (msg){ msg.className = ""; msg.textContent = "Saving…"; }
  const clean = (zonesList || []).map(z => ({
    id: z.id, name: z.name, classic: z.classic || null,
    shape: z.shape,
    points: z.points.map(p => [Number(p[0].toFixed(4)),
                                Number(p[1].toFixed(4))]),
  }));
  // Refresh the token immediately before saving (no render, so
  // zonesList, zonesDraft, zonesPending are untouched), then retry
  // once on a stale token below — a page left open across a
  // restart/update must not die with "invalid form token" when a
  // fresh token is one status fetch away.
  await refreshFormToken();
  const makeParams = () => new URLSearchParams({token: FORM_TOKEN,
    _form: "zones", zones_json: JSON.stringify(clean)});
  const params = {token: FORM_TOKEN, _form: "zones",
                  zones_json: JSON.stringify(clean)};
  try {
    const res = await postWithTokenRetry("settings", makeParams);
    const out = res.out;
    if (msg){
      msg.className = out.ok ? "ok" : "err";
      msg.textContent = out.message ||
        (out.ok ? "Saved." : "Save failed.");
    }
    if (out.ok){ zonesDirty = false; zonesKey = ""; tick(); }
  } catch (e) {
    // Same v1.5.5 rule as the two form saves: no raw exception
    // text — poll status and verify the zones landed.
    await recoverSave(msg, Object.entries(params));
    if (msg && msg.className === "ok") zonesDirty = false;
  }
}
async function tick(){
  try {
    const r = await fetch("api/status", {cache: "no-store"});
    if (r.ok) render(await r.json());
  } catch (e) { /* next tick retries */ }
}
// Teach is for inspecting a still and deciding what to label.  It need not
// redraw at the faster dashboard cadence; five seconds also matches the
// HTTP-JPEG default, so a Teach review cannot be interrupted by several
// redundant status renders between successive pictures.
function restartStatusTicker(){
  if (statusTicker) clearInterval(statusTicker);
  statusTicker = setInterval(tick, activeTab === "teach" ? 5000 : 3000);
}
tick();
// Tabs (v1.12.2): the bar's buttons switch sections —
// plain show/hide, no navigation, no page reload.
document.querySelectorAll("[data-tab]").forEach(function(btn){
  btn.addEventListener("click", function(){
    showTab(btn.getAttribute("data-tab"));
  });
});
const checkNowBtn = $("checknow");
if (checkNowBtn) checkNowBtn.addEventListener("click", async () => {
  const msg = $("checknowmsg");
  if (msg){ msg.className = ""; msg.textContent = "Checking now\u2026"; }
  try {
    const res = await postWithTokenRetry("api/check-now", () => new URLSearchParams({token: FORM_TOKEN}));
    const out = res.out;
    if (msg){ msg.className = out.ok ? (out.found ? "ok" : "") : "err";
      msg.textContent = (out.message || "") + ((out.reason && !(out.message || "").includes("(reason:")) ? " (reason: " + out.reason + ")" : ""); }
  } catch (e) {
    if (msg){ msg.className = "err";
      msg.textContent = "The panel did not answer — nothing was registered."; }
  }
  tick();
});
// Sign in to Kaggle (Learn on its own): the login section lives
// in the Teach tab. Status is loaded on page load and after
// every learn action — not on the 3-second tick, so a test or
// sign-in is never re-run by a refresh. All three POSTs carry
// the current form token, like Settings. The key field is never
// filled from status (status carries token_set only), and the
// key is never shown back. Test login posts what is typed;
// sign-in saves it; log out wipes it. A sign-in or log out
// restarts the app to apply, like a Settings save.
async function loadLearn(){
  const statusEl = $("learn-login-status");
  const textEl = $("learn-status-text");
  if (!statusEl) return;
  try {
    const r = await fetch("api/learn/status", {cache: "no-store"});
    if (!r.ok) return;
    const s = await r.json();
    if (s.token_set && s.username){
      statusEl.innerHTML = "Logged in as <strong>" + esc(s.username) + "</strong>.";
    } else {
      statusEl.innerHTML = '<span class="sub">Not signed in to Kaggle.</span>';
    }
    const tg = $("learn-enabled-toggle");
    if (tg) tg.checked = !!s.enabled;
    if (textEl){
      // Cycle states (v1.12.9) outrank the generic on/off line:
      // the owner needs to see where a cycle stands at a glance.
      const cycleText = {
        triggered: "New lessons reached the retrain threshold — tap Send to Kaggle to teach.",
        prepared: "Package staged from your lessons — nothing uploaded or trained yet. Tap Send to Kaggle to teach (learning must be on first).",
        training: "A retrain cycle is training on Kaggle's GPU — detection keeps running.",
        awaiting_approval: "A new model finished training and passed the gate — in Advanced, tap Approve new model to install it, or Reject candidate to keep the running model.",
        promoted: "A new model was promoted after approval — tap Roll back model if it behaves worse.",
        refused: "The last candidate was rejected — the running model stays.",
        failed: "The last cycle failed — check the status and try again.",
        rolled_back: "Rolled back to the previous model.",
      };
      if (s.status && cycleText[s.status]){
        let line = cycleText[s.status];
        if (s.status === "failed"){
          // v1.12.25 diagnosability: the panel used to show only
          // the generic "failed" line while the real reason sat
          // in learn state last_error, which nothing rendered.
          // Show it (plain text, never a key) plus gate reasons.
          if (s.last_error) line += " — " + s.last_error;
          const reasons = s.gate_report && Array.isArray(s.gate_report.reasons)
            ? s.gate_report.reasons : [];
          if (reasons.length) line += " Gate: " + reasons.join("; ");
        }
        textEl.textContent = line;
      } else {
        textEl.textContent = s.enabled
          ? (s.auto_promote
             ? "Learning is on — lessons package at threshold, Kaggle trains overnight, and a model that cleanly passes the gate installs itself (Auto-promote is on)."
             : "Learning is on — lessons package at threshold, Kaggle trains, and you approve each new model here.")
          : (s.token_set
             ? "Signed in, but learning is off — turn it on separately. Signing in alone starts no training."
             : "Learning is off.");
      }
    }
    // Nightly morning record (v1.12.53): the dated result of
    // last night's automatic run, if one happened. The text is
    // built server-side (learn.nightly_text) so the panel and
    // the reports say the same words; this only displays it.
    const nightlyEl = $("learn-nightly-text");
    if (nightlyEl){
      nightlyEl.textContent = (s.nightly && s.nightly.text) || "";
    }
    // Dataset bootstrap record (v1.12.54): the dated outcome
    // of the sign-in-time dataset check (created / migrated /
    // ready / failed), built server-side into state so the
    // panel and the reports say the same words.
    const datasetEl = $("learn-dataset-text");
    if (datasetEl){
      datasetEl.textContent = (s.dataset && s.dataset.text)
        ? (s.dataset.text
           + (s.dataset.date ? " (" + s.dataset.date + ")" : ""))
        : "";
    }
    // Local training is a separate, opt-in path from the Kaggle
    // controls above.  Its receipt proves only that a candidate used the
    // listed lessons; it never claims the candidate is installed here.
    const localEl = $("learn-local-training-text");
    const local = s.local_training || {};
    const excludedNote = local.excluded_object_count
      ? " " + local.excluded_object_count + " older cage-object lesson" +
        (local.excluded_object_count === 1 ? " is" : "s are") +
        " kept out of single-class training."
      : "";
    if (localEl){
      if (local.status === "training"){
        localEl.textContent = "The training PC is training a local candidate on " +
          (local.eligible_count || 0) + " saved lessons. The installed model is unchanged.";
      } else if (local.status === "awaiting_review"){
        localEl.textContent = "The local candidate is ready for review: " +
          (local.included_count || 0) + " saved lessons were included; " +
          (local.new_count || 0) + " new lesson" +
          ((local.new_count || 0) === 1 ? "" : "s") +
          " arrived since that run. The installed model is unchanged.";
      } else if (local.status === "installed"){
        localEl.textContent = "The local candidate was installed: " +
          (local.included_count || 0) + " saved lessons are included; " +
          (local.new_count || 0) + " new lesson" +
          ((local.new_count || 0) === 1 ? "" : "s") +
          " arrived since that run.";
      } else if (local.status === "failed"){
        localEl.textContent = "The last local training run failed" +
          (local.message ? ": " + local.message : ".") +
          " No lessons were marked as trained and the installed model is unchanged.";
      } else if (local.eligible_count){
        localEl.textContent = "The trainer has not recorded a completed local candidate yet. " +
          local.eligible_count + " saved lessons are ready when you run it.";
      } else {
        localEl.textContent = "No boxed or negative lessons are ready for local training yet.";
      }
      if (excludedNote) localEl.textContent += excludedNote;
    }
  } catch (e) { /* panel still loading: leave the placeholder */ }
}
async function learnPost(path, params, msgEl){
  params.set("token", FORM_TOKEN);
  try {
    const r = await fetch(path, {method: "POST", body: params});
    const out = await r.json();
    if (msgEl) msgEl.textContent = out.message || (out.ok ? "Done." : "Failed.");
    return out;
  } catch (e) {
    if (msgEl) msgEl.textContent = "Could not reach the app — it may be restarting. Reload the page and check the login status.";
    return {ok: false};
  }
}
// Simplification (v1.12.38): one front action, Send to Kaggle to
// teach. This is only a wrapper around the existing Prepare then
// Start endpoints, in that order — it installs nothing, approves
// nothing, and never calls Approve. A failure at Prepare stops
// before anything is sent; a failure at Start is reported plainly
// and nothing is trained. If the owner is not signed in, it
// stops before Prepare and points at Advanced sign-in.
async function learnSend(){
  const msg = $("learnmsg");
  try {
    const r = await fetch("api/learn/status", {cache: "no-store"});
    if (r.ok){
      const s = await r.json();
      if (!s.token_set){
        if (msg){ msg.className = "err";
          msg.textContent = "Sign in to Kaggle first — open Advanced, sign in, then send again."; }
        return;
      }
    }
  } catch (e) { /* status check failed: fall through and let Prepare report it */ }
  if (msg){ msg.className = ""; msg.textContent = "Sending to Kaggle to teach — preparing your lessons first…"; }
  const prep = await learnPost("api/learn/prepare", new URLSearchParams(), msg);
  if (!prep.ok){
    if (msg){ msg.className = "err";
      msg.textContent = "Could not prepare your lessons — " + (prep.message || "nothing was sent to Kaggle."); }
    loadLearn(); return;
  }
  if (msg){ msg.className = ""; msg.textContent = "Lessons prepared — now sending to Kaggle to teach…"; }
  const start = await learnPost("api/learn/start", new URLSearchParams(), msg);
  if (!start.ok){
    if (msg){ msg.className = "err";
      msg.textContent = "Prepared, but sending failed — " + (start.message || "nothing was trained."); }
  }
  loadLearn();
}
const learnSendBtn = $("learn-send");
if (learnSendBtn) learnSendBtn.addEventListener("click", learnSend);
// Advanced toggle: everything else in Teach/Learn lives in
// #learn-advanced, collapsed by default. Toggling it only flips
// visibility — it never calls an endpoint, never signs in/out,
// never starts a cycle.
const learnAdvancedBtn = $("learn-advanced-toggle");
const learnAdvancedBox = $("learn-advanced");
if (learnAdvancedBtn && learnAdvancedBox) learnAdvancedBtn.addEventListener("click", () => {
  const show = learnAdvancedBox.hidden;
  learnAdvancedBox.hidden = !show;
  learnAdvancedBtn.textContent = show ? "Hide advanced" : "Advanced";
});
const learnForm = $("learn-signin-form");
if (learnForm) learnForm.addEventListener("submit", async ev => {
  ev.preventDefault();
  const params = new URLSearchParams(new FormData(ev.target));
  const out = await learnPost("api/learn/signin", params, $("learnmsg"));
  if (out.ok) setTimeout(loadLearn, 3000);
});
const learnTestBtn = $("learn-test");
if (learnTestBtn) learnTestBtn.addEventListener("click", async () => {
  const params = new URLSearchParams();
  params.set("learn_kaggle_username", $("learn-username") ? $("learn-username").value : "");
  params.set("learn_kaggle_api_key", $("learn-kaggle-key") ? $("learn-kaggle-key").value : "");
  await learnPost("api/learn/test", params, $("learnmsg"));
});
const learnToggle = $("learn-enabled-toggle");
if (learnToggle) learnToggle.addEventListener("change", async () => {
  const want = learnToggle.checked;
  const params = new URLSearchParams();
  params.set("learn_enabled", want ? "true" : "false");
  const out = await learnPost("api/learn/toggle", params, $("learnmsg"));
  if (out.ok) setTimeout(loadLearn, 3000); else { learnToggle.checked = !want; loadLearn(); }
});
// Activity tracking ON/OFF toggle (v1.12.22): posts ONLY
// activity_enabled to /api/activity/toggle — it is NOT a
// settings-form field (no name attribute), so a Settings save
// can never clear it, exactly like the Learn toggle. On failure
// the switch flips back; on success the next tick (and the
// restart) shows the new state.
const activityToggle = $("activity-enabled-toggle");
if (activityToggle) activityToggle.addEventListener("change", async () => {
  const want = activityToggle.checked;
  const params = new URLSearchParams();
  params.set("activity_enabled", want ? "true" : "false");
  const out = await learnPost("api/activity/toggle", params, $("activitymsg"));
  if (out.ok){
    const tx = $("activity-status-text");
    if (tx) tx.textContent = want
      ? "Activity tracking is on — behaviour history records as __PET_NAME__ is seen."
      : "Activity tracking is off.";
    setTimeout(tick, 3000);
  } else { activityToggle.checked = !want; tick(); }
});
const learnLogoutBtn = $("learn-logout");
if (learnLogoutBtn) learnLogoutBtn.addEventListener("click", async () => {
  const out = await learnPost("api/learn/logout", new URLSearchParams(), $("learnmsg"));
  if (out.ok) setTimeout(loadLearn, 3000);
});
// Learn cycle controls (v1.12.9): Prepare stages a local
// package (no restart, no Kaggle call); Approve/Roll back
// change the model via the Settings writer path (restart,
// like a Settings save); Reject installs nothing.
const learnPrepareBtn = $("learn-prepare");
if (learnPrepareBtn) learnPrepareBtn.addEventListener("click", async () => {
  await learnPost("api/learn/prepare", new URLSearchParams(), $("learnmsg"));
  loadLearn();
});
const learnApproveBtn = $("learn-approve");
if (learnApproveBtn) learnApproveBtn.addEventListener("click", async () => {
  const out = await learnPost("api/learn/approve", new URLSearchParams(), $("learnmsg"));
  if (out.ok) setTimeout(loadLearn, 3000); else loadLearn();
});
async function updateStandaloneTrainer(){
  const wrapper = $("standalone-trainer-controls");
  if (!wrapper) return;
  try {
    const response = await fetch("api/standalone-trainer/status", {cache:"no-store"});
    if (!response.ok) return;
    const status = await response.json();
    $("standalone-trainer-job").hidden = !status.configured;
    $("standalone-trainer-hint").hidden = status.configured;
    $("windows-trainer-heading").textContent = status.name || "Windows training";
    $("standalone-trainer-capture-secondary").hidden = !status.secondary_camera;
    if (!status.configured) return;
    const active = status.state === "training";
    $("standalone-trainer-start").disabled = active || status.state === "unavailable";
    $("standalone-trainer-cancel").hidden = !active;
    const slots = status.model_slots || (status.model_ready ? ["primary"] : []);
    for (const camera of ["primary", "secondary"]) {
      const install = $("standalone-trainer-install" + (camera === "secondary" ? "-secondary" : ""));
      install.hidden = active || !slots.includes(camera) || (camera === "secondary" && !status.secondary_camera);
      install.dataset.job = install.hidden ? "" : ((status.model_jobs || {})[camera] || status.model_job || status.execution_id);
    }
    $("standalone-trainer-status").textContent = status.message || status.state;
    $("standalone-trainer-log").textContent = status.log_tail || "";
  } catch (e) { /* The next poll can recover a disconnected panel. */ }
}
async function loadStandaloneTrainerSettings(){
  try {
    const response = await fetch("api/standalone-trainer/settings", {cache:"no-store"});
    if (!response.ok) return;
    const settings = await response.json();
    $("trainer-name").value = settings.name || "";
    $("trainer-address").value = settings.url || "";
  } catch (e) { /* The form remains usable if settings cannot be read. */ }
}
async function saveStandaloneTrainer(event){
  event.preventDefault();
  const token = $("trainer-token");
  const result = await learnPost("api/standalone-trainer/pair",
    new URLSearchParams({url:$("trainer-address").value, name:$("trainer-name").value,
                         pairing_token:token.value}),
    $("trainer-pair-result"));
  if (result.ok) token.value = "";
  await updateStandaloneTrainer();
}
const windowsLearn = $("standalone-trainer-start");
if (windowsLearn) windowsLearn.addEventListener("click", async () => {
  windowsLearn.disabled = true;
  await learnPost("api/learn/start", new URLSearchParams(), $("standalone-trainer-status"));
  await updateStandaloneTrainer();
});
const windowsCancel = $("standalone-trainer-cancel");
if (windowsCancel) windowsCancel.addEventListener("click", async () => {
  await learnPost("api/standalone-trainer/cancel", new URLSearchParams(), $("standalone-trainer-status"));
  await updateStandaloneTrainer();
});
for (const camera of ["primary", "secondary"]) {
  const install = $("standalone-trainer-install" + (camera === "secondary" ? "-secondary" : ""));
  if (install) install.addEventListener("click", async () => {
    if (!install.dataset.job || install.disabled) return;
    install.disabled = true;
    try {
      await learnPost("api/standalone-trainer/install",
        new URLSearchParams({job:install.dataset.job, camera}), $("standalone-trainer-status"));
    } finally {
      install.disabled = false;
    }
  });
}
const secondaryCapture = $("standalone-trainer-capture-secondary");
if (secondaryCapture) secondaryCapture.addEventListener("click", async () => {
  secondaryCapture.disabled = true;
  try {
    const result = await learnPost("api/standalone-trainer/capture-secondary",
      new URLSearchParams(), $("secondary-capture-message"));
    if (result.ok) tick();
  } finally {
    secondaryCapture.disabled = false;
  }
});
if (windowsLearn) {
  updateStandaloneTrainer();
  setInterval(updateStandaloneTrainer, 3000);
}
const learnStartBtn = $("learn-start");
if (learnStartBtn) learnStartBtn.addEventListener("click", async () => {
  await learnPost("api/learn/start", new URLSearchParams(), $("learnmsg"));
  loadLearn();
});
const learnRejectBtn = $("learn-reject");
if (learnRejectBtn) learnRejectBtn.addEventListener("click", async () => {
  await learnPost("api/learn/reject", new URLSearchParams(), $("learnmsg"));
  loadLearn();
});
const learnRollbackBtn = $("learn-rollback");
if (learnRollbackBtn) learnRollbackBtn.addEventListener("click", async () => {
  const out = await learnPost("api/learn/rollback", new URLSearchParams(), $("learnmsg"));
  if (out.ok) setTimeout(loadLearn, 3000); else loadLearn();
});
loadLearn();
restartStatusTicker();
</script>
</body>
</html>
"""



def object_move_template_mode(frame_arr):
    """'ir' for a near-grayscale frame, else 'day'."""
    import numpy as np

    arr = np.asarray(frame_arr)
    if arr.ndim != 3 or arr.shape[2] < 3:
        return "day"
    spread = float(np.mean(arr.astype(float).max(axis=2)
                           - arr.astype(float).min(axis=2)))
    return "ir" if spread <= 8.0 else "day"


class PanelState:
    """Latest detector state for the panel; the worker writes, the
    HTTP handler reads. Plain data only — no behaviour attached."""

    def __init__(self, camera_entity: str, mode: str, snapshot_dir: str,
                 uncertain_dir: str = "", settings: dict | None = None,
                 sampler=None, settings_fields: list | None = None,
                 on_save=None, update_checker=None, model_dir: str = "",
                 feedback_root: str = "", model_downloader=None,
                 crash_log_dir: str = "", activity_summary=None,
                 tracker=None, diagnostics_provider=None,
                 test_connection=None, learn_state_path: str = "", cage_objects_path: str = "",
                 learn_test_runner=None, learn_cycle_starter=None,
                 learn_bootstrapper=None,
                 object_suggest_model_path: str = "", object_suggest_session=None,
                 pet_name: str = "", pairing_provider=None,
                 pairing_rotator=None, phone_lesson_stats=None):
        # "What to look for" chooser (v1.5.3): the folder the panel
        # scans, display-only, for model files the owner can pick
        # as model_path (main.py passes /share/animal_detector).
        # Empty means no scan — the chooser then offers no files.
        self._model_dir = model_dir or ""
        # Ask spot (v1.5.4): where app/feedback.py files the
        # owner's Yes/No verdicts as training lessons. main.py
        # passes the configured feedback_root; the default is
        # feedback.py's own live default.
        # Pet name (v1.12.56): the installer's own name for
        # their animal (the pet_name option), used in panel
        # copy only. Blank (the shipped default) renders via
        # pet_display() as a generic phrase — no name is
        # baked into the add-on.
        self._pet_name = str(pet_name or "").strip()
        self.feedback_root = feedback_root or feedback.DEFAULT_FEEDBACK_ROOT
        # Model download (v1.5.4): the caller-supplied downloader
        # (app/model_download.ModelDownloader) behind the Teach
        # spot's "Download the model" button. None means the
        # button is not offered and POST /model/download refuses.
        self._model_downloader = model_downloader
        # Full app report (v1.9.0): the folder crash reports
        # are written to (app/main.py's crash_log_dir; the
        # report lists NAMES only, never file contents), and
        # an optional callable returning today's activity
        # snapshots — one today_snapshot dict per class, as
        # app/activity.py's ActivityTracker produces them.
        # Either may be absent: the report then says so
        # instead of inventing the section.
        self._crash_log_dir = crash_log_dir or ""
        self._activity_summary = activity_summary
        # v1.10.0: the activity tracker (for hourly/trend/timeline/
        # feeding), the diagnostics provider (Worker.run_diagnostics)
        # and the camera test-connection callable (Worker).
        # All optional — a panel without a worker reports "not
        # available" for those sections instead of inventing data.
        self._tracker = tracker
        self._diagnostics_provider = diagnostics_provider
        self._test_connection = test_connection
        # In-app Kaggle login (Learn on its own): the state file
        # holds status/counts/metrics/model paths only — never
        # the key (see app/learn.py). The test runner is
        # injectable so tests never touch Kaggle; None means
        # the real Kaggle CLI via learn.test_connection.
        self._learn_state_path = (learn_state_path
                                  or learn.DEFAULT_STATE_PATH)
        # Cage objects (held feature): the owner's named cage
        # objects + baselines, from their own JSON file — never
        # from zones_json, never from activity. Missing or
        # malformed file loads as [] (see cage_objects.load).
        self._cage_objects_path = (
            cage_objects_path or cage_objects.DEFAULT_PATH)
        self._cage_objects = cage_objects.load(self._cage_objects_path)
        self._cage_pending: dict = {}
        # Camera-shift auto-move, phase 1 (see app/camera_shift.py):
        # the scene-reference dir is the cage objects file's dir
        # (production: /share/animal_detector/). The proposal is
        # in-memory only until Confirm; Undo survives the zones
        # save's deferred restart because it lives on disk.
        self._scene_reference_dir = os.path.dirname(
            os.path.abspath(self._cage_objects_path))
        self._camera_shift_proposal = None
        self._camera_shift_message = None
        self._camera_shift_kind = None
        # Object-move auto-move, phase 2 (see app/object_move.py):
        # per-object proposals, in-memory only until Confirm;
        # pending is the 2-scan agreement counter, messages
        # are plain per-object notes ("new place not certain",
        # "no template yet", ...). Zones are never touched.
        self._object_move_pending: dict = {}
        self._object_move_proposals: dict = {}
        self._object_move_messages: dict = {}
        # Auto-moves from explicit Re-baseline taps (below):
        # id -> {name, old_box, new_box, old_object} so an
        # AI move can be undone from the panel. In-memory
        # only; a Re-baseline tap does not restart the app,
        # so it survives the page session that made it.
        self._object_move_auto_undo: dict = {}
        # Pending new picture (v1.12.42 fix): set ONLY by an explicit
        # Zones/Cage Update picture tap that actually got a new
        # picture, via /api/camera-shift/new-picture. It is NOT the
        # scene reference and never replaces it: overwriting the
        # reference on Update picture would make old zones/boxes
        # look current and would destroy the shift estimate.
        # It is cleared when a Save zones / re-baseline / Confirm
        # captures a fresh reference, or on Undo (old view back).
        self._camera_shift_new_picture_at = None
        # Object suggester (YOLOX-Nano, on-demand only): lazy session,
        # cached suggestions, 30 s minimum interval. Never called
        # from update()/status() — only from object_suggest(),
        # which is only reached via POST /api/object-suggest/check.
        self._object_suggest_model_path = object_suggest_model_path or ""
        self._object_suggest_session = object_suggest_session
        self._object_suggest_last: float = 0.0
        self._object_suggest_cache: list = []
        self._object_suggest_message = ("Never checked yet — tap "
                                        "Check objects in Zones.")
        self._object_suggest_runs: int = 0
        self._learn_test_runner = learn_test_runner
        self._learn_cycle_starter = learn_cycle_starter
        self.standalone_trainer = None
        self.standalone_trainer_config_path = '/data/standalone-trainer.json'
        # Dataset bootstrap at sign-in (v1.12.54): a callable
        # (username, key) -> outcome dict, injectable so tests
        # never touch Kaggle. None means the real bootstrap —
        # kaggle_cycle.ensure_dataset_ready on a background
        # thread, using the just-typed key exactly like
        # learn_test uses the test runner.
        self._learn_bootstrapper = learn_bootstrapper
        # Phone pairing (v1.12.59): provider is a callable ->
        # (payload dict | None, reason | None) assembled by main.py
        # from the REAL runtime broker settings (the panel's own
        # settings copy has the broker password masked, so it can
        # never build the payload itself). The payload is a secret:
        # it is rendered only into this panel's Connect section
        # (Ingress + HA-auth gated), never into /api/status or any
        # report, and the diagnostics bundle scrub list includes
        # its secret values. Rotator is a callable -> new pairing
        # token; stats is a callable -> phone-lesson stats dict.
        # All optional: a panel without them renders the Connect
        # section's plain unavailable state.
        self._pairing_provider = pairing_provider
        self._pairing_rotator = pairing_rotator
        self._phone_lesson_stats = phone_lesson_stats
        self._diagnostics_last: dict | None = None
        # Frame-source history (v1.10.0, rebased v1.10.4):
        # every frame-source change the worker records,
        # newest last, capped at 20 — "stream" / "snapshot" /
        # "no frame" — because that is what changes. The full
        # report labels the history as frame-source changes,
        # so the heading never lies about what the entries are.
        self._source_history: list[dict] = []
        # Live-feed event log (v1.12.34): in-app ring, last
        # 200 events, oldest first. Server transitions
        # (PanelState.update) + browser transitions posted
        # to /api/live-event — never browser console only,
        # never per-frame. Included in the bundle as text.
        self._live_events: list[dict] = []
        self._last_inference_ms: float | None = None
        self._rtsp_reconnects: int = 0
        self._inference_reused: int = 0
        self._inference_runs: int = 0
        self.camera_entity = camera_entity
        self.mode = mode
        self.snapshot_dir = snapshot_dir
        self.uncertain_dir = uncertain_dir
        # Display extras (v1.5.2): the resolved settings, with
        # credential values already masked by the caller, and the
        # host health sampler.
        self._settings = dict(settings) if settings else {}
        self._sampler = sampler if sampler is not None else SysStats()
        # The settings form (v1.5.2): field descriptors from the
        # caller plus the ONE save callback (app/selfconfig.py via
        # main.py). The per-boot random token is the CSRF fence:
        # the page is served with it embedded, and POST /settings
        # must present it back.
        self._settings_fields = list(settings_fields) if settings_fields \
            else []
        self._on_save = on_save
        self.form_token = secrets.token_urlsafe(24)
        # Update banner (v1.5.2): a callable returning
        # {"current", "latest", "slug"} when the Supervisor reports
        # a newer version of this add-on, else None (app/selfconfig
        # .UpdateChecker, throttled there). The panel only LINKS to
        # the app's Home Assistant page — an add-on cannot update
        # itself, and this page never tries.
        self._update_checker = update_checker
        self.started_at = datetime.now().astimezone().isoformat()
        self._lock = threading.Lock()
        self._frame: bytes | None = None
        self._frame_at: str | None = None
        self._present: dict = {}
        self._confidence: dict = {}
        self._last_seen: dict = {}
        self._camera_ok: bool | None = None
        # Last fetch error, verbatim (v1.9.3): shown in status()
        # and the full report so the panel says WHY the camera
        # is down, not just that it is. None while fetching.
        self._camera_error: str | None = None
        # Frame source (v1.9.5): where the last good frame came
        # from — "stream" or "snapshot" — and which camera
        # entity it came from. Shown in status() and the full
        # report so the owner can see which path is carrying
        # the picture. None until the first good frame.
        self._frame_source: str | None = None
        self._frame_entity: str | None = None
        # Inference source (v1.12.0): the chosen mode and the
        # plain-words label of the active source (RTSP host
        # only, never the full URL; HA entity id). The worker
        # hands both in via update() each cycle; the settings
        # dict seeds the mode so the panel reads right before
        # the first update lands.
        self._source_mode: str = str(
            (settings or {}).get("source_mode", "direct_rtsp")
            or "direct_rtsp")
        self._source_label: str | None = None
        # HTTP-JPEG facts handed in by the worker each cycle
        # (see Worker._panel_state): exact URL lives in
        # settings, these are the live poller facts.
        self._http_jpeg_last_success_at: str | None = None
        self._http_jpeg_frame_age_s: float | None = None
        self._http_jpeg_frozen: bool = False
        self._http_jpeg_error: str | None = None
        # Model provenance (v1.12.0): the detector's recorded
        # engine / provider / SHA / label-map facts, handed in
        # by the worker via update(). None until then.
        self._model_provenance: dict | None = None
        # Camera status (v1.11.0, RTSP wording; v1.12.0: HA
        # wording when that mode is chosen): the worker's
        # plain-words connection state ("Connecting to RTSP
        # stream" / "Connecting to Home Assistant camera",
        # "Connected — receiving frames", "RTSP stream
        # unavailable — retrying" / "Home Assistant camera
        # unavailable — retrying", "Waiting for a camera
        # choice"), when the last good frame arrived, how
        # many frame fetches failed in a row, and the last
        # failure — the panel home's "Camera: ..." line and
        # the full report show it as-is. A machine value
        # handed in via update() is translated to plain words
        # there.
        self._camera_status = (
            "Connecting to Home Assistant camera"
            if self._source_mode == "home_assistant_camera"
            else "Connecting to RTSP stream")
        self._camera_last_frame_at: str | None = None
        self._camera_failures = 0
        self._camera_last_error: str | None = None
        # Audio / handling (v1.11.0): whether listening is
        # on, the audio track's state ("off" / "listening" /
        # "no_audio" / "error"), the last loudness level and
        # spike time, the last possible-handling event, and
        # the last audio error. Plain data only — never audio.
        self._audio_enabled = False
        self._audio_status = "off"
        self._audio_windows = 0
        self._audio_ffmpeg_alive = False
        self._audio_last_rms: float | None = None
        self._audio_last_spike_at: str | None = None
        self._audio_last_handling: dict | None = None
        self._audio_error: str | None = None
        # Video decode (v1.11.0, old hardware): "vaapi"
        # (GPU) or "cpu", and whether the VA-API attempt
        # failed and fell back to CPU.
        self._hwaccel = "cpu"
        self._vaapi_fallback = False
        # CPU logger (v1.12.43): latest sampled add-on process
        # CPU percent, handed in by the worker via update().
        # None until the first sample; shown only inside the
        # existing System section's data, never a new section.
        self._process_cpu_percent = None
        self._stale = False
        self._failures_today = 0
        self._meta: dict = {}
        self._events: deque = deque(maxlen=60)
        self._live = None  # RTSP source (app/rtsp_source.py)
        # Check-now (v1.12.47): callable the worker registers
        # (Worker.check_now). The panel never runs the
        # detector itself — it only calls this runner,
        # which runs one real scan cycle and registers
        # its result exactly like a timed scan.
        self._check_now_runner = None
        # Teach-live overlay (v1.6.0): the worker's current best
        # detection candidate {"label", "confidence", "box"} as
        # handed in via update(candidate=...), or None when the
        # last cycle had no candidate at all. Plain data the
        # worker measured — the panel never invents one.
        self._candidate: dict | None = None
        # Show the detection (v1.7.1): the latest cycle's
        # threshold-passing detections (ALL of them, each
        # {"label", "confidence", "box"}) as handed in via
        # update(detections=...), plus the frame time those
        # detections and the unsure candidate were computed
        # from. Under the v1.7.1 split the worker hands
        # `candidate` ONLY for the best unsure-band candidate
        # and only when no detection passed, so the overlay's
        # three states are: detections non-empty (DETECTED),
        # else candidate in the unsure band (UNSURE), else
        # nothing. _detection_frame_at binds the data to its
        # frame: a box is drawn on a stills surface only when
        # it matches the frame on show.
        self._detections: list = []
        self._model_checks: dict | None = None
        self._detection_frame_at: str | None = None
        # The last frame frozen via freeze_live_frame(), with
        # its freeze id: a draw-the-box save for the live moment
        # must present the id, so the lesson filed is the exact
        # frame the owner drew on.
        self._frozen_live: bytes | None = None
        self._frozen_live_id = 0
        self._freeze_counter = 0

    def attach_live(self, source) -> None:
        """Attach the optional live-view source (latest()/ok()).

        The source is a frame grabber only — the panel reads frames
        from it exactly like it reads its own state, and nothing
        about it (including any stream URL) is ever exposed here.
        """
        with self._lock:
            self._live = source

    def has_live(self) -> bool:
        """True when a live-view source is attached (configured)."""
        with self._lock:
            return self._live is not None

    def live_latest(self) -> tuple[bytes | None, int]:
        """Newest live frame + sequence from the attached source,
        or (None, 0) when no live view is attached."""
        with self._lock:
            source = self._live
        if source is None:
            return None, 0
        return source.latest()

    def attach_check_now_runner(self, runner) -> None:
        """Register the worker\u2019s check-now callable."""
        with self._lock:
            self._check_now_runner = runner

    def check_now(self) -> dict:
        """Run one immediate scan via the worker runner.

        Returns the runner\u2019s result dict unchanged.
        A missing runner means the scan worker is not
        running yet — a plain reason, never a faked
        found/not-found answer. No teaching, no Learn,
        no model change happens here.
        """
        with self._lock:
            runner = self._check_now_runner
        if runner is None:
            return {"ok": False, "found": False,
                    "reason": "worker_not_running",
                    "message": "Check-now is not available yet — "
                               "the scan worker is not running. "
                               "Wait for the first scan, then try again.",
                    "box": None, "confidence": None,
                    "frame_at": None, "present": False}
        try:
            result = runner()
        except Exception as exc:
            return {"ok": False, "found": False,
                    "reason": "scan_failed",
                    "message": "The immediate scan failed — "
                               "nothing was registered. Try again. "
                               "(reason: scan_failed, detail: "
                               f"{type(exc).__name__})",
                    "box": None, "confidence": None,
                    "frame_at": None, "present": False}
        if isinstance(result, dict):
            return result
        return {"ok": False, "found": False,
                "reason": "scan_failed",
                "message": "The immediate scan returned no result — "
                           "nothing was registered.",
                "box": None, "confidence": None,
                "frame_at": None, "present": False}

    def live_source(self):
        """The attached live source object (or None). Plain reads
        only — the handler uses it for the viewer gate below."""
        with self._lock:
            return self._live

    def acquire_live_source(self):
        """Acquire the attached live source and return it.

        Like live_acquire() but hands the caller the source
        object it acquired, so a streaming request can keep
        reading (and finally release) THAT source even if the
        panel swaps in a different one mid-request — the
        in-flight request keeps its old source and releases
        that same one, never the new one.
        Returns None when no source is attached, or when a
        gated source refuses inside its failure cooldown.
        """
        with self._lock:
            source = self._live
        if source is None:
            return None
        acquire = getattr(source, "acquire", None)
        if acquire is None:
            return source
        return source if acquire() else None

    def live_acquire(self) -> bool:
        """Register one stream viewer with the attached source.

        The RTSP source (v1.11.0) is always on: acquire is a
        no-op that always accepts. The method stays so the
        streaming handler need not know the source kind."""
        source = self.live_source()
        if source is None:
            return False
        acquire = getattr(source, "acquire", None)
        if acquire is None:
            return True
        return bool(acquire())

    def live_release(self) -> None:
        """Unregister one stream viewer (a no-op for the
        always-on RTSP source)."""
        source = self.live_source()
        if source is None:
            return
        release = getattr(source, "release", None)
        if release is not None:
            release()

    def live_failed(self) -> bool:
        """True when the attached source reports a failed stream."""
        source = self.live_source()
        if source is None:
            return False
        failed = getattr(source, "failed", None)
        return bool(failed()) if failed is not None else False

    def set_meta(self, **kw) -> None:
        with self._lock:
            self._meta.update(kw)

    def parse_settings_form(self, form: dict, *, only=None,
                            skip_absent=None) -> tuple[dict | None, str | None]:
        """Convert a flat submitted form (key -> string) to typed
        option values using the field descriptors.

        Returns (submitted, None) or (None, error). Password fields
        pass through as strings — "" means "keep current" and is
        resolved by the writer, never here. A value that cannot be
        parsed is an error, and nothing is saved.

        Scoping (v1.5.4, the two-form fence): by default a field
        ABSENT from the form is parsed anyway, from a fabricated
        empty value — the behaviour the single full settings form
        has always relied on. That is a trap once a second form
        exists: the Teach-the-AI mini-form carries only
        model_path, and the settings form no longer renders
        model_path at all, so an unscoped parse would fabricate
        values for the other form's fields and the writer would
        save those fabrications over the real values. So:

        - ``only``: parse exactly these keys (the teach post —
          the writer then merges just model_path over the current
          options and every other value survives untouched);
        - ``skip_absent``: for these keys, absence means "not
          this form's field — leave it out entirely" instead of
          fabricating (the settings post and model_path).
        """
        submitted: dict = {}
        for field in self._settings_fields:
            key, kind = field["key"], field["kind"]
            if only is not None and key not in only:
                continue
            raw = form.get(key)
            if raw is None and skip_absent and key in skip_absent:
                continue
            try:
                if kind == "bool":
                    submitted[key] = raw is not None and str(raw).lower() \
                        not in ("", "0", "false", "off")
                elif kind in ("int", "port"):
                    submitted[key] = int(str(raw).strip())
                elif kind == "float":
                    submitted[key] = float(str(raw).strip())
                elif kind == "zone":
                    parts = [p.strip() for p in str(raw).split(",")]
                    values = [float(p) for p in parts if p != ""]
                    if len(values) == 4:
                        # Normalise at parse (v1.6.0, for the
                        # Zones drawer's drags): clamp every
                        # value to the frame and order the
                        # corners, so a drag in any direction —
                        # or a hand-typed field — lands as a
                        # valid rectangle. The writer still runs
                        # config.validate_config over the result:
                        # this is preprocessing, not a parallel
                        # validation. A sliver under 1% of the
                        # frame per side is not a zone.
                        values = [
                            min(1.0, max(0.0, v)) for v in values]
                        x1, x2 = sorted((values[0], values[2]))
                        y1, y2 = sorted((values[1], values[3]))
                        if x2 - x1 < 0.01 or y2 - y1 < 0.01:
                            return None, (
                                f"{key}: zone is too small "
                                "(min 0.01 of the frame per side)")
                        values = [x1, y1, x2, y2]
                    submitted[key] = values
                elif kind == "zones_json":
                    # Zones v2 storage: the string passes
                    # through as-is here; structural validation
                    # is config.validate_config's job, run by
                    # the writer before anything is written,
                    # and it derives the synced classic options.
                    # A malformed value is therefore a clean
                    # save refusal, never a partial write. An
                    # absent zones_json under `only` (a legacy
                    # classic-keys zones post) fabricates "",
                    # which the handler's scoping avoids — see
                    # _save_settings.
                    submitted[key] = "" if raw is None else str(raw)
                elif kind == "strlist":
                    submitted[key] = [
                        p.strip() for p in str(raw or "").split(",")
                        if p.strip()]
                else:  # str, password, log_level
                    submitted[key] = "" if raw is None else str(raw)
            except (TypeError, ValueError):
                return None, f"{key}: could not read {raw!r} as {kind}"
        return submitted, None

    def save_settings(self, submitted: dict) -> tuple[bool, str]:
        """Hand a parsed form to the caller's save callback."""
        if self._on_save is None:
            return False, "Settings cannot be saved from this page."
        ok, message = self._on_save(submitted)
        if ok:
            self._apply_saved_settings(submitted)
            # Camera-shift reference (phase 1): a zones save
            # re-anchors the reference to the latest frame —
            # the zones were just drawn/saved against this
            # view. Never on a tick, never on a non-zones
            # save. A failed capture never fails the save.
            if "zones_json" in submitted:
                with self._lock:
                    self._capture_scene_reference_locked()
        return ok, message

    def _apply_saved_settings(self, submitted: dict) -> None:
        """Refresh the panel's own settings from a save that
        succeeded, so status() reports the new values at once
        instead of the startup values until the restart.

        This is the Zones-removal fix (v1.9.1): the writer
        (SelfConfigWriter) keeps its own copy, but the panel
        kept the startup copy — so after removing a zone the
        next 3-second tick handed the drawer the OLD zones and
        the removed zone popped straight back on the picture.
        Tapping "Save zones" after that (as the hint told the
        owner to) then re-saved it for real. Blank password
        fields are skipped (blank means "keep current" — the
        writer resolves that, and the panel must not overwrite
        the stored value with ""). A zones_json save also syncs
        the three classic options, exactly as validate_config
        does on the writer side.
        """
        kinds = {f["key"]: f["kind"] for f in self._settings_fields}
        with self._lock:
            for key, value in submitted.items():
                if kinds.get(key) == "password" and value == "":
                    continue
                self._settings[key] = value
            raw = submitted.get("zones_json")
            if isinstance(raw, str) and raw.strip() != "":
                try:
                    zones = parse_zones_json(raw)
                except ConfigError:
                    zones = None
                if zones is not None:
                    for key, rect in sync_classic_zones(zones).items():
                        self._settings[key] = rect

    # -- Kaggle login (Learn on its own, in-app) -------------------
    # Kaggle has no OAuth popup for this API, so the username +
    # API key form IS the Kaggle login — the panel says so
    # plainly and never promises an OAuth redirect.
    # Storage: ONLY Supervisor options (learn_kaggle_username
    # str, learn_kaggle_api_key schema password), via the same
    # on_save callback as Settings (deferred restart, like a
    # Settings save). The key is never written to the learn
    # state file, never put into PanelState._settings (the
    # masked value "set" is stored there instead), never
    # logged, and never returned by any endpoint — status
    # carries token_set (bool) and username only.
    # Test login tests exactly what the user typed, without
    # saving anything: the panel never receives a saved key
    # (blank = keep), so a saved key cannot be re-tested
    # without retyping it — that is the price of never
    # showing the key back. Signing in does NOT turn
    # learning on: learn_enabled stays as it was until the
    # user opts in separately.
    def learn_status(self) -> dict:
        state = learn.load_state(self._learn_state_path)
        settings = dict(self._settings)
        username = str(settings.get("learn_kaggle_username")
                       or state.get("username") or "")
        raw_key = settings.get("learn_kaggle_api_key")
        token_set = (raw_key == "set") or (
            isinstance(raw_key, str) and raw_key.strip()
            not in ("", "not set") and raw_key != "set")
        # A raw key in settings (only possible in a test fixture
        # — production settings are masked by panel_settings)
        # still only counts as token_set; it is never copied out.
        enabled = bool(settings.get("learn_enabled"))
        if not token_set:
            status = "signed_out"
        elif enabled:
            status = (state.get("status") if state.get("status")
                      in ("triggered", "prepared", "training",
                          "awaiting_approval", "promoted",
                          "refused", "failed", "rolled_back")
                      else "signed_in_ready")
        else:
            status = "off"
        out = learn.public_state(state)
        out.update({"username": username, "token_set": bool(token_set),
                    "enabled": enabled, "status": status,
                    # Auto-promote (v1.12.53): the panel needs it
                    # to say honestly whether a passing candidate
                    # installs itself or waits for approval.
                    "auto_promote": bool(
                        settings.get("learn_auto_promote"))})
        # The local trainer never changes this app's model.  It writes a
        # small receipt beside the shared lessons; read it here so the panel
        # can distinguish lessons in the reviewed local candidate from
        # genuinely new lessons.  The image store stays authoritative.
        out["local_training"] = feedback.local_training_status()
        return out

    def learn_signin(self, username: str, key: str) -> tuple[bool, str]:
        username = str(username or "").strip()
        key = str(key or "")
        if not username or not key:
            return False, "Type both a Kaggle username and an API key."
        if self._on_save is None:
            return False, "Sign-in cannot be saved from this page."
        ok, message = self._on_save({
            "learn_kaggle_username": username,
            "learn_kaggle_api_key": key})
        if not ok:
            return False, message
        with self._lock:
            self._settings["learn_kaggle_username"] = username
            # Masked, never the real key.
            self._settings["learn_kaggle_api_key"] = "set"
            state = learn.sign_in_state(
                learn.load_state(self._learn_state_path), username)
            state["enabled"] = bool(self._settings.get("learn_enabled"))
            learn.save_state(self._learn_state_path, state)
        # Dataset bootstrap (v1.12.54): the moment the owner
        # puts their login in is the moment the dataset gets
        # set up — see _kick_signin_bootstrap. It never fails
        # the sign-in.
        boot_note = self._kick_signin_bootstrap(username, key)
        return True, ("Signed in to Kaggle as " + username
                      + ". The app is restarting to apply it, "
                        "like a Settings save." + boot_note)

    # ------------------------------------------------- dataset
    # bootstrap at sign-in (v1.12.54). The owner asked for the
    # dataset setup to happen "when you put in your login": a
    # successful sign-in checks the cumulative Kaggle dataset
    # and creates/seeds or migrates it from the app, so the
    # old PC steps are gone. It is the SAME bootstrap the cycle
    # runs (kaggle_cycle.ensure_dataset_ready) — one
    # implementation, two triggers; the cycle stays as the
    # backstop for sign-ins made before this version, and for
    # an attempt here that failed or was cut short by the
    # restart the sign-in itself triggers. Sign-in NEVER fails
    # because the bootstrap failed: the outcome is recorded in
    # learn state ("dataset") and shown in the Learn section.
    def _kick_signin_bootstrap(self, username: str, key: str) -> str:
        """Start the sign-in bootstrap; return the note for the
        sign-in message. Raises nothing."""
        if self._learn_bootstrapper is not None:
            # Injected (tests / doubles): run inline — a double
            # is instant, and the outcome is on record before
            # sign-in answers.
            outcome = self._bootstrap_outcome(username, key)
            return " " + outcome["text"]
        # Real path: the bootstrap can download and re-version
        # a whole dataset — far too slow to hold the sign-in
        # request open, and a Settings-style restart is already
        # pending. It runs on a daemon thread and records its
        # outcome in learn state; if the restart cuts it short,
        # the state it may have left behind (an empty dataset
        # shell, an uploaded version still processing) is
        # exactly what the cycle-time bootstrap recognises and
        # finishes — nothing is silently half-done.
        try:
            thread = threading.Thread(
                target=self._bootstrap_outcome,
                args=(username, key), daemon=True)
            thread.start()
        except Exception:  # noqa: BLE001 - sign-in must not fail
            return (" The dataset check could not be started — "
                    "it runs again at the next retrain.")
        return (" Checking your training dataset now — the "
                "result shows in the Learn section above.")

    def _bootstrap_outcome(self, username: str, key: str) -> dict:
        """Run the bootstrap (real or injected) and record the
        plain-words outcome in learn state. Raises nothing.
        An injected bootstrapper returns an ensure-style
        result dict (or an outcome dict with "text"), or
        raises — a raise is recorded as a failed check, never
        as a failed sign-in."""
        try:
            if self._learn_bootstrapper is not None:
                result = self._learn_bootstrapper(username, key)
            else:
                result = self._run_dataset_bootstrap(username, key)
            if isinstance(result, dict) and result.get("text"):
                outcome = {"action": str(result.get("action") or "ready"),
                           "detail": str(result.get("detail") or ""),
                           "text": str(result["text"])}
            else:
                outcome = self._dataset_outcome_from_result(result)
        except kaggle_cycle.CycleError as exc:
            if str(exc).startswith("no training dataset exists yet"):
                outcome = {
                    "action": "waiting", "detail": str(exc),
                    "text": ("No training dataset yet — it will "
                             "be created automatically once "
                             "lessons are packaged, at the "
                             "latest by the first retrain.")}
            else:
                outcome = self._dataset_failed_outcome(exc, key)
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            outcome = self._dataset_failed_outcome(exc, key)
        with self._lock:
            state = learn.load_state(self._learn_state_path)
            state["dataset"] = dict(
                outcome, date=datetime.now().date().isoformat())
            learn.save_state(self._learn_state_path, state)
        return outcome

    @staticmethod
    def _dataset_failed_outcome(exc: Exception, key: str) -> dict:
        reason = learn.scrub(str(exc), key)
        return {"action": "failed", "detail": reason,
                "text": ("Dataset check failed — " + reason
                         + ". Your sign-in still worked; the "
                           "check runs again at the next retrain.")}

    @staticmethod
    def _dataset_outcome_from_result(result) -> dict:
        """Plain panel words for one ensure_dataset_ready result."""
        action = (result or {}).get("action")
        if action == "seeded":
            return {"action": "created", "detail": "",
                    "text": ("Training dataset created from the app "
                             "and seeded with your packaged lessons "
                             "— no PC step needed.")}
        if action == "migrated":
            stripped = int((result or {}).get("lamp_lines_stripped") or 0)
            emptied = int((result or {}).get("emptied_excluded") or 0)
            return {"action": "migrated", "detail": "",
                    "text": ("Training dataset migrated to the "
                             "current classes from the app "
                             f"({stripped} heating-lamp labels "
                             f"removed, {emptied} lamp-only "
                             "pictures left out).")}
        return {"action": "ready", "detail": "",
                "text": ("Training dataset is ready — it already "
                         "uses the current classes.")}

    def _run_dataset_bootstrap(self, username: str, key: str) -> dict:
        """The real sign-in bootstrap: ensure_dataset_ready
        with upload=True (no cycle follows a sign-in, so a
        migration or a shell-seed must land on Kaggle now).
        The lessons package is staged only if the dataset
        actually needs one — when the dataset is current or
        old-format, the provider is never called and the
        lessons watermark is never touched."""
        state = learn.load_state(self._learn_state_path)
        if state.get("cycle_running"):
            return {"action": "deferred",
                    "detail": "a retrain cycle is running",
                    "text": ("A retrain cycle is running — it "
                             "checks the training dataset itself.")}
        base, package_dir, watermark_path = learn.learn_paths(
            self._learn_state_path)

        def provider():
            # Same staging rules as Prepare (learn_prepare):
            # merge now; if nothing new merged, a previously
            # staged good package still counts — never clobber
            # it, never pretend an empty package is a seed.
            st = learn.load_state(self._learn_state_path)
            old_pkg = st.get("package") if isinstance(
                st.get("package"), dict) else None
            old_good = bool(
                old_pkg and st.get("status") == "prepared"
                and int(old_pkg.get("merged") or 0) > 0
                and os.path.isfile(os.path.join(package_dir, "data.yaml")))
            try:
                report = learn.merge_lessons(
                    self.feedback_root, package_dir,
                    watermark_path=watermark_path)
            except FileNotFoundError:
                return package_dir if old_good else None
            if len(report["merged"]) == 0:
                return package_dir if old_good else None
            with self._lock:
                st = learn.load_state(self._learn_state_path)
                st["status"] = "prepared"
                st["package"] = {
                    "merged": len(report["merged"]),
                    "skipped": len(report["skipped"]),
                    "rebox_queue": len(report["rebox_queue"]),
                    "days": report["days"],
                    "split_days": report["split_days"],
                    "per_class_merged": report.get("per_class_merged", {}),
                    "per_class_by_split": report.get(
                        "per_class_by_split", {}),
                    "populated_classes": report.get(
                        "populated_classes", []),
                    "out_dir": package_dir,
                }
                learn.save_state(self._learn_state_path, st)
            return package_dir

        return kaggle_cycle.ensure_dataset_ready(
            os.path.join(base, "bootstrap"),
            self._learn_test_runner, username, key,
            package_provider=provider, upload=True)

    def learn_test(self, username: str, key: str) -> tuple[bool, str]:
        # Tests the typed credentials only; saves nothing.
        return learn.test_connection(
            str(username or "").strip(), str(key or ""),
            runner=self._learn_test_runner)

    def learn_logout(self) -> tuple[bool, str]:
        if self._on_save is None:
            return False, "Log out cannot be saved from this page."
        # Blank key would mean KEEP (selfconfig blank rule), so
        # log out must post the explicit CLEAR_PASSWORD sentinel,
        # which merge_options converts to "" — never written as-is.
        ok, message = self._on_save({
            "learn_kaggle_username": "",
            "learn_kaggle_api_key": CLEAR_PASSWORD})
        if not ok:
            return False, message
        with self._lock:
            self._settings["learn_kaggle_username"] = ""
            self._settings["learn_kaggle_api_key"] = "not set"
            learn.save_state(
                self._learn_state_path,
                learn.logout_state(
                    learn.load_state(self._learn_state_path)))
        return True, ("Signed out of Kaggle; the key is wiped. "
                      "The app is restarting to apply it, "
                      "like a Settings save.")

    # -- Learn cycle controls (v1.12.9) -------------------------
    # Token-guarded like sign-in, but these do NOT go through
    # on_save (no restart) except approve/rollback, which change
    # model_path/model_sha256 via the Settings writer path
    # (deferred restart, like a Settings save). The panel
    # never holds the real Kaggle key (masked "set"), so no
    # cycle step here can call Kaggle — prepare only stages
    # a local package from filed lessons; Start triggers the
    # worker's cycle (dataset upload + kernel push), and
    # approve refuses cleanly until a trained candidate exists.
    def learn_toggle(self, enabled: bool) -> tuple[bool, str]:
        """Flip learn_enabled from the Learn section itself.

        Saved through the same Supervisor options path as
        sign-in (deferred restart), so it persists across
        restart. Turning ON requires a signed-in Kaggle
        account (username + key already saved); turning OFF
        needs no credentials. Turning ON does not start
        training by itself — it only enables the Learn cycle.
        Whether a passing candidate then installs itself or
        waits for approval is the separate Auto-promote
        switch (off by default).
        """
        if self._on_save is None:
            return False, "Learning cannot be changed from this page."
        state = learn.load_state(self._learn_state_path)
        settings = dict(self._settings)
        username = str(settings.get("learn_kaggle_username")
                       or state.get("username") or "").strip()
        raw_key = settings.get("learn_kaggle_api_key")
        token_set = (raw_key == "set") or (
            isinstance(raw_key, str)
            and raw_key.strip() not in ("", "not set"))
        if enabled and not (username and token_set):
            return False, ("Sign in to Kaggle first — learning needs "
                           "a Kaggle username and API key.")
        ok, message = self._on_save({"learn_enabled": bool(enabled)})
        if not ok:
            return False, message
        with self._lock:
            self._settings["learn_enabled"] = bool(enabled)
            state["enabled"] = bool(enabled)
            if not enabled:
                state["status"] = "off"
            learn.save_state(self._learn_state_path, state)
        return True, (("Learning turned on. The app is restarting "
                       "to apply it, like a Settings save.")
                      if enabled else
                      ("Learning turned off. The app is restarting "
                       "to apply it, like a Settings save. No "
                       "learning pictures will be sent."))

    def learn_auto_promote_toggle(self, enabled: bool) -> tuple[bool, str]:
        """Flip learn_auto_promote (v1.12.53) from Settings.

        Saved through the same Supervisor options path as the
        Learn toggle (deferred restart, like a Settings save),
        so it persists across restart. Turning ON requires a
        signed-in Kaggle account (same as Learning itself —
        auto-promote without a sign-in could never run).
        Turning ON does not start a cycle and installs
        nothing by itself: it only lets a later cycle's
        cleanly passing candidate install itself through the
        existing approve path. FAIL or NEEDS_HUMAN_REVIEW
        never installs, whatever this switch says.
        """
        if self._on_save is None:
            return False, "Auto-promote cannot be changed from this page."
        state = learn.load_state(self._learn_state_path)
        settings = dict(self._settings)
        username = str(settings.get("learn_kaggle_username")
                       or state.get("username") or "").strip()
        raw_key = settings.get("learn_kaggle_api_key")
        token_set = (raw_key == "set") or (
            isinstance(raw_key, str)
            and raw_key.strip() not in ("", "not set"))
        if enabled and not (username and token_set):
            return False, ("Sign in to Kaggle first — auto-promote "
                           "needs a Kaggle username and API key.")
        ok, message = self._on_save({"learn_auto_promote": bool(enabled)})
        if not ok:
            return False, message
        with self._lock:
            self._settings["learn_auto_promote"] = bool(enabled)
        return True, (("Auto-promote turned on. The app is restarting "
                       "to apply it, like a Settings save. From now "
                       "on, a retrained model that cleanly passes "
                       "the gate installs itself overnight; one "
                       "that fails or needs review stays "
                       "uninstalled for the morning.")
                      if enabled else
                      ("Auto-promote turned off. The app is "
                       "restarting to apply it, like a Settings "
                       "save. New models wait for your approval "
                       "again."))

    def activity_toggle(self, enabled: bool) -> tuple[bool, str]:
        """Flip activity_enabled from the Presence tab itself.

        Saved through the same Supervisor options path as the
        Learn toggle (deferred restart, like a Settings save),
        so it persists across restart. No sign-in or other
        condition: activity tracking is a local recording
        switch, not a Kaggle action. Turning ON does not
        backfill history — main.py only creates the
        ActivityTracker when activity_enabled is true at
        startup, so recording starts on the next run, and
        turning OFF (tracker never created) stops it. The
        other 11 fenced Detection / Zones & behaviour / AI
        model options are untouched: this posts ONLY
        activity_enabled, and a Settings save still skips
        it when absent (see _save_settings skip_absent).
        """
        if self._on_save is None:
            return False, "Activity tracking cannot be changed from this page."
        ok, message = self._on_save({"activity_enabled": bool(enabled)})
        if not ok:
            return False, message
        with self._lock:
            self._settings["activity_enabled"] = bool(enabled)
        return True, (("Activity tracking turned on. The app is "
                       "restarting to apply it, like a Settings save. "
                       "Behaviour history starts recording going "
                       "forward.")
                      if enabled else
                      ("Activity tracking turned off. The app is "
                       "restarting to apply it, like a Settings save. "
                       "Behaviour history recording stops."))

    # -- Cage objects -------------------------------------------------
    # Named objects the owner marks on a cage picture (Zones tab),
    # remembered by box + baseline signature (app/cage_objects.py).
    # Zones/activity/detection are untouched: this is a separate
    # file, a separate check, and a separate status list. The
    # model never identifies these objects — the name is the
    # owner's, the identity is the drawn box, and "moved" is a
    # patch change plus a similar patch found elsewhere, not a
    # re-identification. The panel hint says exactly that.
    def cage_objects_view(self) -> list:
        with self._lock:
            return [cage_objects.public_view(o)
                    for o in list(self._cage_objects)]

    def _cage_persist(self) -> None:
        # Never break the panel for a storage failure: a failed
        # write just means the change does not survive a restart.
        try:
            cage_objects.save(self._cage_objects_path, self._cage_objects)
        except OSError:
            pass

    def cage_save(self, name, box) -> tuple[bool, str]:
        try:
            box = cage_objects.validate_box(box)
            name = cage_objects.validate_name(name)
        except (ValueError, TypeError) as exc:
            return False, str(exc)
        with self._lock:
            frame = cage_objects.jpeg_to_frame(self._frame)
            if frame is None:
                return False, ("No picture yet — wait for a frame, "
                               "then save the object again.")
            objects, obj = cage_objects.add_object(
                list(self._cage_objects), name, box, frame)
            self._cage_objects = objects
            self._cage_persist()
            # Camera-shift reference: saving an object anchors
            # it to this view (see _capture_scene_reference).
            self._capture_scene_reference_locked()
        return True, f"Remembered “{obj['name']}” — watching its place."

    def cage_rebaseline(self, obj_id, box=None) -> tuple[bool, str]:
        with self._lock:
            frame = cage_objects.jpeg_to_frame(self._frame)
            if frame is None:
                return False, ("No picture yet — wait for a frame, "
                               "then try again.")
            # Owner-dragged box wins as before. With no box,
            # the AI checks ITSELF first (see cage_rebaseline_all
            # for the same rule): if it finds the object
            # confidently at a different box, it moves + 
            # re-baselines there, no drag needed.
            if box is None:
                current = [o for o in self._cage_objects
                           if str(o.get("id", "")) == str(obj_id)]
                if current:
                    pet_boxes = [d.get("box")
                                   for d in self._detections
                                   if d.get("box")]
                    new_box, reason = self._object_move_auto_find_locked(
                        current[0], frame, pet_boxes)
                    if new_box is not None:
                        old_obj = dict(current[0])
                        try:
                            objects, obj = cage_objects.rebaseline(
                                list(self._cage_objects), str(obj_id),
                                frame, new_box)
                        except (KeyError, ValueError) as exc:
                            return False, str(exc)
                        self._cage_objects = objects
                        self._cage_pending.pop(str(obj_id), None)
                        self._object_move_auto_undo[str(obj_id)] = {
                            "name": old_obj.get("name", ""),
                            "old_box": list(old_obj["box"]),
                            "new_box": list(new_box),
                            "old_object": old_obj}
                        self._cage_persist()
                        self._capture_scene_reference_locked()
                        return True, (f"AI found “{obj['name']}” itself "
                            "at its new place and re-baselined it "
                            "there — no drag needed. Tap Undo AI "
                            "move if the new box is wrong.")
                    if current[0].get("status") in ("moved", "not_seen"):
                        if reason == "light changed":
                            return False, (f"Light changed since "
                                f"“{current[0].get('name', '')}” was "
                                "baselined — cannot tell if it moved. "
                                "Baseline preserved, left at its old "
                                "box, not re-remembered as moved.")
                        return False, (f"AI could not find "
                            f"“{current[0].get('name', '')}” confidently "
                            f"({reason}) — left at its old box, not "
                            "re-baselined there, so it will still "
                            "show moved/not seen. Drag a new box "
                            "only for this object, if needed.")
            # False-move guard (2026-10-26 18:13, Basket of
            # supply): the old message said "new place" even
            # when the box never moved at all — a mean-colour
            # flip from light/camera/frame change is not a
            # move. Only a box that actually changed (owner
            # dragged, or the AI auto-found a new box above)
            # may be called a new place. A box that stayed
            # put is re-remembered AT ITS SAME PLACE, and it
            # the AI has learned this place, and will still show it as moved if it really moves later.
            old_box = None
            _cur = [o for o in self._cage_objects
                    if str(o.get("id", "")) == str(obj_id)]
            if _cur:
                old_box = list(_cur[0]["box"])
            _mode_changed = False
            if _cur and _cur[0].get("template"):
                try:
                    _mode_changed = bool(
                        object_move_template_mode(frame)
                        != _cur[0]["template"].get("mode"))
                except Exception:
                    _mode_changed = False
            try:
                if box is not None:
                    box = cage_objects.validate_box(box)
                objects, obj = cage_objects.rebaseline(
                    list(self._cage_objects), str(obj_id), frame, box)
            except (KeyError, ValueError) as exc:
                return False, str(exc)
            self._cage_objects = objects
            self._cage_pending.pop(str(obj_id), None)
            self._cage_persist()
            # Camera-shift reference: re-baselining an object
            # anchors it to this view (see _capture).
            self._capture_scene_reference_locked()
            if box is not None and old_box is not None \
                    and [float(v) for v in box] != [float(v) for v in old_box]:
                return True, (f"“{obj['name']}” moved to the box you "
                    "drew — learned where it is now.")
            return True, (f"“{obj['name']}” re-remembered at its same "
                "place — box did not move"
                + ("; light changed since it was baselined, so the "
                   "baseline was retaken for this light" if _mode_changed else "")
                + ". The AI has learned this place, and will still show it as moved if it really moves later.")

    def cage_rebaseline_all(self) -> tuple[bool, str]:
        """Re-baseline EVERY cage object from the latest frame.

        One tap, AI-first: for each object the AI searches
        the latest frame for its own template FIRST. If it
        finds the object confidently at a different box (strict
        auto gates), it moves the box itself there AND
        re-baselines it there — no owner drag, no separate
        re-baseline. Objects that did not move are simply
        re-baselined at their old box. An object the AI cannot
        find confidently is left at its old box and NOT
        re-baselined there (re-baselining an empty old box
        would hide the move) — it stays moved/not seen, with
        a plain reason, and a manual drag is only the fallback
        for that object. Nothing is deleted or renamed, and
        zones are never touched here.
        """
        with self._lock:
            frame = cage_objects.jpeg_to_frame(self._frame)
            if frame is None:
                return False, ("No picture yet — wait for a frame, "
                               "then try again.")
            if not self._cage_objects:
                return False, "No cage objects to re-baseline."
            pet_boxes = [d.get("box") for d in self._detections
                           if d.get("box")]
            objects = list(self._cage_objects)
            done, moved, uncertain, light_changed, same_place, skipped = [], [], [], [], [], []
            could_not_tell = []
            for obj in list(objects):
                obj_id = str(obj.get("id", ""))
                new_box, reason = self._object_move_auto_find_locked(
                    obj, frame, pet_boxes)
                if new_box is not None:
                    old_obj = dict(obj)
                    try:
                        objects, _o = cage_objects.rebaseline(
                            objects, obj_id, frame, new_box)
                    except (KeyError, ValueError):
                        skipped.append(obj.get("name", ""))
                        continue
                    self._cage_pending.pop(obj_id, None)
                    self._object_move_auto_undo[obj_id] = {
                        "name": old_obj.get("name", ""),
                        "old_box": list(old_obj["box"]),
                        "new_box": list(new_box),
                        "old_object": old_obj}
                    moved.append(obj.get("name", ""))
                    continue
                # False-move guard AND missed-move guard
                # (2026-10-26 19:05: the AI said "boxes did not
                # move" for an object that HAD moved). The
                # template search is the real check here, not
                # the mean-colour status: an object that stayed
                # "in place" by mean colour may still have
                # moved (old spot now looks similar), so an
                # in-place object is NOT re-baselined on an
                # uncertain search — that would learn the
                # WRONG place as its baseline. Only a
                # template-confirmed same box may be
                # re-remembered as unmoved. Every other
                # failure (no template, light changed,
                # not confident, occluded, search skipped
                # by a camera proposal) preserves the true
                # baseline and says plainly that the AI
                # could not tell — never "boxes did not
                # move", never a drag-first instruction.
                if reason == "same box":
                    try:
                        objects, _o = cage_objects.rebaseline(
                            objects, obj_id, frame, None)
                        self._cage_pending.pop(obj_id, None)
                        if obj.get("status") in ("moved", "not_seen"):
                            same_place.append(obj.get("name", ""))
                        else:
                            done.append(obj.get("name", ""))
                    except (KeyError, ValueError):
                        skipped.append(obj.get("name", ""))
                    continue
                if reason == "light changed":
                    light_changed.append(obj.get("name", ""))
                    continue
                could_not_tell.append(
                    (obj.get("name", ""), reason))
                continue
            if not done and not moved and not same_place and not light_changed and not uncertain and not could_not_tell:
                return False, ("No object could be re-baselined from "
                               "this picture — try again on the next frame.")
            self._cage_objects = objects
            self._cage_persist()
            # Camera-shift reference: re-baselining anchors
            # the view (see _capture_scene_reference).
            self._capture_scene_reference_locked()
        parts = []
        if moved:
            parts.append(f"AI moved {len(moved)} object(s) itself "
                         f"to their new place and re-baselined them "
                         f"there: {', '.join(moved)} — no drag needed. "
                         "Tap Undo AI move if a new box is wrong.")
        if done:
            parts.append(f"Re-remembered {len(done)} object(s) from the "
                         "latest frame — the AI found each one at its "
                         "same box, so boxes did not move.")
        if same_place:
            parts.append(f"Still in the same place (not moved) — "
                         f"baseline retaken: {', '.join(same_place)}. "
                         "The AI has learned these places, and will still show them as moved if they really move later.")
        if light_changed:
            parts.append(f"Light changed for: {', '.join(light_changed)} "
                         "— cannot tell if they moved, baseline "
                         "preserved, not re-remembered as moved.")
        if could_not_tell:
            parts.append("Could not tell for: "
                         + ", ".join(f"{n} ({r})" for n, r in could_not_tell)
                         + " — baseline preserved, not re-remembered "
                         "as unmoved. The AI did not find these "
                         "confidently, so it did not claim they "
                         "stayed put.")
        if uncertain:
            parts.append(f"Could not find confidently, left at old "
                         f"box (not re-baselined there): "
                         f"{', '.join(uncertain)} — drag a new box "
                         "only for these, if needed.")
        if skipped:
            parts.append(f"Not re-baselined: {', '.join(skipped)}.")
        return True, " ".join(parts)

    def cage_remove(self, obj_id) -> tuple[bool, str]:
        with self._lock:
            before = len(self._cage_objects)
            self._cage_objects = cage_objects.remove_object(
                list(self._cage_objects), str(obj_id))
            self._cage_pending.pop(str(obj_id), None)
            if len(self._cage_objects) == before:
                return False, "That object is already gone."
            self._cage_persist()
        return True, "Object forgotten."

    # -- Camera-shift auto-move, phase 1 -------------------------
    # Camera pan only (app/camera_shift.py). Proposed + Confirm
    # + Undo, never silent auto-adoption: a shift estimate is
    # offered as dashed zones/boxes on the new picture, and
    # nothing is saved until the owner taps Confirm. Zones and
    # boxes shift together by the same (dx, dy); object-move
    # (phase 2) is NOT built here.
    def _capture_scene_reference_locked(self) -> None:
        """Snapshot the reference from the latest frame.

        Caller holds the lock. Never raises and never fails a
        save: a missing frame just means no reference yet.
        Called ONLY from owner Save zones, owner Save /
        re-baseline of a cage object, and Confirm — never from
        a tick, so the reference cannot drift onto a moved
        view (the 1.12.37 cagePicFrameAt trap, by design).
        """
        try:
            frame = cage_objects.jpeg_to_frame(self._frame)
            if frame is None:
                return
            camera_shift.save_reference(
                self._scene_reference_dir, frame, self._frame_at)
            self._camera_shift_new_picture_at = None
        except Exception:
            pass

    def _camera_shift_view_locked(self) -> dict:
        """Status-safe camera-shift state. Lock held."""
        info = camera_shift.reference_info(
            self._scene_reference_dir)
        proposal = (dict(self._camera_shift_proposal)
                    if self._camera_shift_proposal else None)
        return {
            "has_reference": info["has_reference"],
            "reference_at": info["reference_at"],
            "reference_mode": info["reference_mode"],
            "proposal": proposal,
            "message": self._camera_shift_message,
            "message_kind": self._camera_shift_kind,
            "new_picture_at": self._camera_shift_new_picture_at,
            "reference_stale": bool(
                self._camera_shift_new_picture_at
                and (not info["has_reference"]
                     or self._camera_shift_new_picture_at
                     != info["reference_at"])),
            "can_undo": camera_shift.has_undo(
                self._scene_reference_dir),
        }

    def camera_shift_view(self) -> dict:
        """Status-safe camera-shift state for the panel."""
        with self._lock:
            return self._camera_shift_view_locked()

    def _camera_shift_check_locked(self, frame_arr) -> tuple[bool, str]:
        """Estimate + propose (or plainly fail). Lock held.

        ``frame_arr`` is the current scan frame as a numpy RGB
        array. Sets the proposal/message fields; returns
        (ok, message) where ok means a proposal is on show.
        """
        ref_gray, ref_meta = camera_shift.load_reference(
            self._scene_reference_dir)
        if ref_gray is None or ref_meta is None:
            self._camera_shift_proposal = None
            self._camera_shift_message = (
                "No reference picture yet — Save zones once on "
                "the current view, then check again.")
            self._camera_shift_kind = "cannot_follow"
            return False, self._camera_shift_message
        if frame_arr is None:
            self._camera_shift_proposal = None
            self._camera_shift_message = (
                "No picture yet — wait for a frame, then check "
                "again.")
            self._camera_shift_kind = "cannot_follow"
            return False, self._camera_shift_message
        cur_gray = camera_shift.to_gray(frame_arr)
        cur_mode = camera_shift.frame_mode(frame_arr)
        pet_boxes = [d.get("box") for d in self._detections
                       if d.get("box")]
        result = camera_shift.check_shift_with_scale(
            ref_gray, cur_gray, cur_mode,
            str(ref_meta.get("reference_mode") or cur_mode),
            pet_boxes)
        if not result["ok"]:
            self._camera_shift_proposal = None
            self._camera_shift_message = result["reason"]
            self._camera_shift_kind = (
                "no_move" if result["reason"].startswith(
                    "No camera shift found") else "cannot_follow")
            return False, result["reason"]
        proposal = camera_shift.build_proposal(
            self._resolved_zones(), list(self._cage_objects),
            result["dx_frac"], result["dy_frac"], result["peak"],
            result["residual_shifted"], result["residual_unshifted"],
            self._frame_at, scale=result.get("scale", 1.0),
            ref_gray=ref_gray, cur_gray=cur_gray,
            pet_boxes=pet_boxes)
        if proposal is None:
            self._camera_shift_proposal = None
            self._camera_shift_message = (
                "Too much of the old view left the frame to "
                "follow the move — please redraw.")
            self._camera_shift_kind = "cannot_follow"
            return False, self._camera_shift_message
        self._camera_shift_proposal = proposal
        flagged = proposal["flagged"]
        _scale = proposal.get("scale", 1.0)
        _reshaped = proposal.get("reshaped") or []
        self._camera_shift_message = (
            "Camera moved — the dashed outlines are the "
            "proposed new view. Tap “Confirm moved view” to "
            "move zones and cage objects there, or “Not right "
            "— keep old” to leave everything where it is."
            + (f" Camera also moved closer/further (about "
               f"{_scale:.2f}×) — boxes were resized, not just "
               f"shifted." if _scale and abs(_scale - 1.0) >= 0.05 else "")
            + (f" Reshaped: {', '.join(_reshaped)} — those "
               f"boxes were re-fitted around the thing in the "
               f"new picture, not just shifted. Confirm only "
               f"if the dashed boxes actually fit."
               if _reshaped else "")
            + (f" Warning: {', '.join(flagged)} would lose more "
               f"than half its area off the picture."
               if flagged else ""))
        self._camera_shift_kind = "proposal"
        return True, self._camera_shift_message

    def camera_shift_check(self) -> tuple[bool, str]:
        """Owner/manual check: run the shift estimate now."""
        with self._lock:
            frame_arr = cage_objects.jpeg_to_frame(self._frame)
            return self._camera_shift_check_locked(frame_arr)

    def camera_shift_dismiss(self) -> tuple[bool, str]:
        """Drop a proposal; nothing is saved or moved."""
        with self._lock:
            if self._camera_shift_proposal is None:
                return False, "No proposed moved view to dismiss."
            self._camera_shift_proposal = None
            self._camera_shift_message = (
                "Kept the old zones and boxes.")
            self._camera_shift_kind = "info"
        return True, "Kept the old zones and boxes."

    def camera_shift_confirm(self) -> tuple[bool, str]:
        """Confirm a proposal: shift zones via the existing
        zones_json save path, move + re-baseline cage boxes
        from the current frame at their new boxes, replace
        the reference, and keep the old state for Undo.

        The zones save goes through save_settings (the same
        on_save callback Save zones uses: Supervisor options
        write + deferred restart), so a Confirm behaves like
        any zones save. The undo snapshot is written to disk
        BEFORE the zones save, so Undo survives that restart.
        On any zones-save failure nothing else moves and the
        undo snapshot is discarded.
        """
        with self._lock:
            proposal = self._camera_shift_proposal
            frame = self._frame
            frame_at = self._frame_at
            # Effective old zones (what the drawer was showing),
            # not the raw string: a classic-seeded calibration
            # has zones_json "" but real zones, and Undo must
            # restore those, not an empty list.
            old_zones_json = zones_json_dumps(
                self._resolved_zones())
            old_objects = [dict(o) for o in self._cage_objects]
            ref_info = camera_shift.reference_info(
                self._scene_reference_dir)
        if proposal is None:
            return False, ("No proposed moved view to confirm — "
                           "check again first.")
        if frame is None:
            return False, ("No picture yet — wait for a frame, "
                           "then confirm again.")
        try:
            shifted_zones = parse_zones_json(
                json.dumps(proposal["zones"]))
        except (ConfigError, ValueError, TypeError) as exc:
            return False, f"Proposed zones are not valid: {exc}"
        zones_json = json.dumps(shifted_zones)
        if not camera_shift.save_undo(
                self._scene_reference_dir, old_zones_json,
                old_objects, ref_info["reference_at"],
                ref_info["reference_mode"]):
            return False, ("Could not keep the old view for "
                           "Undo — nothing was moved.")
        ok, save_message = self.save_settings(
            {"zones_json": zones_json})
        if not ok:
            camera_shift.clear_undo(self._scene_reference_dir)
            return False, save_message
        frame_arr = cage_objects.jpeg_to_frame(frame)
        with self._lock:
            moved, skipped = [], []
            if frame_arr is not None:
                objects = list(self._cage_objects)
                proposed_by_id = {
                    b["id"]: b["box"]
                    for b in proposal["boxes"]}
                for obj in list(objects):
                    new_box = proposed_by_id.get(
                        str(obj.get("id", "")))
                    if new_box is None:
                        continue
                    try:
                        objects, _o = cage_objects.rebaseline(
                            objects, str(obj.get("id", "")),
                            frame_arr, new_box)
                        moved.append(obj.get("name", ""))
                    except (KeyError, ValueError):
                        skipped.append(obj.get("name", ""))
                self._cage_objects = objects
                self._cage_persist()
                camera_shift.save_reference(
                    self._scene_reference_dir, frame_arr,
                    frame_at)
            self._camera_shift_proposal = None
            self._camera_shift_message = (
                "Moved view confirmed — zones and cage objects "
                "shifted to the new view. The old view is kept "
                "for one-tap Undo.")
            self._camera_shift_kind = "info"
        message = (f"Moved view confirmed — {len(shifted_zones)} "
                   f"zone(s) and {len(moved)} object(s) shifted "
                   f"to the new view. {save_message}")
        if skipped:
            message += (" Not re-baselined: " + ", ".join(skipped)
                        + " — drag a new box for each, then "
                        "re-baseline it.")
        return True, message

    # -- Zones manual picture (fix for 2026-10-26 17:56) --------
    # Update picture used to change only a client message: the
    # drawer swapped to liveframe.jpg, then the very next tick
    # rebuilt it from zones_canvas — which in HTTP-JPEG mode is
    # always the newest snapshot — and on reload it was the
    # Oct 24 snapshot again. The live still is now SAVED to
    # disk (zones_picture.jpg + zones_picture.json, beside the
    # cage-objects file in the share dir, so it survives a
    # restart), served back as /saved-zones-picture.jpg, and
    # status() reports it as the zones canvas until the next
    # Update picture replaces or clears it. It never moves a
    # zone/box and never touches detection, Learn, or MQTT.
    def _zones_picture_paths(self) -> tuple[str, str]:
        d = self._scene_reference_dir
        return (os.path.join(d, "zones_picture.jpg"),
                os.path.join(d, "zones_picture.json"))

    def zones_picture_info(self) -> dict | None:
        jpg, meta_path = self._zones_picture_paths()
        try:
            if not os.path.isfile(jpg):
                return None
            with open(meta_path, encoding="utf-8") as fh:
                meta = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(meta, dict) or meta.get("source") != "live":
            return None
        return {"source": "manual", "snapshot": None,
                "frame_at": meta.get("frame_at"),
                "live_available": True}

    def zones_picture_bytes(self) -> bytes | None:
        if self.zones_picture_info() is None:
            return None
        try:
            with open(self._zones_picture_paths()[0], "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def zones_picture_save_live(self) -> tuple[bool, str | None]:
        """Freeze the current live frame and save it as the
        Zones picture. Returns (ok, frame_at). No freeze, no
        save — never a faked or snapshot picture dressed up
        as a live still."""
        data, _fid = self.freeze_live_frame()
        if data is None:
            return False, None
        frame_at = self._frame_at
        jpg, meta_path = self._zones_picture_paths()
        try:
            os.makedirs(self._scene_reference_dir, exist_ok=True)
            tmp = jpg + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(data)
            os.replace(tmp, jpg)
            meta = {"source": "live", "frame_at": frame_at,
                    "saved_at": datetime.now().astimezone().isoformat()}
            tmp = meta_path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(meta, fh, indent=2)
            os.replace(tmp, meta_path)
        except OSError:
            return False, None
        return True, frame_at

    def zones_picture_clear(self) -> bool:
        for path in self._zones_picture_paths():
            try:
                if os.path.isfile(path):
                    os.remove(path)
            except OSError:
                return False
        return True

    def zones_picture_anchor_reference(self) -> tuple[bool, str]:
        """Anchor the AI scene reference to the SAVED Zones
        picture's frame (the current scan frame at pin time).
        Called ONLY from an explicit Zones Update picture tap,
        AFTER the shift check has run against the old
        reference — so a proposal computed from the old view
        is still on show and Confirm still works. Anchoring
        alone never moves a zone or cage box; it only means
        future shift / object checks compare against this new
        picture instead of the old (e.g. 15:50) reference.
        The pending new-picture flag clears, because the
        reference now matches the new picture."""
        frame = None
        try:
            frame = cage_objects.jpeg_to_frame(self._frame)
        except Exception:
            frame = None
        if frame is None:
            return False, ("AI reference NOT updated — no "
                "current frame to anchor it to. Save zones on "
                "this new picture to anchor it.")
        info = self.zones_picture_info()
        reference_at = (info.get("frame_at") if info else None) \
            or self._frame_at
        try:
            ok = camera_shift.save_reference(
                self._scene_reference_dir, frame, reference_at)
        except Exception:
            ok = False
        if not ok:
            return False, ("AI reference NOT updated — the new "
                "picture could not be saved as the reference. "
                "Save zones on this new picture to anchor it.")
        with self._lock:
            self._camera_shift_new_picture_at = None
        return True, ("AI reference updated to this new picture"
            + (f" ({reference_at})." if reference_at else "."))

    def camera_shift_new_picture(self, picture_at) -> tuple[bool, str]:
        """Record that Update picture got a NEW picture.

        Server-side knowledge only: it records the new picture's
        time/label and reports whether the AI reference still
        matches it. It NEVER overwrites scene_reference, never
        moves zones/boxes, never clears a proposal or Undo.
        If the owner then taps Save zones, _capture_scene_
        reference_locked anchors the reference to the current
        view and clears this pending flag; if they tap Check
        if camera moved, the shift estimate still compares
        the current frame against the OLD reference, so a
        proposal can still be offered and Confirmed.
        """
        with self._lock:
            picture_at = (str(picture_at or "").strip() or None)
            self._camera_shift_new_picture_at = picture_at
            info = camera_shift.reference_info(
                self._scene_reference_dir)
            if not info["has_reference"]:
                return True, ("New picture noted — AI has no "
                    "reference yet. Save zones once on this new "
                    "picture to anchor the AI to it; until then "
                    "auto-move cannot propose a shift.")
            if picture_at and picture_at != info["reference_at"]:
                return True, ("New picture noted — AI reference "
                    "is still from "
                    + str(info["reference_at"])
                    + ". Tap Check if camera moved to propose a "
                    "shift, or Save zones to anchor the AI to "
                    "this new picture (old zones/boxes stay "
                    "until you confirm a shift).")
            return True, ("New picture noted — it matches the "
                          "AI reference.")

    def camera_shift_undo(self) -> tuple[bool, str]:
        """Restore the pre-Confirm zones, boxes and reference.

        One-tap, single use: the undo snapshot is consumed
        whether the restore succeeds or not after the zones
        save, so a second Undo cannot re-apply a stale view.
        """
        undo = camera_shift.load_undo(self._scene_reference_dir)
        if undo is None:
            return False, "No moved view to undo."
        ok, save_message = self.save_settings(
            {"zones_json": str(undo.get("zones_json") or "")})
        if not ok:
            return False, save_message
        with self._lock:
            try:
                objects = undo.get("objects") or []
                self._cage_objects = [dict(o) for o in objects]
                self._cage_persist()
            except Exception:
                pass
            camera_shift.restore_reference_from_undo(
                self._scene_reference_dir)
            camera_shift.clear_undo(self._scene_reference_dir)
            self._camera_shift_new_picture_at = None
            self._camera_shift_proposal = None
            self._camera_shift_message = (
                "Undid the last moved view — the old zones, "
                "boxes and reference are back.")
            self._camera_shift_kind = "info"
        return True, ("Undid the last moved view — the old "
                      f"zones, boxes and reference are back. "
                      f"{save_message}")

    # -- Object-move auto-move, phase 2 --------------------------
    # Template-based, one cage object at a time (see
    # app/object_move.py). Proposed + Confirm, never silent:
    # a proposal is a dashed box on the Cage picture plus
    # per-object Confirm / Not right buttons. Confirm moves
    # that object's box to the proposed box and re-baselines
    # it (fresh template); Dismiss keeps the old box. Zones
    # are NEVER touched by an object move. Camera-shift
    # proposals take precedence: while one is on show,
    # object-move search is skipped (a camera pan makes
    # every object look moved).
    def _object_move_view_locked(self) -> dict:
        """Status-safe object-move state. Lock held."""
        return {
            "proposals": [dict(v)
                          for v in self._object_move_proposals.values()],
            "messages": dict(self._object_move_messages),
            "auto_moved": [{"id": oid, "name": v["name"],
                            "old_box": list(v["old_box"]),
                            "new_box": list(v["new_box"])}
                           for oid, v in
                           self._object_move_auto_undo.items()],
        }

    def object_move_view(self) -> dict:
        """Status-safe object-move state for the panel."""
        with self._lock:
            return self._object_move_view_locked()

    def _object_move_search_locked(self, frame_arr) -> None:
        """Search moved/not_seen objects on ``frame_arr``.

        Caller holds the lock for the state reads/writes
        below; the search itself is pure numpy/PIL. A
        candidate seen twice in a row (same_candidate)
        becomes a proposal; a failed search sets a plain
        "new place not certain" message and moves nothing.
        """
        if frame_arr is None or self._camera_shift_proposal is not None:
            return
        pet_boxes = [d.get("box") for d in self._detections
                       if d.get("box")]
        try:
            cur_mode = object_move_template_mode(frame_arr)
        except Exception:
            cur_mode = None
        for obj in list(self._cage_objects):
            obj_id = str(obj.get("id", ""))
            if obj.get("status") not in ("moved", "not_seen"):
                continue
            if obj_id in self._object_move_proposals:
                continue
            template = obj.get("template")
            if not template or not template.get("gray16"):
                self._object_move_messages[obj_id] = (
                    "No template yet — re-baseline this object "
                    "once, then it can be followed when it moves.")
                continue
            if cur_mode and template.get("mode") and template.get("mode") != cur_mode:
                self._object_move_messages[obj_id] = (
                    "Light changed since this object was "
                    "baselined (day vs night) — re-baseline it "
                    "in this light before it can be followed.")
                continue
            try:
                result = object_move.search_object(
                    frame_arr, template, obj["box"], pet_boxes)
            except Exception:
                continue
            if result.get("box") is None:
                self._object_move_pending.pop(obj_id, None)
                self._object_move_messages[obj_id] = (
                    "New place not certain — drag a new box "
                    "for this object, then re-baseline it."
                    if result.get("reason") == "new place not certain"
                    else str(result.get("reason") or "New place not certain."))
                continue
            prev = self._object_move_pending.get(obj_id)
            if prev and object_move.same_candidate(prev["box"], result["box"]):
                count = prev["count"] + 1
            else:
                count = 1
            if count >= 2:
                self._object_move_pending.pop(obj_id, None)
                self._object_move_proposals[obj_id] = {
                    "id": obj_id, "name": str(obj.get("name", "")),
                    "box": [float(v) for v in result["box"]],
                    "score": float(result["score"]),
                    "margin": float(result["margin"]),
                    "scale": result["scale"],
                }
                self._object_move_messages.pop(obj_id, None)
            else:
                self._object_move_pending[obj_id] = {
                    "box": [float(v) for v in result["box"]],
                    "count": count}
                self._object_move_messages[obj_id] = (
                    "May have moved here — checking again on "
                    "the next scan before proposing it.")

    def _object_move_auto_find_locked(self, obj, frame_arr,
                                        pet_boxes) -> tuple:
        """Explicit Re-baseline only: search for ``obj`` itself.

        Caller holds the lock. Returns (new_box, reason):
        new_box is a DIFFERENT box found with the strict auto
        gates (score >= AUTO_SCORE_MIN, margin >=
        AUTO_MARGIN_MIN), or None with a plain reason. A
        camera-shift proposal on show, a missing template, a
        day/IR mode change, or an occluded old box all return
        None — the caller then leaves the box alone (see
        cage_rebaseline_all), never guesses. A box that is
        already where the template is (same_candidate) is
        also None: that object did not move.
        """
        if self._camera_shift_proposal is not None:
            return None, "camera proposal on show"
        template = obj.get("template")
        if not template or not template.get("gray16"):
            return None, "no template yet"
        try:
            cur_mode = object_move_template_mode(frame_arr)
        except Exception:
            cur_mode = None
        if (cur_mode and template.get("mode")
                and template.get("mode") != cur_mode):
            return None, "light changed"
        try:
            result = object_move.search_object(
                frame_arr, template, obj["box"], pet_boxes)
        except Exception:
            return None, "search failed"
        if result.get("box") is None:
            return None, str(result.get("reason") or "not certain")
        if object_move.same_candidate(obj["box"], result["box"]):
            return None, "same box"
        if (float(result["score"]) < object_move.AUTO_SCORE_MIN
                or float(result["margin"]) < object_move.AUTO_MARGIN_MIN):
            return None, "not confident enough"
        return [float(v) for v in result["box"]], ""

    def object_move_undo_auto(self, obj_id: str) -> tuple[bool, str]:
        """Undo one AI auto-move: restore the old box + baseline."""
        with self._lock:
            saved = self._object_move_auto_undo.pop(str(obj_id), None)
            if saved is None:
                return False, "No AI move to undo for that object."
            old = dict(saved["old_object"])
            self._cage_objects = [
                old if str(o.get("id", "")) == str(obj_id) else o
                for o in self._cage_objects]
            self._cage_pending.pop(str(obj_id), None)
            self._object_move_pending.pop(str(obj_id), None)
            self._object_move_proposals.pop(str(obj_id), None)
            self._cage_persist()
            name = saved.get("name", "")
        return True, (f"AI move undone for {name} — old box restored.")

    def object_move_check(self) -> tuple[bool, str]:
        """Owner/manual check: search moved objects now."""
        with self._lock:
            frame_arr = cage_objects.jpeg_to_frame(self._frame)
            before = len(self._object_move_proposals)
            self._object_move_search_locked(frame_arr)
            after = len(self._object_move_proposals)
        if after > before:
            return True, ("Object move proposed — dashed box on "
                          "the Cage picture. Tap Confirm moved box "
                          "for that object, or Not right to keep "
                          "the old box.")
        msgs = self._object_move_messages
        if msgs:
            return False, "; ".join(
                f"{o.get('name', '')}: {msgs.get(str(o.get('id', '')), '')}"
                for o in self._cage_objects
                if str(o.get("id", "")) in msgs) or "No object move found."
        return False, "No moved object to follow right now."

    def object_move_confirm(self, obj_id: str) -> tuple[bool, str]:
        """Confirm one proposal: move + re-baseline that object."""
        with self._lock:
            proposal = self._object_move_proposals.get(str(obj_id))
            frame_arr = cage_objects.jpeg_to_frame(self._frame)
            if proposal is None:
                return False, "No proposed moved box for that object."
            if frame_arr is None:
                return False, "No picture yet — wait for a frame, then confirm again."
            try:
                objects, _o = cage_objects.rebaseline(
                    list(self._cage_objects), str(obj_id), frame_arr,
                    proposal["box"])
            except (KeyError, ValueError) as exc:
                return False, str(exc)
            self._cage_objects = objects
            self._cage_persist()
            self._cage_pending.pop(str(obj_id), None)
            self._object_move_pending.pop(str(obj_id), None)
            self._object_move_proposals.pop(str(obj_id), None)
            self._object_move_messages.pop(str(obj_id), None)
            name = proposal.get("name", "")
        return True, (f"Moved box confirmed for {name} — it is now "
                      "in place at its new box.")

    def object_move_dismiss(self, obj_id: str) -> tuple[bool, str]:
        """Dismiss one proposal; the old box stays."""
        with self._lock:
            if str(obj_id) not in self._object_move_proposals:
                return False, "No proposed moved box for that object."
            self._object_move_proposals.pop(str(obj_id), None)
            self._object_move_pending.pop(str(obj_id), None)
            self._object_move_messages[str(obj_id)] = "Kept the old box."
        return True, "Kept the old box."

    # -- Object suggester -------------------------------------------
    # YOLOX-Nano, COCO bowl only, suggestion only. See
    # app/object_suggest.py for the full contract. This method
    # never renames, moves, deletes or re-baselines an object,
    # never touches dragon detection/presence/MQTT, and never
    # runs from update()/status() — only on an explicit tap.
    def object_suggestions_view(self) -> list:
        with self._lock:
            return [dict(s) for s in self._object_suggest_cache]

    def object_suggest(self, now: float | None = None) -> tuple[bool, str]:
        import time as _time
        now = _time.monotonic() if now is None else float(now)
        with self._lock:
            if (self._object_suggest_last
                    and now - self._object_suggest_last
                    < object_suggest.MIN_RUN_INTERVAL_S):
                return True, ("Checked recently — showing the last "
                              "suggestions. Wait 30 seconds to check again.")
            frame = self._frame
            objects = list(self._cage_objects)
        if frame is None:
            return False, ("No picture yet — wait for a frame, "
                           "then tap Check objects again.")
        arr = cage_objects.jpeg_to_frame(frame)
        if arr is None:
            return False, ("That picture could not be read — "
                           "try again on the next frame.")
        session = self._object_suggest_session
        if session is None:
            try:
                session = object_suggest.load_session(
                    self._object_suggest_model_path)
            except RuntimeError as exc:
                with self._lock:
                    self._object_suggest_message = str(exc)
                return False, str(exc)
            with self._lock:
                self._object_suggest_session = session
        try:
            detections = object_suggest.run_session(session, arr)
        except Exception as exc:
            return False, f"Object check failed: {exc}"
        suggestions = object_suggest.suggest_for_objects(detections, objects)
        if suggestions:
            message = ("Suggestion only — not confirmed. "
                       f"{len(suggestions)} object(s) may be dishes "
                       "(bowl). Nothing was renamed or moved, and "
                       "bowl detection is unproven on a real cage "
                       "frame until you test it here.")
        else:
            message = ("No bowl suggestion in any drawn object. "
                       "Rocks, basket, branch and cinder blocks "
                       "have no AI class here and stay "
                       "drawn-baseline only.")
        with self._lock:
            self._object_suggest_cache = suggestions
            self._object_suggest_last = now
            self._object_suggest_runs += 1
            self._object_suggest_message = message
        return True, message

    def learn_prepare(self) -> tuple[bool, str]:
        state = learn.load_state(self._learn_state_path)
        _base, package_dir, watermark_path = learn.learn_paths(
            self._learn_state_path)
        try:
            report = learn.merge_lessons(
                self.feedback_root, package_dir,
                watermark_path=watermark_path)
        except FileNotFoundError:
            return False, ("No lessons filed yet — teach the AI "
                           "first (boxed answers are the training "
                           "signal).")
        except Exception as exc:  # noqa: BLE001 - surfaced, no key
            return False, f"Package failed: {exc}"
        # v1.12.25 double-Prepare trap: a second Prepare merges
        # zero new lessons (the watermark already advanced) and
        # used to overwrite a good package with merged=0, so the
        # next Start failed "no new lessons to train on". Keep
        # the previous good package instead, and say so.
        old_pkg = state.get("package") if isinstance(
            state.get("package"), dict) else None
        old_good = bool(
            old_pkg and state.get("status") == "prepared"
            and int(old_pkg.get("merged") or 0) > 0
            and os.path.isfile(os.path.join(package_dir, "data.yaml")))
        if len(report["merged"]) == 0 and old_good:
            with self._lock:
                # Status/package intentionally untouched: the
                # previous package is still the staged one.
                learn.save_state(self._learn_state_path, state)
            return True, (
                f"No new lessons since the last package — keeping "
                f"the previous package ({old_pkg['merged']} lessons over "
                f"{len(old_pkg.get('days') or [])} days, "
                f"{old_pkg.get('rebox_queue', 0)} waiting to be re-boxed). "
                "Tap Start retrain to train on Kaggle's GPU (learning must be "
                "on first). Nothing has been uploaded or trained yet.")
        if len(report["merged"]) == 0:
            # No good package to keep: do not pretend a 0-lesson
            # package is ready — Start would only fail on it.
            return False, (
                "No new lessons could be staged — teach the AI first "
                "(boxed answers are the training signal), or re-box "
                "a 'yes' answer, then Prepare again.")
        with self._lock:
            state["status"] = "prepared"
            state["package"] = {
                "merged": len(report["merged"]),
                "skipped": len(report["skipped"]),
                "rebox_queue": len(report["rebox_queue"]),
                "days": report["days"],
                "split_days": report["split_days"],
                "per_class_merged": report.get("per_class_merged", {}),
                "per_class_by_split": report.get("per_class_by_split", {}),
                "populated_classes": report.get("populated_classes", []),
                "out_dir": package_dir,
            }
            learn.save_state(self._learn_state_path, state)
        _pc = ", ".join(
            f"{c} {n}" for c, n in
            sorted(report.get("per_class_merged", {}).items(),
                   key=lambda kv: learn.CLASS_INDEX.get(kv[0], 99)))
        return True, (
            f"Package ready: {len(report['merged'])} lessons over "
            f"{len(report['days'])} days "
            f"({len(report['rebox_queue'])} waiting to be re-boxed). "
            + (f"Per class: {_pc}. " if _pc else "")
            + "Tap Start retrain to train on Kaggle's GPU (learning must be "
            "on first). Nothing has been uploaded or trained yet.")

    def learn_approve(self) -> tuple[bool, str]:
        state = learn.load_state(self._learn_state_path)
        cand = state.get("candidate") or {}
        if not (cand.get("path") and cand.get("sha256")
                and cand.get("run_name")):
            return False, ("No trained candidate yet — start a "
                           "retrain cycle first; nothing installed.")
        # Promotion safety (v1.12.34): a candidate is only
        # approvable with a class set, and that set must
        # match the gate report's populated set when one is
        # recorded. A stale candidate from an earlier cycle —
        # or a candidate staged before class sets existed —
        # is refused, never silently installed, or object
        # work could be discarded by approving a dragon-only
        # candidate after an object cycle (and vice versa).
        cand_classes = cand.get("classes")
        if (not isinstance(cand_classes, list) or not cand_classes
                or any(c not in learn.CLASSES for c in cand_classes)):
            return False, ("This candidate has no class set recorded "
                           "— re-run the retrain cycle so the gate "
                           "records which classes it covers; "
                           "nothing installed.")
        gate = state.get("gate_report") or {}
        gate_checks = gate.get("checks") or {}
        gate_populated = gate_checks.get("populated_classes")
        if (isinstance(gate_populated, list) and gate_populated
                and sorted(gate_populated) != sorted(cand_classes)):
            return False, (
                "Candidate class set does not match the gate "
                f"report (candidate {sorted(cand_classes)}, gate "
                f"{sorted(gate_populated)}) — re-run the cycle; "
                "nothing installed.")
        if self._on_save is None:
            return False, "Approve cannot save from this page."
        try:
            installed = learn.install_candidate(
                cand["path"], cand["sha256"],
                self._model_dir, cand["run_name"],
                classes=list(cand_classes))
        except (ValueError, OSError) as exc:
            return False, f"Install refused: {exc}"
        ok, message = self._on_save({
            "model_path": installed["model_path"],
            "model_sha256": installed["model_sha256"]})
        if not ok:
            return False, message
        with self._lock:
            # Previous model = whatever was running BEFORE this
            # install (captured before the settings are overwritten).
            prev_model = {
                "model_path": str(self._settings.get("model_path") or ""),
                "model_sha256": str(
                    self._settings.get("model_sha256") or ""),
                "classes": list(
                    (state.get("promoted_model") or {}).get("classes") or []),
            }
            self._settings["model_path"] = installed["model_path"]
            self._settings["model_sha256"] = installed["model_sha256"]
            state["previous_model"] = prev_model
            state["promoted_model"] = {
                "model_path": installed["model_path"],
                "model_sha256": installed["model_sha256"],
                "classes": list(cand_classes),
                "model_version": installed.get(
                    "model_version") or cand.get("model_version") or "",
            }
            state["status"] = "promoted"
            state["candidate"] = None
            learn.save_state(self._learn_state_path, state)
        return True, (
            f"New model promoted ({', '.join(cand_classes)}). "
            "The app is restarting to apply it, like a Settings save.")

    def learn_reject(self) -> tuple[bool, str]:
        state = learn.load_state(self._learn_state_path)
        with self._lock:
            state["candidate"] = None
            state["gate_report"] = None
            state["status"] = "refused"
            learn.save_state(self._learn_state_path, state)
        return True, ("Candidate rejected — nothing installed, "
                      "the running model stays.")

    def learn_rollback(self) -> tuple[bool, str]:
        state = learn.load_state(self._learn_state_path)
        prev = learn.rollback_options(state)
        if prev is None:
            return False, ("Nothing to roll back to — no previous "
                           "model was kept.")
        if self._on_save is None:
            return False, "Roll back cannot save from this page."
        current = {
            "model_path": str(self._settings.get("model_path") or ""),
            "model_sha256": str(self._settings.get("model_sha256") or ""),
        }
        ok, message = self._on_save(prev)
        if not ok:
            return False, message
        with self._lock:
            self._settings["model_path"] = prev["model_path"]
            self._settings["model_sha256"] = prev["model_sha256"]
            state["previous_model"] = current
            state["status"] = "rolled_back"
            learn.save_state(self._learn_state_path, state)
        _prev_classes = prev.get("classes") or []
        _named = (f"Rolled back to the previous model "
                  f"({', '.join(_prev_classes)}). " if _prev_classes
                  else "Rolled back to the previous model. ")
        return True, (_named + "The app is restarting to apply it, "
                      "like a Settings save.")

    def install_windows_model(self, job: str, camera: str = "primary") -> tuple[bool, str]:
        runner = self.standalone_trainer
        if runner is None or self._on_save is None:
            return False, "A paired trainer and writable settings are required."
        try:
            if camera == "secondary" and not self._settings.get("secondary_camera_entity"):
                raise ValueError("Set the secondary camera before installing its model.")
            installed = runner.download_model(job, self._model_dir, camera,
                                              secondary_entity=self._settings.get("secondary_camera_entity") or "")
        except (ImportError, OSError, ValueError) as exc:
            return False, f"Windows model import failed: {exc}"
        prefix = "secondary_" if camera == "secondary" else ""
        options = {
            prefix + "model_path": installed["model_path"],
            prefix + "model_sha256": installed["model_sha256"],
        }
        if camera == "primary":
            options["labelmap_path"] = installed["labelmap_path"]
        return self._on_save(options)

    def learn_start_cycle(self) -> tuple[bool, str]:
        """Trigger a retrain cycle via the worker's starter.
        Returns at once — the cycle runs in the worker's
        background thread for as long as Kaggle takes, and
        its result lands in learn state (and the Learn
        section) when it finishes. Without a starter (panel
        without a worker), it refuses instead of pretending
        to start anything."""
        if self.standalone_trainer is not None:
            secondary = self._settings.get("secondary_camera_entity") or ""
            cameras = ("primary", "secondary") if secondary else ("primary",)
            return self.standalone_trainer.start(self.feedback_root, feedback.list_lessons,
                                                camera_lessons=cameras, secondary_entity=secondary)
        starter = self._learn_cycle_starter
        if starter is None:
            return False, ("Retrain cannot start from this panel — "
                           "no worker is attached.")
        return starter()

    def add_event(self, kind: str, cls: str, at: str,
                  snapshot: str | None = None) -> None:
        with self._lock:
            self._events.append({
                "kind": kind,
                "class": cls,
                "at": at,
                "snapshot": os.path.basename(snapshot) if snapshot else None,
            })

    # Sentinel for update(candidate=...): "not passed" must not
    # clear the candidate a previous cycle set, while an explicit
    # candidate=None (a cycle with no candidate, or a failed
    # fetch) must.
    _CANDIDATE_UNSET = object()
    # Same sentinel discipline for update(camera_error=...):
    # "not passed" must not clear the error a failed cycle set,
    # while an explicit camera_error=None (a good frame) must.
    _CAMERA_ERROR_UNSET = object()
    # Same sentinel discipline for update(detections=...).
    _DETECTIONS_UNSET = object()
    # Same sentinel discipline for update(frame_source=...) /
    # update(frame_entity=...): "not passed" (a failed cycle)
    # must not clear the source the last good frame came from,
    # while an explicit value (a good frame) must set it.
    _FRAME_SOURCE_UNSET = object()
    _FRAME_ENTITY_UNSET = object()
    # Same sentinel discipline for the camera status
    # (v1.10.4): "not passed" keeps the last reported
    # state, while an explicit value (every worker cycle
    # passes one) sets it — including a zero failure
    # count, which means "receiving frames".
    _CAMERA_UNSET = object()
    # Same sentinel discipline for the audio state
    # (v1.11.0): "not passed" keeps the last reported
    # audio state, while an explicit value sets it —
    # including an explicit None, which clears it.
    _AUDIO_UNSET = object()

    def attach_tracker(self, tracker) -> None:
        """v1.10.0: the activity tracker for history/feeding."""
        with self._lock:
            self._tracker = tracker

    def set_diagnostics_provider(self, provider) -> None:
        """v1.10.0: callable returning Worker.run_diagnostics()."""
        with self._lock:
            self._diagnostics_provider = provider

    def set_test_connection(self, fn) -> None:
        """v1.10.0: callable returning Worker.test_camera_connection()."""
        with self._lock:
            self._test_connection = fn

    def set_learn_cycle_starter(self, fn) -> None:
        """v1.12.9: callable starting a retrain cycle in the
        worker (Worker.start_learn_cycle). The panel itself
        never holds the real Kaggle key, so it cannot run a
        cycle — it only triggers the worker's starter."""
        with self._lock:
            self._learn_cycle_starter = fn

    def run_diagnostics(self) -> dict:
        """Run all checks via the provider; caches the last run."""
        provider = self._diagnostics_provider
        if provider is None:
            return {"checks": [], "summary": "diagnostics not available",
                    "at": None}
        try:
            result = provider()
        except Exception:
            return {"checks": [], "summary": "diagnostics failed to run",
                    "at": None}
        if isinstance(result, dict) and result.get("checks") is not None:
            with self._lock:
                self._diagnostics_last = result
            return result
        return {"checks": [], "summary": "diagnostics not available",
                "at": None}

    def test_connection(self) -> dict:
        """Test the chosen inference source via the worker callable."""
        fn = self._test_connection
        if fn is None:
            return {"ok": False,
                    "detail": "Test connection is not available — "
                              "no worker is attached to this panel.",
                    "cameras": []}
        try:
            result = fn()
        except Exception as exc:
            return {"ok": False, "detail": f"Test failed: {exc}",
                    "cameras": []}
        return result if isinstance(result, dict) else {
            "ok": False, "detail": "Test returned an unexpected result.",
            "cameras": []}

    def pet_display(self, cap: bool = False) -> str:
        """Display name for the animal in panel copy
        (v1.12.56): the installer's pet_name when set,
        otherwise a generic phrase — "your pet", or
        "Your pet" with cap=True."""
        if self._pet_name:
            return self._pet_name
        return "Your pet" if cap else "your pet"

    def confirm_feeding(self, event_id, verdict: str) -> tuple[bool, str]:
        """v1.10.0: confirm/correct a possible-feeding event."""
        if self._tracker is None:
            return False, "Feeding events are not available — activity tracking is off."
        try:
            event_id = int(event_id)
        except (TypeError, ValueError):
            return False, "That feeding event could not be found."
        ok = self._tracker.confirm_event(event_id, verdict)
        if not ok:
            return False, "That feeding event could not be found, or the answer was not yes/no."
        return True, "Saved — thank you, that helps the AI learn."

    def behaviour_history(self) -> dict:
        """v1.10.0: hourly + trend + timeline for the panel/report."""
        if self._tracker is None:
            return {"hourly": [], "trend": [], "timeline": [],
                    "feeding_events": [], "handling_events": [],
                    "zones_defined": {"basking": False, "hide": False,
                                      "feed": False}}
        try:
            cls = "bearded_dragon"
            timeline = self._tracker.timeline(cls, limit=20)
            return {
                "hourly": self._tracker.hourly_summary(cls),
                "trend": self._tracker.daily_trend(cls, days=7),
                "timeline": timeline,
                # v1.12.65: which classic zones actually exist on
                # this install, so the displays can show a column
                # only for a defined zone and name an undefined
                # one in words instead of printing a fake 0.0.
                "zones_defined": {
                    "basking": self._tracker.basking_zone is not None,
                    "hide": self._tracker.hide_zone is not None,
                    "feed": self._tracker.feed_zone is not None,
                },
                "feeding_events": [
                    e for e in self._tracker.timeline(cls, limit=50)
                    if e.get("type") == "feeding_possible"][:10],
                # Handling / noise events (v1.11.0): the same
                # timeline, filtered to the audio events.
                "handling_events": [
                    e for e in timeline
                    if e.get("type") in ("handling_possible",
                                         "noise_heard")],
            }
        except Exception:
            return {"hourly": [], "trend": [], "timeline": [],
                    "feeding_events": [], "handling_events": [],
                    "zones_defined": {"basking": False, "hide": False,
                                      "feed": False}}

    def diagnostics_report(self) -> str:
        """Plain-text diagnostics report (v1.10.0)."""
        out = ["Bearded Dragon Detector — diagnostics report",
               "Generated: " + datetime.now().astimezone().isoformat()]
        result = self.run_diagnostics()
        out.append("Summary: " + str(result.get("summary") or "not available"))
        checks = result.get("checks") or []
        if not checks:
            out.append("No checks ran — diagnostics is not available "
                       "in this run.")
        for check in checks:
            out.append(f"- {check.get('label')}: {check.get('status')} — "
                       f"{check.get('detail')}")
        st = self.status()
        audio = st.get("audio") or {}
        out.append("")
        out.append("Audio & handling: listening "
                   + ("on" if audio.get("enabled") else "off")
                   + ", status " + str(audio.get("status") or "off")
                   + (", last RMS " + format(float(audio.get("last_rms")), ".4f") if audio.get("last_rms") is not None else ", no RMS yet")
                   + ", windows " + str(audio.get("windows") if audio.get("windows") is not None else "unknown")
                   + ", ffmpeg alive " + ("yes" if audio.get("ffmpeg_alive") else "no")
                   + " — no audio is recorded or stored.")
        out.append("")
        out.append("Frame source history:")
        hist = list(self._source_history)
        if not hist:
            out.append("No frame source change has been recorded yet.")
        for entry in hist:
            out.append(f"- {entry.get('at')}: {entry.get('from')} -> "
                       f"{entry.get('to')} ({entry.get('reason')})")
        out.append("")
        out.append("Camera observations are not a veterinary diagnosis.")
        return "\n".join(out) + "\n"


    def crash_report_list(self) -> list:
        """Crash/diagnostic files by name, size and time only.

        Never file contents — a crash file's contents are not
        proven secret-free, so the hub lists existence only.
        """
        if not self._crash_log_dir:
            return []
        try:
            names = sorted(os.listdir(self._crash_log_dir))
        except OSError:
            return []
        out = []
        for name in names:
            if not (name.startswith("crash_")
                    and (name.endswith(".log")
                         or name.endswith(".reported"))):
                continue
            try:
                info = os.stat(os.path.join(self._crash_log_dir, name))
                modified = datetime.fromtimestamp(
                    info.st_mtime).astimezone().isoformat()
                size = int(info.st_size)
            except OSError:
                continue
            out.append({"name": name, "size": size,
                        "modified": modified})
        return out

    def _crash_reports_section(self) -> str:
        """Crash/diagnostic files by name, size and time only.

        Never contents — a crash file's contents are not proven
        secret-free, so the bundle lists existence only, exactly
        as the old hub crash card did.
        """
        listing = self.crash_report_list()
        if not listing:
            return ("No crash reports on disk.\n")
        return "\n".join(
            f"{c.get('name')} — {c.get('size')} bytes, "
            f"{c.get('modified')}" for c in listing) + "\n"

    def record_live_event(self, kind: str, detail: str = "") -> None:
        """Append one live-feed event to the in-app ring (max 200).

        Kinds are a closed set from the panel/worker transitions;
        /api/live-event enforces the same set. Detail is capped
        so one event can never bloat the bundle.
        """
        if kind not in ("source-history", "camera", "stale",
                        "rtsp-reconnect", "http-jpeg-error",
                        "hero-promote", "live-error", "live-ended",
                        "live-parser-start", "live-parser-error"):
            return
        with self._lock:
            self._live_events.append({
                "at": datetime.now().astimezone().isoformat(),
                "kind": str(kind),
                "detail": str(detail or "")[:300],
            })
            del self._live_events[:-200]

    def live_events_section(self) -> str:
        """Live feed event log: the ring as plain text, oldest first."""
        with self._lock:
            events = list(self._live_events)
        if not events:
            return ("No live-feed events recorded yet this run.\n"
                    "Events appear here when the hero switches between\n"
                    "live and stills, the camera connects or drops, the\n"
                    "feed freezes or recovers, or ffmpeg respawns.\n")
        return "\n".join(
            f"{e.get('at')} — {e.get('kind')}: {e.get('detail')}"
            for e in events) + "\n"

    def scan_timing_section(self) -> str:
        """Per-scan inference time, frame age, decode actually in use."""
        with self._lock:
            frame_at = self._frame_at
            http_age = self._http_jpeg_frame_age_s
            hwaccel = self._hwaccel
            fallback = self._vaapi_fallback
            runs = self._inference_runs
            reused = self._inference_reused
            last_ms = self._last_inference_ms
            reconnects = self._rtsp_reconnects
            settings = dict(self._settings)
            mode = self._source_mode
            gpu_check = getattr(self, "_gpu_check", None)
            render_node = getattr(self, "_vaapi_render_node", None)
            driver = getattr(self, "_vaapi_driver", None)
            codec = getattr(self, "_stream_codec", None)
            codec_gate = getattr(self, "_codec_gate_cpu", False)
            decode_msg = getattr(self, "_decode_message", None)
        lines = []
        if runs <= 0 and last_ms is None:
            lines.append("Inference: no inference run yet this run.")
        elif last_ms is None:
            lines.append(
                "Inference: last scan reused the previous inference "
                "(identical frame) — no new inference run to time.")
        else:
            lines.append(f"Inference: last run took {last_ms:.1f} ms.")
        lines.append(f"Inference runs this run: {runs} "
                     f"(reused identical frame: {reused}).")
        if http_age is not None:
            lines.append(f"Frame age: {float(http_age):.1f} seconds "
                         "(HTTP-JPEG last success).")
        elif frame_at:
            try:
                when = datetime.fromisoformat(
                    str(frame_at).replace("Z", "+00:00"))
                if when.tzinfo is None:
                    when = when.replace(
                        tzinfo=datetime.now().astimezone().tzinfo)
                age = (datetime.now().astimezone() - when).total_seconds()
                lines.append(f"Frame age: {age:.1f} seconds "
                             f"(last frame at {frame_at}).")
            except ValueError:
                lines.append(f"Last frame at: {frame_at} "
                             "(age could not be parsed).")
        else:
            lines.append("Frame age: no frame yet.")
        decode = ("VA-API (GPU)" if hwaccel == "vaapi" else "CPU")
        if fallback:
            decode += " — VA-API failed once and fell back to CPU"
        if codec_gate:
            decode += (f" — stream is {codec or 'not H.264'}, "
                       "so CPU decode by design")
        lines.append(f"Decode actually in use: {decode}.")
        pref = settings.get("decode_mode")
        if pref is None:
            pref = settings.get("use_vaapi")
        lines.append(f"Decode setting: {pref} (source mode: {mode}).")
        if decode_msg:
            lines.append(f"Decode message: {decode_msg}")
        if render_node:
            lines.append(f"VA-API render node: {render_node}"
                         + (f" (driver {driver})" if driver else ""))
        if isinstance(gpu_check, dict) and gpu_check:
            lines.append("GPU check result: "
                         + ", ".join(f"{k}={v}" for k, v
                                     in sorted(gpu_check.items())))
        else:
            try:
                nodes = sorted(os.listdir("/dev/dri")) \
                    if os.path.isdir("/dev/dri") else []
            except OSError:
                nodes = []
            if nodes:
                lines.append("Render nodes visible to this container: "
                             + ", ".join(nodes) + ".")
            else:
                lines.append("Render nodes visible to this container: "
                             "none — no /dev/dri, so no GPU decode "
                             "is possible in this container.")
        lines.append(f"RTSP ffmpeg respawns this run: {reconnects}.")
        return "\n".join(lines) + "\n"

    def mqtt_entities_section(self) -> str:
        """Entities the publisher actually creates, plus known orphans.

        Honest limit, stated in the text: the panel cannot read
        the broker's retained topics, so it lists what this
        build's publisher publishes (computed the same way as
        the publisher's discovery_messages) and names
        the orphans it KNOWS about — it cannot confirm from
        the broker whether an orphan still exists in HA.
        """
        with self._lock:
            settings = dict(self._settings)
            classes = list(self._present.keys())
            camera_entity = self.camera_entity
        import re as _re
        node = _re.sub(r"[^a-z0-9]+", "_",
                       str(camera_entity or "").lower()).strip("_") \
            or "direct_rtsp"
        device_id = f"animal_detector_{node}"
        prefix = str(settings.get("discovery_prefix")
                     or "homeassistant").strip("/") or "homeassistant"
        activity = bool(settings.get("activity_enabled"))
        # No other class source: _present is what the worker
        # actually publishes from, so an empty list means
        # 'not known yet', never a guessed class list.
        lines = []
        lines.append(f"MQTT node: {node} (device {device_id}, "
                     f"prefix {prefix}).")
        lines.append("Broker: "
                     + (str(settings.get("mqtt_host"))
                        or "(from Home Assistant Supervisor)")
                     + f":{settings.get('mqtt_port') or ''}, "
                     f"username {settings.get('mqtt_username') or '(none)'}, "
                     f"password set: "
                     f"{'yes' if settings.get('mqtt_password') else 'no'} "
                     "(password value never included).")
        lines.append("Live connection state is not tracked by the panel: "
                     "the detector only starts once the broker answers "
                     "at startup; if the broker does not answer, the "
                     "add-on exits with 'MQTT unavailable'.")
        lines.append("Entities this build publishes (discovery topics):")
        if not classes:
            lines.append("- none: no tracked classes known yet.")
        for cls in classes:
            slug = _re.sub(r"[^a-z0-9]+", "_",
                           str(cls).lower()).strip("_")
            lines.append(
                f"- binary_sensor {prefix}/binary_sensor/"
                f"{node}_{slug}/config ({cls} present, "
                f"unique_id {device_id}_{slug}_present)")
            lines.append(
                f"- sensor {prefix}/sensor/{node}_{slug}_last_seen/config "
                f"({cls} last seen, unique_id "
                f"{device_id}_{slug}_last_seen)")
            if activity:
                for key in ("current_zone", "basking_minutes_today",
                            "basking_visits_today", "hide_minutes_today",
                            "feed_minutes_today", "active_minutes_today",
                            "rest_minutes_today"):
                    lines.append(
                        f"- sensor {prefix}/sensor/{node}_{slug}_{key}/config "
                        f"({cls} {key})")
        if activity:
            for key in ("camera_status", "last_frame_at",
                        "camera_failures_today"):
                lines.append(
                    f"- sensor {prefix}/sensor/{node}_{key}/config "
                    f"(camera {key}, unique_id {device_id}_{key})")
        else:
            lines.append("Activity/diagnostic sensors: not published "
                         "(activity tracking off).")
        lines.append("Known orphans — NOT broker-verified (the panel "
                     "cannot read the broker; check Home Assistant → "
                     "Settings → Devices → MQTT and remove by hand "
                     "if they are still there):")
        lines.append(f"- heating_lamp entities under node {node} "
                     "(binary_sensor + sensor, created before the "
                     "1.12.27 dragon-only change; this build never "
                     "creates a lamp entity).")
        if node == "direct_rtsp":
            lines.append("- animal_detector_ (blank-node) entities from "
                         "installs before the 1.12.15 blank-camera "
                         "fallback (empty topic level).")
        lines.append("- Entities under a previous camera name, if the "
                     "camera was ever renamed: the panel does not "
                     "retain the old node, so they cannot be listed "
                     "automatically — look for "
                     "animal_detector_<old name> in HA MQTT.")
        return "\n".join(lines) + "\n"

    def _diagnostics_bundle_info(self):
        """(diagnostics_at, stale) for the last diagnostics run.

        A run older than one hour, or no run at all, is stale.
        A run the bundle itself just refreshed is current.
        """
        diag = self._diagnostics_last
        at = diag.get("at") if isinstance(diag, dict) else None
        if not at:
            return None, True
        try:
            when = datetime.fromisoformat(
                str(at).replace("Z", "+00:00"))
        except ValueError:
            return str(at), True
        if when.tzinfo is None:
            when = when.replace(
                tzinfo=datetime.now().astimezone().tzinfo)
        age = (datetime.now().astimezone() - when).total_seconds()
        return str(at), bool(age > 3600 or age < 0)

    def diagnostics_bundle(self):
        """One plain-text bundle from the existing generators.

        Fixed order: Full report, Diagnostics, Learning progress,
        Learn, Crash reports, Live feed events, Scan timing &
        decode, MQTT entities. Each section is produced by exactly
        the function
        its individual Copy/Download button uses — there is no
        second renderer. A failed section is marked, never
        silently omitted. Returns (text, meta) where meta carries
        partial / failed_sections / diagnostics_at /
        diagnostics_stale / too_large / size_bytes.
        """
        prior_at, _prior_stale = self._diagnostics_bundle_info()
        sections = [
            ("Full report", self.full_report),
            ("Diagnostics", self.diagnostics_report),
            ("Learning progress", self.learning_report),
            ("Learn", self.learn_report),
            ("Crash reports", self._crash_reports_section),
            ("Live feed events", self.live_events_section),
            ("Scan timing & decode", self.scan_timing_section),
            ("MQTT entities", self.mqtt_entities_section),
        ]
        parts = []
        failed = []
        for title, fn in sections:
            try:
                body = fn()
            except Exception as exc:  # one bad section, not no bundle
                failed.append(title)
                parts.append(
                    f"===== {title} =====\n\n"
                    f"could not generate — {exc}\n")
                continue
            parts.append(f"===== {title} =====\n\n{body.rstrip()}\n")
        diag_at, stale = self._diagnostics_bundle_info()
        if diag_at is None:
            diag_at, stale = prior_at, True
        try:
            update = (self._update_checker()
                      if self._update_checker is not None else None)
        except Exception:
            update = None
        version = (update.get("current")
                   if isinstance(update, dict) and update.get("current")
                   else "unknown (no update check result)")
        model_path = str(self._settings.get("model_path") or "").strip()
        model_name = (os.path.basename(model_path) if model_path
                      else "none (motion only)"
                      if self.mode != "unavailable"
                      else "none (AI unavailable — motion is off)")
        if stale:
            diag_line = ("Diagnostics: stale — last run at "
                         + (diag_at or "never")
                         + " — re-run before sending")
        else:
            diag_line = ("Diagnostics: current — last run at "
                         + str(diag_at))
        header_lines = [
            "Bearded Dragon Detector — diagnostics bundle",
            "Generated: " + datetime.now().astimezone().isoformat(),
            "Add-on version: " + str(version),
            "Running model: " + model_name,
            "Home Assistant add-on logs: NOT in this bundle — "
            "the panel cannot read Supervisor logs. See Home "
            "Assistant → Settings → Add-ons → Bearded Dragon "
            "Detector → Log tab, and copy the lines around the "
            "time of the problem.",
            diag_line,
            ("Bundle: partial — could not generate: "
             + ", ".join(failed)) if failed else "Bundle: complete",
        ]
        header = "\n".join(header_lines) + "\n"
        assembled = header + "\n" + "\n".join(parts) + "\n"
        secrets = [self.form_token]
        settings = self._settings or {}
        for key, value in settings.items():
            low = str(key).lower()
            if (key in _REPORT_SECRET_KEYS
                    or "password" in low or "token" in low
                    or "secret" in low):
                if isinstance(value, str) and value.strip() \
                        and value.strip() != "not set":
                    secrets.append(value)
        # Phone pairing (v1.12.59): the pairing token (and the
        # broker password the pairing payload carries) join the
        # scrub list — the payload itself is never placed in the
        # bundle, and this pass guarantees its secrets could not
        # survive in it even if a section ever quoted one.
        secrets.extend(self._pairing_secret_values())
        redacted = _redact_bundle_text(assembled, secrets)
        size = len(redacted.encode("utf-8"))
        meta = {"partial": bool(failed),
                "failed_sections": failed,
                "diagnostics_at": diag_at,
                "diagnostics_stale": stale,
                "too_large": False,
                "size_bytes": size}
        if size > _DIAGNOSTICS_BUNDLE_MAX_BYTES:
            text = _redact_bundle_text(
                header + "\nDiagnostics & downloads bundle could "
                "not be generated — bundle too large "
                "(size guard).\n", secrets)
            meta["partial"] = True
            meta["too_large"] = True
            meta["size_bytes"] = size
            return text, meta
        return redacted, meta

    # -- phone pairing (v1.12.59, Dragon Learning contract v2) ------
    def pairing_payload(self):
        """(payload dict | None, plain reason | None) for the
        Connect section, from the injected pairing provider.

        The provider (wired in main.py) assembles the payload from
        the REAL runtime broker settings at call time — the panel's
        own settings copy has the broker password masked, so the
        panel can never build the payload itself. The payload is a
        secret: it is rendered only into this panel's Connect
        section (Ingress + HA-auth gated, exactly like the page
        itself), never into /api/status, never into any report,
        and the diagnostics bundle's scrub list includes its
        secret values (see _pairing_secret_values). A provider
        failure becomes a plain reason, never an exception into
        the page render.
        """
        provider = self._pairing_provider
        if provider is None:
            return None, ("Phone pairing is not available in this "
                          "panel.")
        try:
            payload, reason = provider()
        except Exception:
            log.exception("pairing provider failed")
            return None, ("Phone pairing is not available right "
                          "now.")
        if not isinstance(payload, dict):
            return None, (str(reason) if reason else
                          "Phone pairing is not available right now.")
        return payload, None

    def pairing_link(self) -> str | None:
        """The deep link carrying the pairing payload, or None.

        dragonlearning://pair?d=<base64url payload JSON, no
        padding> — the exact shape the phone app parses (its
        Pairing.fromLink / linkForJson pair)."""
        payload, _reason = self.pairing_payload()
        if payload is None:
            return None
        raw = json.dumps(payload, ensure_ascii=False,
                         separators=(",", ":")).encode("utf-8")
        body = base64.urlsafe_b64encode(raw).decode("ascii")
        return "dragonlearning://pair?d=" + body.rstrip("=")

    def pairing_qr_svg(self) -> str | None:
        """The pairing link as a QR SVG, or None when pairing is
        unavailable. Rendered locally by app/qrencode.py — the
        payload carries the broker password, so no external QR
        service is ever involved."""
        link = self.pairing_link()
        if link is None:
            return None
        try:
            return qrencode.encode_svg(link)
        except (ValueError, TypeError):
            log.exception("pairing QR encode failed")
            return None

    def _pairing_secret_values(self) -> list:
        """Secret values from the current pairing payload, for
        the diagnostics bundle's scrub list: the pairing token
        and the broker password the payload carries. Best-effort
        — an unavailable payload scrubs nothing extra."""
        payload, _reason = self.pairing_payload()
        if payload is None:
            return []
        values = []
        token = payload.get("pairing_token")
        if isinstance(token, str) and token:
            values.append(token)
        mqtt = payload.get("mqtt")
        if isinstance(mqtt, dict):
            password = mqtt.get("password")
            if isinstance(password, str) and password:
                values.append(password)
        return values

    def phone_lessons_stats(self) -> dict:
        """Phone-lesson filing stats for the Connect section
        ({} when no stats callable is wired or it fails)."""
        stats = self._phone_lesson_stats
        if stats is None:
            return {}
        try:
            result = stats()
        except Exception:
            return {}
        return result if isinstance(result, dict) else {}

    def rotate_pairing(self):
        """Rotate the pairing token via the injected rotator.

        Returns (ok, plain message). After a rotation the old
        token stops validating (the lesson handler reads the
        token live through its provider), so phones paired
        before now get a plain error ack and must connect again
        from this section."""
        rotator = self._pairing_rotator
        if rotator is None:
            return False, ("Reset pairing is not available in "
                           "this panel.")
        try:
            rotator()
        except Exception:
            log.exception("pairing rotation failed")
            return False, "Could not reset pairing."
        return True, ("Pairing reset. Phones paired before now "
                      "must connect again from Home Assistant.")

    def pairing_section_html(self) -> str:
        """The Settings "Connect Dragon Learner" group's
        content, rendered server-side at page render and moved
        into the group's slot in the settings form by the
        inline script below (the group itself is a
        SETTINGS_GROUPS entry with no fields — pairing state
        is not a setting and no settings save may touch it).

        With a payload: the big Connect button (the deep link
        itself), the same link as a QR image (for Home Assistant
        open on a computer — the phone scans that screen), a
        copy-link fallback, the phone-lesson filing count, and
        the Reset pairing button (a token-gated fetch, never a
        form — this content lives inside the settings form,
        where a nested form would be invalid). Without one
        (no broker): the provider's plain reason and NO
        payload, link or QR anywhere in the content."""
        payload, reason = self.pairing_payload()
        if payload is None:
            return ('<section id="sec-pairing"><p class="sub">'
                    + _html.escape(str(reason or "Phone pairing is "
                                       "not available."))
                    + '</p></section>')
        link = self.pairing_link()
        pet = _html.escape(str(payload.get("pet_name") or "").strip()
                           or self.pet_display())
        stats = self.phone_lessons_stats()
        stats_line = ""
        filed = stats.get("filed_count")
        if isinstance(filed, int) and filed > 0:
            stats_line = (
                '<p class="sub">Phone lessons filed so far: '
                + str(filed) + '.</p>')
        qr_src = ("pairing/qr?token="
                  + _html.escape(self.form_token, quote=True))
        script = (
            '<script>(function(){'
            'var copy=document.getElementById("pairingcopy");'
            'var msg=document.getElementById("pairingmsg");'
            'var link=document.getElementById("pairinglink");'
            'if(copy&&link){copy.addEventListener("click",function(){'
            'var done=function(ok){if(msg)msg.textContent=ok?'
            '"Pairing link copied.":"Copy failed — use the Connect '
            'button instead.";};'
            'if(navigator.clipboard&&navigator.clipboard.writeText){'
            'navigator.clipboard.writeText(link.href).then('
            'function(){done(true);},function(){done(false);});'
            '}else{done(false);}});}'
            'var rot=document.getElementById("pairingrotate");'
            'if(rot){rot.addEventListener("click",function(){'
            'if(msg)msg.textContent="Resetting pairing…";'
            'var body=new URLSearchParams();'
            'body.set("tok"+"en",dlPairingToken);'
            'fetch("pairing/rotate",{method:"POST",body:body})'
            '.then(function(r){return r.json();})'
            '.then(function(out){if(msg)msg.textContent='
            'out.message||"";if(out.ok){location.reload();}})'
            '.catch(function(){if(msg)msg.textContent='
            '"Reset failed.";});});}'
            'var sec=document.getElementById("sec-pairing");'
            'function movePairing(){'
            'var slot=document.getElementById("dl-pairing-slot");'
            'if(slot&&sec&&sec.parentElement!==slot){'
            'slot.appendChild(sec);'
            'var src=document.getElementById("dl-pairing-source");'
            'if(src)src.remove();return true;}return false;}'
            'if(!movePairing()&&window.MutationObserver){'
            'var ob=new MutationObserver(function(){'
            'if(movePairing())ob.disconnect();});'
            'ob.observe(document.documentElement,'
            '{childList:true,subtree:true});}'
            '})();</script>')
        given = self.form_token.replace('\\', '\\\\')
        given = given.replace('"', '\\"')
        return (
            '<section id="sec-pairing">'
            + '<script>var dlPairingToken="' + given + '";</script>'
            + '<p class="sub">The Dragon Learner app does one '
              'thing: you take a photo of ' + pet + ' with your '
              'phone, outline ' + pet + ', and it sends the photo '
              'here — into the same learning as the lessons you '
              'teach in the Teach tab.</p>'
            + '<p><a id="pairinglink" class="savebtn" href="'
            + _html.escape(link or "", quote=True)
            + '">Connect the Dragon Learner app</a></p>'
            + '<p class="sub">Tap that button on the phone you '
              'want to connect — the app opens already paired, '
              'nothing to type. If Home Assistant is open on a '
              'computer instead, scan this code with the phone:</p>'
            + '<p><img id="pairingqr" alt="Pairing QR code" src="'
            + qr_src + '"></p>'
            + '<div class="reportrow"><button type="button" '
              'id="pairingcopy" class="savebtn outline">Copy '
              'pairing link</button><span class="sub" '
              'id="pairingmsg"></span></div>'
            + '<p class="sub">Or copy the pairing link and paste '
              'it into the app. Anyone with this link can connect '
              'a phone, so treat it like a password.</p>'
            + stats_line
            + '<div class="reportrow"><button type="button" '
              'id="pairingrotate" class="savebtn outline">Reset '
              'pairing</button>'
            + '<span class="sub">Resetting pairing disconnects '
              'every phone paired so far — each one connects again '
              'from here.</span></div>'
            + script
            + '</section>')

    def learner_section_html(self) -> str:
        """The Settings "Get the Dragon Learner app" group's
        content, rendered server-side at page render and moved
        into the group's slot in the settings form by the
        inline script below (the group itself is a
        SETTINGS_GROUPS entry with no fields — the download
        spot is not a setting and no settings save may touch
        it). The version named is the version the button
        downloads: both come from the same resolved pair in
        learner_download.learner_download_info(), feed value when the phone
        update feed answers, pinned fallback when it does
        not, so the button never renders broken."""
        version, url = learner_download.learner_download_info()
        script = (
            '<script>(function(){'
            'var sec=document.getElementById("sec-learner");'
            'function moveLearner(){'
            'var slot=document.getElementById("dl-learner-slot");'
            'if(slot&&sec&&sec.parentElement!==slot){'
            'slot.appendChild(sec);'
            'var src=document.getElementById("dl-learner-source");'
            'if(src)src.remove();return true;}return false;}'
            'if(!moveLearner()&&window.MutationObserver){'
            'var ob=new MutationObserver(function(){'
            'if(moveLearner())ob.disconnect();});'
            'ob.observe(document.documentElement,'
            '{childList:true,subtree:true});}'
            '})();</script>')
        return (
            '<section id="sec-learner">'
            + '<p class="sub">Dragon Learner is the companion '
              'app for this detector, for Android phones. It '
              'lets a phone send photos to the detector and '
              'answer the detector\u2019s teaching questions '
              'from the phone.</p>'
            + '<p><a class="savebtn" href="'
            + _html.escape(url, quote=True)
            + '" download>Download Dragon Learner</a></p>'
            + '<p class="sub">Version '
            + _html.escape(version)
            + ' for Android, from the project\u2019s GitHub '
              'releases. The detector works the same without '
              'the app — this is only for anyone who '
              'wants the phone half.</p>'
            + script
            + '</section>')

    @staticmethod
    def _norm_detection(item) -> dict:
        return {
            "label": str(item.get("label", "")),
            "confidence": float(item.get("confidence", 0.0)),
            "box": [float(v) for v in item["box"]],
        }

    def update(self, *, frame=None, frame_at=None, present=None,
               confidence=None, last_seen=None, camera_ok=None,
               stale=None, failures_today=None,
               camera_error=_CAMERA_ERROR_UNSET,
               candidate=_CANDIDATE_UNSET,
               detections=_DETECTIONS_UNSET,
               model_checks=_CAMERA_UNSET,
               frame_source=_FRAME_SOURCE_UNSET,
               frame_entity=_FRAME_ENTITY_UNSET,
               camera_status=_CAMERA_UNSET,
               last_frame_at=_CAMERA_UNSET,
               frame_failures=_CAMERA_UNSET,
               last_error=_CAMERA_UNSET,
               audio_enabled=_AUDIO_UNSET,
               audio_status=_AUDIO_UNSET,
               audio_last_rms=_AUDIO_UNSET,
               audio_last_spike_at=_AUDIO_UNSET,
               audio_last_handling=_AUDIO_UNSET,
               audio_error=_AUDIO_UNSET,
               audio_windows=_AUDIO_UNSET,
               audio_ffmpeg_alive=_AUDIO_UNSET,
               hwaccel=_CAMERA_UNSET,
               vaapi_fallback=_CAMERA_UNSET,
               process_cpu_percent=_CAMERA_UNSET,
               source_history=None,
               inference_reused=None,
               inference_runs=None,
               last_inference_ms=_CAMERA_UNSET,
               rtsp_reconnects=_CAMERA_UNSET,
               source_mode=_CAMERA_UNSET,
               source_label=_CAMERA_UNSET,
               snapshot_url=_CAMERA_UNSET,
               http_jpeg_url=_CAMERA_UNSET,
               http_jpeg_last_success_at=_CAMERA_UNSET,
               http_jpeg_frame_age_s=_CAMERA_UNSET,
               http_jpeg_frozen=_CAMERA_UNSET,
               http_jpeg_error=_CAMERA_UNSET,
               model_provenance=_CAMERA_UNSET) -> None:
        _prev_camera_ok = self._camera_ok
        _prev_stale = self._stale
        _prev_source_history = list(self._source_history)
        _prev_reconnects = self._rtsp_reconnects
        _prev_http_jpeg_error = self._http_jpeg_error
        with self._lock:
            if model_provenance is not PanelState._CAMERA_UNSET:
                self._model_provenance = (
                    dict(model_provenance)
                    if isinstance(model_provenance, dict) else None)
            if source_mode is not PanelState._CAMERA_UNSET:
                self._source_mode = str(
                    source_mode or "direct_rtsp")
            if source_label is not PanelState._CAMERA_UNSET:
                self._source_label = (
                    str(source_label) if source_label else None)
            if snapshot_url is not PanelState._CAMERA_UNSET:
                # Settings already carries the exact URL; this
                # keeps the worker's value authoritative too.
                if snapshot_url:
                    self._settings["snapshot_url"] = str(snapshot_url)
            if http_jpeg_url is not PanelState._CAMERA_UNSET:
                if http_jpeg_url:
                    self._settings["snapshot_url"] = str(http_jpeg_url)
            if http_jpeg_last_success_at is not PanelState._CAMERA_UNSET:
                self._http_jpeg_last_success_at = http_jpeg_last_success_at
            if http_jpeg_frame_age_s is not PanelState._CAMERA_UNSET:
                self._http_jpeg_frame_age_s = http_jpeg_frame_age_s
            if http_jpeg_frozen is not PanelState._CAMERA_UNSET:
                self._http_jpeg_frozen = bool(http_jpeg_frozen)
            if http_jpeg_error is not PanelState._CAMERA_UNSET:
                self._http_jpeg_error = http_jpeg_error
            if source_history is not None:
                self._source_history = list(source_history)[-20:]
            if inference_reused is not None:
                self._inference_reused = int(inference_reused)
            if inference_runs is not None:
                self._inference_runs = int(inference_runs)
            if last_inference_ms is not PanelState._CAMERA_UNSET:
                self._last_inference_ms = (
                    None if last_inference_ms is None
                    else float(last_inference_ms))
            if rtsp_reconnects is not PanelState._CAMERA_UNSET:
                self._rtsp_reconnects = int(rtsp_reconnects or 0)
            if frame is not None:
                self._frame = frame
                self._frame_at = frame_at
            if present is not None:
                self._present = dict(present)
            if confidence is not None:
                self._confidence = dict(confidence)
            if last_seen is not None:
                self._last_seen = dict(last_seen)
            if camera_ok is not None:
                self._camera_ok = camera_ok
            if stale is not None:
                self._stale = bool(stale)
            if failures_today is not None:
                self._failures_today = int(failures_today)
            if camera_error is not PanelState._CAMERA_ERROR_UNSET:
                self._camera_error = camera_error
            if frame_source is not PanelState._FRAME_SOURCE_UNSET:
                self._frame_source = frame_source
            if frame_entity is not PanelState._FRAME_ENTITY_UNSET:
                self._frame_entity = frame_entity
            if camera_status is not PanelState._CAMERA_UNSET:
                # Plain words end to end (v1.9.10 worker +
                # spec tests hand in plain words; a machine
                # value is translated, anything else falls
                # back to the mode's connecting words). The
                # translation is mode-aware (v1.12.0): the same
                # machine value means the RTSP stream in RTSP
                # mode and the Home Assistant camera in HA mode.
                _cs = str(camera_status or "connecting")
                _plain = set(
                    PanelState._CAMERA_STATUS_TEXT.values()) | set(
                    PanelState._CAMERA_STATUS_TEXT_HA.values()) | set(
                    PanelState._CAMERA_STATUS_TEXT_HTTP.values()) | {
                    AUTO_REMOVED_MESSAGE, NO_CAMERA_MESSAGE}
                _map = (
                    PanelState._CAMERA_STATUS_TEXT_HA
                    if self._source_mode == "home_assistant_camera"
                    else PanelState._CAMERA_STATUS_TEXT_HTTP
                    if self._source_mode == "http_jpeg"
                    else PanelState._CAMERA_STATUS_TEXT)
                if _cs in _map:
                    _cs = _map[_cs]
                elif _cs not in _plain:
                    _cs = _map.get("connecting", _cs)
                self._camera_status = _cs
            if last_frame_at is not PanelState._CAMERA_UNSET:
                self._camera_last_frame_at = last_frame_at or None
            if frame_failures is not PanelState._CAMERA_UNSET:
                self._camera_failures = int(frame_failures or 0)
            if last_error is not PanelState._CAMERA_UNSET:
                self._camera_last_error = last_error or None
            if audio_enabled is not PanelState._AUDIO_UNSET:
                self._audio_enabled = bool(audio_enabled)
            if audio_status is not PanelState._AUDIO_UNSET:
                self._audio_status = str(audio_status or "off")
            if audio_last_rms is not PanelState._AUDIO_UNSET:
                self._audio_last_rms = (
                    None if audio_last_rms is None
                    else float(audio_last_rms))
            if audio_last_spike_at is not PanelState._AUDIO_UNSET:
                self._audio_last_spike_at = audio_last_spike_at or None
            if audio_last_handling is not PanelState._AUDIO_UNSET:
                self._audio_last_handling = audio_last_handling
            if audio_error is not PanelState._AUDIO_UNSET:
                self._audio_error = audio_error or None
            if audio_windows is not PanelState._AUDIO_UNSET:
                self._audio_windows = int(audio_windows or 0)
            if audio_ffmpeg_alive is not PanelState._AUDIO_UNSET:
                self._audio_ffmpeg_alive = bool(audio_ffmpeg_alive)
            if hwaccel is not PanelState._CAMERA_UNSET:
                self._hwaccel = str(hwaccel or "cpu")
            if vaapi_fallback is not PanelState._CAMERA_UNSET:
                self._vaapi_fallback = bool(vaapi_fallback)
            if process_cpu_percent is not PanelState._CAMERA_UNSET:
                self._process_cpu_percent = (
                    None if process_cpu_percent is None
                    else float(process_cpu_percent))
            if model_checks is not PanelState._CAMERA_UNSET:
                self._model_checks = model_checks
            det_passed = detections is not PanelState._DETECTIONS_UNSET
            cand_passed = candidate is not PanelState._CANDIDATE_UNSET
            if det_passed:
                self._detections = [
                    self._norm_detection(d) for d in (detections or [])]
            if cand_passed:
                if candidate is None:
                    self._candidate = None
                else:
                    self._candidate = self._norm_detection(candidate)
            if det_passed or cand_passed:
                # Frame honesty (v1.7.1): the detections and
                # the unsure candidate bind to the frame in
                # this same update (the worker's scan cycle
                # produces them together), or to the frame
                # already on show when no new frame rides
                # along. Stored under the same lock — atomic.
                self._detection_frame_at = self._frame_at
            elif frame is not None:
                # A newer frame handed in WITHOUT detection
                # data: the previous cycle's boxes were not
                # computed from it, so they must not land on
                # it — clear them and bind the (empty) result
                # to this frame.
                self._detections = []
                self._candidate = None
                self._model_checks = None
                self._detection_frame_at = self._frame_at

            # Cage objects: check baselined objects against this
            # new frame (skipped on a frozen feed — a stale
            # picture is not fresh evidence, same rule as
            # inference). Only a confirmed status flip persists,
            # so a last_checked update alone never writes the
            # file every scan. A storage failure never breaks
            # the frame update.
            if (frame is not None and not self._stale
                    and self._cage_objects):
                arr = cage_objects.jpeg_to_frame(frame)
                if arr is not None:
                    new_objs, changed = cage_objects.check_all(
                        self._cage_objects, arr, self._frame_at,
                        self._cage_pending)
                    self._cage_objects = new_objs
                    if changed:
                        self._cage_persist()
                    # Camera-shift trigger (phase 1, trigger
                    # only — never per frame): all/most
                    # baselined objects flipping on the SAME
                    # scan is camera-move-shaped, not
                    # object-move-shaped (objects do not all
                    # move at once). One attempt per flip
                    # episode: after the flip, `changed` is
                    # empty on later scans, so this does not
                    # re-run until a new flip. A proposal
                    # already on show is never overwritten
                    # by a scan. Never breaks the frame
                    # update: estimation errors are swallowed.
                    baselined = [o for o in self._cage_objects
                                 if (o.get("baseline") or {}
                                     ).get("signature")]
                    flipped = [c for c in changed
                               if c.get("status")
                               in ("moved", "not_seen")]
                    if (len(baselined) >= 2 and len(flipped) >= 2
                            and len(flipped) * 2 >= len(baselined)
                            and self._camera_shift_proposal is None):
                        try:
                            self._camera_shift_check_locked(arr)
                        except Exception:
                            pass
                    # Object-move trigger (phase 2, trigger
                    # only): a moved/not_seen flip, or a
                    # pending first sighting awaiting its
                    # second scan. Camera-shift proposals
                    # take precedence (handled inside the
                    # search). Never breaks the frame update.
                    _pending_ids = {
                        oid for oid in self._object_move_pending
                        if any(str(o.get("id", "")) == oid
                               and o.get("status") in ("moved", "not_seen")
                               for o in self._cage_objects)}
                    if ((_pending_ids or any(
                            c.get("status") in ("moved", "not_seen")
                            for c in changed))
                            and self._camera_shift_proposal is None):
                        try:
                            self._object_move_search_locked(arr)
                        except Exception:
                            pass
        # Live-feed event log: transitions only, never a
        # per-scan dump. A new source-history entry, a
        # camera/stale flip, an ffmpeg respawn, or a new
        # HTTP-JPEG error each becomes one ring entry.
        if source_history is not None:
            for _entry in source_history:
                if _entry not in _prev_source_history:
                    self.record_live_event(
                        "source-history",
                        f"{_entry.get('from')} -> {_entry.get('to')} "
                        f"({_entry.get('reason')})")
        if (_prev_camera_ok is not None and camera_ok is not None
                and camera_ok != _prev_camera_ok):
            self.record_live_event(
                "camera", "connected" if camera_ok else "not connected")
        if (_prev_stale is not None and stale is not None
                and stale != _prev_stale):
            self.record_live_event(
                "stale", "frozen" if stale else "fresh again")
        if self._rtsp_reconnects > _prev_reconnects:
            self.record_live_event(
                "rtsp-reconnect",
                f"ffmpeg respawn #{self._rtsp_reconnects} this run")
        if (self._http_jpeg_error
                and self._http_jpeg_error != _prev_http_jpeg_error):
            self.record_live_event(
                "http-jpeg-error", str(self._http_jpeg_error)[:200])

    def live_frame_bytes(self) -> bytes | None:
        """The live view's newest frame right now, or None."""
        data, _seq = self.live_latest()
        return data

    def freeze_live_frame(self) -> tuple[bytes | None, int]:
        """Freeze the live view's current frame for drawing on.

        Stores the frame with a fresh freeze id and returns
        (frame, freeze_id); (None, 0) when there is no live
        frame. A draw-the-box save for the live moment must
        present this id (see frozen_live_frame), so the lesson
        filed is the exact frame the owner drew on — if a newer
        freeze has replaced it, the save is refused instead of
        filing a different moment.
        """
        data, _seq = self.live_latest()
        if data is None and self._source_mode == "http_jpeg":
            # v1.12.24: HTTP-JPEG has no live source object, so
            # live_latest() is always None — but its latest
            # polled frame IS the frame on show in Teach, and
            # the frame the detections were computed from.
            # Freeze that frame for drawing on, never a faked
            # picture and never a stale live-source frame.
            with self._lock:
                data = self._frame
        if data is None:
            return None, 0
        with self._lock:
            self._freeze_counter += 1
            self._frozen_live = data
            self._frozen_live_id = self._freeze_counter
            return data, self._frozen_live_id

    def frozen_live_frame(self, freeze_id) -> bytes | None:
        """The frozen live frame for `freeze_id`, or None when
        that freeze is not the one currently held."""
        try:
            freeze_id = int(freeze_id)
        except (TypeError, ValueError):
            return None
        with self._lock:
            if self._frozen_live is not None \
                    and freeze_id == self._frozen_live_id:
                return self._frozen_live
        return None

    def frame(self) -> bytes | None:
        with self._lock:
            return self._frame

    def status(self) -> dict:
        with self._lock:
            classes = [
                {
                    "name": name,
                    "present": self._present.get(name),
                    "confidence": self._confidence.get(name),
                    "last_seen": self._last_seen.get(name),
                }
                for name in self._present
            ]
            events = list(reversed(self._events))
            meta = dict(self._meta)
            live_source = self._live
            candidate = dict(self._candidate) if self._candidate else None
            detections = [
                dict(d, box=list(d["box"])) for d in self._detections]
            detection_frame_at = self._detection_frame_at
            base = {
                "camera_entity": self.camera_entity,
                "mode": self.mode,
                "camera_ok": self._camera_ok,
                "camera_error": self._camera_error,
                "frame_source": self._frame_source,
                "frame_entity": self._frame_entity,
                "stale": self._stale,
                "failures_today": self._failures_today,
                "frame_at": self._frame_at,
                "has_frame": self._frame is not None,
                "started_at": self.started_at,
                "meta": meta,
                "classes": classes,
                "events": events,
            }
        all_snaps = self._all_snapshots()
        # v1.12.19: the Teach gallery is a to-teach queue, not an
        # archive. Snapshots already taught (a lesson filed from
        # them, yes/no/boxed — see _taught_snapshot_names) leave
        # this list to make room for new motion snapshots, which
        # keep arriving normally. The files themselves stay on
        # disk (snapshot saving is untouched); only the gallery
        # list excludes them, so a taught picture disappears on
        # the next status tick after its lesson is saved, and
        # stays gone on reload — including pictures taught
        # before this fix, which match the same verdicts index.
        taught_snaps = self._taught_snapshot_names()
        untaught_snaps = [n for n in all_snaps if n not in taught_snaps]
        base["snapshots"] = untaught_snaps[:24]
        base["snapshot_count"] = len(untaught_snaps)
        base["snapshot_total"] = len(all_snaps)
        base["taught_snapshot_count"] = len(
            [n for n in all_snaps if n in taught_snaps])
        # Teach list count parity (v1.9.0): the "Frames to
        # label" tile and the teach list are the SAME number
        # from the SAME source — ask_status()'s awaiting count,
        # computed once here.
        ask = self.ask_status()
        base["ask"] = ask
        base["uncertain_waiting"] = ask["awaiting"]
        lessons, lessons_total = self.lessons_status()
        base["lessons"] = lessons
        base["lessons_total"] = lessons_total
        # Today at a glance (v1.9.6): the same activity
        # snapshots the full report uses, so the panel home
        # shows real counters, never example numbers. A
        # broken callable means an empty list, never a
        # broken status call.
        try:
            summaries = self._activity_summary() \
                if self._activity_summary is not None else []
        except Exception:
            summaries = []
        base["activity_today"] = summaries \
            if isinstance(summaries, list) else []
        # Form token (v1.5.5 hotfix): status carries the CURRENT
        # token on the same Ingress-authenticated channel the
        # page itself arrives on, so a page left open across an
        # app restart (every settings save restarts the app)
        # picks up the new boot's token on its next tick instead
        # of dying with "invalid form token". The server fence
        # is unchanged: only the current token is ever accepted.
        base["form_token"] = self.form_token
        base["settings"] = dict(self._settings)
        base["settings_form"] = {
            "enabled": self._on_save is not None,
            "fields": list(self._settings_fields),
        }
        # "What to look for" chooser data (v1.5.3), display-only:
        # the model files actually in the app's model folder right
        # now, and a plain-words AI status — the running app's real
        # mode (self.mode, from main.py's detector) plus the class
        # names read from the configured model's labelmap. Names
        # that cannot be read are None ("unavailable" on the page),
        # never guessed.
        base["model_files"] = _scan_model_files(self._model_dir)
        base["model_download_available"] = self._model_downloader is not None
        _model_path = str(self._settings.get("model_path") or "").strip()
        _labelmap_path = str(
            self._settings.get("labelmap_path") or "").strip()
        base["ai_status"] = {
            "mode": self.mode,
            "ai_on": self.mode == "model",
            "motion_enabled": bool(
                self._settings.get("motion_enabled", True)),
            "model_path": _model_path,
            "classes": _model_class_names(_model_path, _labelmap_path),
            # Model provenance (v1.12.0): the real inference
            # provider (probed at load — CPU on this box, never
            # a claimed GPU), whether the model SHA is verified,
            # and where the class names came from. The worker
            # hands the provenance in via update(); without it
            # the fields are None — never guessed.
            "provider": (
                (self._model_provenance or {}).get("provider")),
            "provider_probed": (
                (self._model_provenance or {}).get(
                    "provider_probed")),
            "model_version": (
                (self._model_provenance or {}).get("model_version")),
            "sha_verified": (
                (self._model_provenance or {}).get("sha_verified")),
            "sha_adopted": (
                (self._model_provenance or {}).get("sha_adopted")),
            "model_sha256": (
                (self._model_provenance or {}).get("model_sha256")),
            "labelmap_source": (
                (self._model_provenance or {}).get(
                    "class_names_source")),
            "labelmap_version": (
                (self._model_provenance or {}).get(
                    "labelmap_version")),
            "model_error": (
                (self._model_provenance or {}).get("model_error")),
        }
        if self._update_checker is not None:
            try:
                update = self._update_checker()
            except Exception:  # a broken check means no banner
                update = None
            if update:
                base["update"] = update
        try:
            base["system"] = self._sampler.collect()
        except Exception:  # a sampler must never break the status
            base["system"] = {
                "cpu_percent": None, "cpu_temp_c": None,
                "mem_percent": None, "load1": None, "gpu_percent": None,
            }
        # CPU logger (v1.12.43): the add-on process number
        # sits beside the host PC number in the same System
        # data — same dict, no new panel section, no new UI.
        # Host cpu_percent is the whole PC; this one is the
        # detector process alone, which is what the HA Info
        # page's 68.9% was measuring.
        base["system"]["process_cpu_percent"] = self._process_cpu_percent
        # Camera status (v1.11.0 RTSP, v1.12.0 choice):
        # detection_source is the worker's source label when
        # it has one (RTSP host only, never the full URL; HA
        # entity id), else the mode-aware fallback from the
        # settings. camera_status is the worker's plain-words
        # connection state, with the last frame time,
        # consecutive failures, and last error alongside it.
        # The live view is the same source's picture
        # (live_source below).
        base["detection_source"] = (
            self._source_label
            or PanelState._detection_source_text(self._settings))
        base["source_mode"] = self._source_mode
        base["source_label"] = self._source_label
        base["snapshot_url"] = str(
            self._settings.get("snapshot_url") or "")
        base["http_jpeg_url"] = base["snapshot_url"]
        base["http_jpeg_last_success_at"] = self._http_jpeg_last_success_at
        base["http_jpeg_frame_age_s"] = self._http_jpeg_frame_age_s
        base["http_jpeg_frozen"] = self._http_jpeg_frozen
        base["http_jpeg_error"] = self._http_jpeg_error
        base["camera_status"] = self._camera_status
        base["camera_last_frame_at"] = self._camera_last_frame_at
        base["frame_failures"] = self._camera_failures
        base["camera_last_error"] = self._camera_last_error
        base["hwaccel"] = self._hwaccel
        base["vaapi_fallback"] = self._vaapi_fallback
        # Audio & handling (v1.11.0): whether listening is
        # on, the audio track's state, the last loudness
        # level + spike time, the last possible-handling
        # event, and the last audio error. Plain data only —
        # never audio, never the stream URL.
        base["audio"] = {
            "enabled": self._audio_enabled,
            "status": self._audio_status,
            "last_rms": self._audio_last_rms,
            "last_spike_at": self._audio_last_spike_at,
            "last_handling": self._audio_last_handling,
            "error": self._audio_error,
            "windows": self._audio_windows,
            "ffmpeg_alive": self._audio_ffmpeg_alive,
        }
        base["source_history"] = list(self._source_history)
        base["diagnostics"] = self._diagnostics_last
        base["crash_reports"] = self.crash_report_list()
        base["inference_reused"] = self._inference_reused
        base["inference_runs"] = self._inference_runs
        base["last_inference_ms"] = self._last_inference_ms
        base["rtsp_reconnects"] = self._rtsp_reconnects
        base["live_events"] = list(self._live_events)
        try:
            base["quiet_hours_active"] = in_quiet_hours(
                datetime.now().astimezone(),
                self._settings.get("quiet_hours_start"),
                self._settings.get("quiet_hours_end"))
        except Exception:
            base["quiet_hours_active"] = False
        behaviour = self.behaviour_history()
        base["behaviour"] = behaviour
        base["feeding"] = {
            "events": behaviour.get("feeding_events") or []}
        # Live source labelling (v1.12.0, explicit choice):
        # which source the page should show, and in which
        # mode. "live" is the EFFECTIVE flag the page's stream
        # surfaces key off: live means frames are actually
        # arriving (ok()), and a failed source flips the page
        # to its stills surfaces, which label themselves
        # through live_mode/live_source instead of faking a
        # feed. In RTSP mode the source is always on; in HA
        # mode it is viewer-gated (HaCameraStream).
        if live_source is None:
            base["live"] = False
            base["live_ok"] = False
            base["live_source"] = None
            base["live_mode"] = "none"
        else:
            base["live_source"] = getattr(
                live_source, "source_kind", "rtsp")
            base["live_ok"] = bool(live_source.ok())
            base["live"] = bool(live_source.ok())
            base["live_mode"] = "live" if base["live"] else "snapshots"
        # Teach-live overlay (v1.6.0): the worker's current best
        # candidate, or None. "uncertain" is computed against the
        # same band the uncertain-frame collector uses — the
        # uncertainty floor and the presence threshold from the
        # app's meta — so the live ask appears exactly when a
        # still of this moment would have been saved to ask
        # about. No candidate is reported as None, never invented.
        if candidate is not None:
            low = float(meta.get("uncertainty_low", 0.20))
            high = float(meta.get("confidence_threshold", 0.45))
            candidate["uncertain"] = bool(
                low <= candidate["confidence"] < high)
        base["live_candidate"] = candidate
        # Show the detection (v1.7.1): ALL threshold-passing
        # detections from the same cycle, and the frame time
        # they (and the unsure candidate above) were computed
        # from. The page draws a stills-surface box only when
        # detection_frame_at matches the frame on show, and
        # captions stream-surface boxes with that time.
        base["detections"] = detections
        base["detection_frame_at"] = detection_frame_at
        # Dual-model (v1.12.76): each model's own check of
        # the same still (bound to detection_frame_at with
        # the detections above), and whether the internet
        # slot holds a file at all \u2014 the Settings switch
        # for it reads this to show "not installed" and to
        # stay off until a file is in place.
        base["model_checks"] = self._model_checks
        _net_path = str(
            self._settings.get("internet_model_path") or "").strip()
        base["internet_model_installed"] = bool(
            _net_path and os.path.isfile(_net_path))
        base["zones"] = self._resolved_zones()
        base["cage_objects"] = [
            cage_objects.public_view(o) for o in list(self._cage_objects)]
        # Camera-shift auto-move, phase 1: proposal / plain
        # failure / reference state for the Zones drawer.
        # status() holds the lock here, so the locked view.
        base["camera_shift"] = self._camera_shift_view_locked()
        # Object-move auto-move, phase 2: per-object
        # proposals / plain messages for the Cage picture.
        base["object_move"] = self._object_move_view_locked()
        # Object suggestions are cached only — status() never
        # runs the model, so a 3 s tick can never trigger it.
        base["object_suggestions"] = self.object_suggestions_view()
        base["object_suggest"] = {
            "message": self._object_suggest_message,
            "runs": self._object_suggest_runs,
            "model_available": bool(
                self._object_suggest_session is not None
                or object_suggest.resolve_model_path(
                    self._object_suggest_model_path)),
        }
        # Zones drawer canvas (v1.6.0): a frozen live frame when
        # the live view is actually delivering frames, else the
        # newest snapshot, else nothing — the page says which,
        # and offers no drawing when there is no picture.
        # Zones manual picture update (v1.12.36): the canvas also
        # carries the picture's time, so Update picture can show
        # the owner it really changed (night frame vs daytime
        # snapshot). Live: the latest frame's time. Snapshot:
        # the time is in the filename (snapCaption on the page),
        # so frame_at stays None rather than dressing the
        # snapshot up with a newer frame time it is not.
        _manual = self.zones_picture_info()
        if _manual is not None:
            base["zones_canvas"] = _manual
        elif live_source is not None and base["live_ok"]:
            base["zones_canvas"] = {
                "source": "live", "snapshot": None,
                "frame_at": base["frame_at"], "live_available": True}
        elif all_snaps:
            base["zones_canvas"] = {
                "source": "snapshot", "snapshot": all_snaps[0],
                "frame_at": None, "live_available": False}
        else:
            base["zones_canvas"] = {
                "source": None, "snapshot": None,
                "frame_at": None, "live_available": False}
        base["progress"] = self.progress_status(
            ask, base.get("snapshot_count") or 0)
        return base

    #: Machine camera status -> the report's plain words
    #: (v1.9.10, rebased v1.11.0). status() carries the
    #: machine value; the reports and the panel home
    #: translate through here, so the same state never reads
    #: two different ways.
    _CAMERA_STATUS_TEXT = {
        "discovering": "Connecting to RTSP stream",
        "connecting": "Connecting to RTSP stream",
        "connected": "Connected — receiving frames",
        "unavailable": "RTSP stream unavailable — retrying",
    }

    #: Same machine values, Home Assistant camera wording
    #: (v1.12.0, HA mode). update() picks this map when the
    #: active source mode is home_assistant_camera.
    #: HTTP-JPEG wording (feature): the worker returns these
    #: plain strings directly; they are in the _plain sets
    #: below so reports never remap them to RTSP wording.
    _CAMERA_STATUS_TEXT_HTTP = {
        "discovering": "Connecting to HTTP-JPEG source",
        "connecting": "Connecting to HTTP-JPEG source",
        "connected": "Connected — receiving frames",
        "unavailable": "HTTP-JPEG source unavailable — retrying",
        "frozen": ("HTTP-JPEG feed frozen — identical image, "
                   "not fresh evidence"),
    }
    _CAMERA_STATUS_TEXT_HA = {
        "discovering": "Connecting to Home Assistant camera",
        "connecting": "Connecting to Home Assistant camera",
        "connected": "Connected — receiving frames",
        "unavailable": "Home Assistant camera unavailable — retrying",
    }


    @staticmethod
    def _detection_source_text(settings: dict) -> str:
        """The detection-source line for reports (v1.12.0).

        Mode-aware: RTSP mode is always the RTSP stream
        (live stream URL — the host is shown wherever the
        worker's source_label is available instead); HA mode
        is the configured camera entity, or "no camera chosen
        yet" while the owner still has to pick one. The
        settings argument carries source_mode + camera_entity.
        """
        mode = str((settings or {}).get("source_mode")
                   or "direct_rtsp")
        if mode == "home_assistant_camera":
            entity = str((settings or {}).get("camera_entity")
                         or "").strip()
            if entity:
                return f"Home Assistant camera {entity}"
            return ("Home Assistant camera "
                    "(no camera chosen yet)")
        if mode == "http_jpeg":
            url = str((settings or {}).get("snapshot_url")
                      or "").strip()
            if url:
                return ("HTTP-JPEG "
                        + redact_url_credentials(url))
            return "HTTP-JPEG (no URL set)"
        return "RTSP stream (live stream URL)"
    @staticmethod
    def _camera_status_lines(st: dict) -> list[str]:
        """The camera status block, for both reports.

        Detection source (the worker's label when it has one
        — RTSP host only, HA entity id — else the mode-aware
        fallback), the worker's plain-words connection status,
        the last good frame time, consecutive failed frames,
        and the last failure — so a report handed to Muse shows
        exactly what the source is doing and why detection
        is or is not running, with no digging.
        """
        _raw = str(st.get("camera_status") or "connecting")
        _plain = set(PanelState._CAMERA_STATUS_TEXT.values()) | set(
            PanelState._CAMERA_STATUS_TEXT_HA.values()) | set(
            PanelState._CAMERA_STATUS_TEXT_HTTP.values()) | {
            AUTO_REMOVED_MESSAGE, NO_CAMERA_MESSAGE}
        if _raw in _plain:
            status_text = _raw
        else:
            # Machine value, or unknown — never invent a status.
            _map = (
                PanelState._CAMERA_STATUS_TEXT_HA
                if str(st.get("source_mode") or "")
                == "home_assistant_camera"
                else PanelState._CAMERA_STATUS_TEXT_HTTP
                if str(st.get("source_mode") or "")
                == "http_jpeg"
                else PanelState._CAMERA_STATUS_TEXT)
            status_text = _map.get(
                _raw, _map.get("connecting"))
        lines = [
            "Detection source: "
            + str(st.get("detection_source")
                  or PanelState._detection_source_text(
                      st.get("settings") or {})),
            "Camera status: " + status_text,
        ]
        if str(st.get("source_mode") or "") == "http_jpeg":
            if st.get("snapshot_url"):
                lines.append("HTTP-JPEG URL: "
                             + redact_url_credentials(
                                 str(st["snapshot_url"])))
            if st.get("http_jpeg_last_success_at"):
                lines.append("HTTP-JPEG last frame: "
                             + str(st["http_jpeg_last_success_at"]))
            if st.get("http_jpeg_frame_age_s") is not None:
                lines.append("HTTP-JPEG frame age: "
                             + f"{float(st['http_jpeg_frame_age_s']):.1f}s")
            lines.append("HTTP-JPEG frozen: "
                         + ("yes" if st.get("http_jpeg_frozen") or st.get("stale")
                            else "no"))
            if st.get("http_jpeg_error"):
                lines.append("HTTP-JPEG last error: "
                             + str(st["http_jpeg_error"]))
        # Video decode (v1.11.0, old hardware): VA-API (GPU)
        # or CPU, and whether VA-API failed and fell back.
        hwaccel = str(st.get("hwaccel") or "cpu")
        decode = ("VA-API (GPU)" if hwaccel == "vaapi" else "CPU")
        if st.get("vaapi_fallback"):
            decode += " (VA-API failed, fell back to CPU)"
        lines.append("Video decode: " + decode)
        # The RTSP connection permanently uses one of the
        # camera's two stream slots — the owner was told,
        # and the report says so too. HA mode has no RTSP
        # connection, so the line stays RTSP-only.
        if str(st.get("source_mode") or "direct_rtsp") == "direct_rtsp":
            lines.append("Stream slots: this RTSP connection uses one "
                         "of the camera's two stream slots.")
        if str(st.get("source_mode") or "") == "http_jpeg":
            lines.append("Stream slots: none — HTTP-JPEG polls a "
                         "single frame per scan and holds no RTSP "
                         "stream slot.")
        if st.get("camera_last_frame_at"):
            lines.append("Last frame: "
                         + str(st["camera_last_frame_at"]))
        if st.get("frame_failures"):
            lines.append("Consecutive failed frames: "
                         + str(st["frame_failures"]))
        if st.get("camera_last_error"):
            lines.append("Camera last error: "
                         + str(st["camera_last_error"]))
        return lines
    @staticmethod
    def _camera_report_line(st: dict, settings: dict) -> str:
        """One plain line on the camera, for both reports.

        Shared by the full report and the learning report
        (v1.12.0): the chosen source's plain-words status, so
        the line never claims anything other than the one
        source detection uses.
        """
        _raw = str(st.get("camera_status") or "connecting")
        _plain = set(PanelState._CAMERA_STATUS_TEXT.values()) | set(
            PanelState._CAMERA_STATUS_TEXT_HA.values()) | set(
            PanelState._CAMERA_STATUS_TEXT_HTTP.values()) | {
            AUTO_REMOVED_MESSAGE, NO_CAMERA_MESSAGE}
        if _raw in _plain:
            status_text = _raw
        else:
            _map = (
                PanelState._CAMERA_STATUS_TEXT_HA
                if str(st.get("source_mode") or "")
                == "home_assistant_camera"
                else PanelState._CAMERA_STATUS_TEXT_HTTP
                if str(st.get("source_mode") or "")
                == "http_jpeg"
                else PanelState._CAMERA_STATUS_TEXT)
            status_text = _map.get(_raw, _map.get("connecting"))
        return "Camera: " + status_text

    def full_report(self) -> str:
        """Plain-text whole-app report (v1.9.0).

        One tap in the panel ("Copy full report") produces
        this: everything an outside eye needs to verify the
        app is functioning — detector + model fingerprint,
        camera, presence/activity, zones, counts, all
        non-secret settings, PC health, MQTT configuration,
        and the problems the app itself knows about. Built
        ONLY from what status() already reports, plus the
        model file's hash from disk, today's activity
        snapshots, and crash report NAMES: no log text, no
        frame bytes, and no secret value ever appears —
        password-kind settings print "set" / "not set" only,
        the per-boot form token is never included, and a
        section the panel cannot fill says so instead of
        guessing. A broken activity callable or an unreadable
        model file degrades its own section, never the
        whole report.
        """
        st = self.status()
        settings = st.get("settings") or {}
        out: list[str] = []

        def line(text: str = "") -> None:
            out.append(text)

        def section(title: str) -> None:
            line()
            line(title)
            line("-" * len(title))

        def mins(value) -> str:
            return (f"{float(value):.1f}"
                    if isinstance(value, (int, float)) else "—")

        line("Bearded Dragon Detector — full report")
        line("Generated: "
             + datetime.now().astimezone().isoformat())
        update = st.get("update") or {}
        line("Add-on version: " + str(
            update.get("current")
            or "unknown (no update check result)"))
        line("Panel started: " + str(st.get("started_at") or "unknown"))

        section("Detector")
        ai = st.get("ai_status") or {}
        line("Mode: " + str(st.get("mode") or "unknown")
             + (" (AI model on)" if ai.get("ai_on")
                else " (AI unavailable — motion is off)"
                if ai.get("mode") == "unavailable"
                else " (motion only)"))
        model_path = str(ai.get("model_path") or "").strip()
        if model_path:
            line("Model file: " + model_path)
            digest = _sha256_file(model_path)
            line("Model SHA-256 on disk: "
                 + (digest or "unavailable (cannot read the file)"))
            # v1 pin only would always fail a correct v3 file
            # (v3 pin e5ec4b0b...). Show the pin for the file
            # actually on disk: v3 pin when it matches v3,
            # otherwise the v1 pin, so a correct v3 is 'yes'.
            from model_download import EXPECTED_V3_SHA256 as _V3PIN
            _pin = _V3PIN if digest == _V3PIN else EXPECTED_SHA256
            line("Pinned model SHA-256: " + _pin)
            if digest:
                line("Model matches the pinned download: "
                     + ("yes" if digest == _pin
                        else "no — a different model is configured"))
        else:
            line("Model file: none configured ("
                 + ("AI unavailable — motion is off"
                    if ai.get("mode") == "unavailable"
                    else "motion only") + ")")
            line("Pinned model SHA-256: " + EXPECTED_SHA256)
        classes = ai.get("classes")
        line("Classes: " + (", ".join(classes) if classes
                             else "unavailable (labelmap cannot be read)"))
        # Model provenance (v1.12.0): the real inference
        # provider (probed with a real inference at load),
        # whether the model SHA is verified, and where the
        # class names came from — recorded at load, never
        # guessed. Model version is the pinned v1 release
        # only when the file matches it; the training dataset
        # revision and validation metrics are NOT recorded in
        # this codebase, so the report says so instead of
        # inventing them.
        if ai.get("model_version"):
            line("Model version: " + str(ai["model_version"]))
        else:
            line("Model version: unknown — the file does not "
                 "match the pinned v1 download")
        if ai.get("provider"):
            _label = {
                "CPUExecutionProvider": "CPU (ONNX Runtime)",
                "NCNN (CPU)": "CPU (NCNN)",
            }.get(str(ai["provider"]), str(ai["provider"]))
            line("Inference provider: " + _label
                 + (" (probed with a real inference at startup)"
                    if ai.get("provider_probed") else "")
                 + " — CPU on this box; go2rtc using the GPU "
                 "for decode is not inference, and is never "
                 "reported as GPU")
        if ai.get("sha_verified") is True:
            line("Model SHA verified: yes")
        elif ai.get("sha_verified") is False:
            line("Model SHA verified: no — no SHA was configured, "
                 "or it does not match the file on disk")
        if ai.get("sha_adopted"):
            # Upgrade migration (v1.12.0): the model still runs
            # on its adopted hash — not silently motion.
            line("Model SHA: adopted this run — no SHA was pinned "
                 "in the config, so the current file's hash is "
                 "the working reference"
                 + (f" ({str(ai.get('model_sha256') or '')[:12]}…). "
                    if ai.get("model_sha256") else ". ")
                 + "Set model SHA-256 in the add-on options to "
                 "pin it.")
        if ai.get("labelmap_source"):
            line("Class names from: " + str(ai["labelmap_source"]))
        if ai.get("labelmap_version") is not None:
            line("Label map version: "
                 + str(ai["labelmap_version"]))
        else:
            line("Label map version: not recorded")
        line("Training dataset revision: not recorded")
        line("Validation metrics: not recorded")
        if ai.get("model_error"):
            line("Model error: " + str(ai["model_error"]))

        section("Camera")
        line("Camera: " + str(st.get("camera_entity")
                               or "none configured"))
        camera_ok = st.get("camera_ok")
        line("Camera OK: " + ("yes" if camera_ok is True
                              else "no" if camera_ok is False
                              else "unknown"))
        line("Live view: " + str(st.get("live_source") or "none")
             + " (" + str(st.get("live_mode") or "unknown") + ")")
        line("Latest frame: " + str(st.get("frame_at") or "none yet")
             + (" (stale)" if st.get("stale") else ""))
        line("Camera failures today: " + str(st.get("failures_today")))
        if st.get("camera_error"):
            line("Camera last error: " + str(st.get("camera_error")))
        _fs = st.get("frame_source")
        _fe = st.get("frame_entity")
        line("Frame source: " + (f"{_fs} ({_fe})" if _fs else "none yet"))
        line(self._camera_report_line(st, settings))
        for _fl in self._camera_status_lines(st):
            line(_fl)

        section("Audio & handling")
        audio = st.get("audio") or {}
        line("Audio listening: "
             + ("on" if audio.get("enabled") else "off"))
        line("Audio status: " + str(audio.get("status") or "off"))
        line("Privacy: no audio is recorded or stored — the "
             "detector only measures how loud the room is, "
             "then discards the samples.")
        if audio.get("last_rms") is not None:
            line(f"Last noise level: RMS {audio.get('last_rms'):.4f}")
            line("Audio windows measured: " + str(audio.get("windows") if audio.get("windows") is not None else "unknown"))
            line("Audio ffmpeg alive: " + ("yes" if audio.get("ffmpeg_alive") else "no"))
        if audio.get("last_spike_at"):
            line("Last loud noise: " + str(audio["last_spike_at"]))
        handling = audio.get("last_handling") or {}
        if handling:
            direction = handling.get("direction")
            what = ("taken out" if direction == "taken_out"
                    else "put in" if direction == "put_in"
                    else "handled")
            line("Last possible handling: " + self.pet_display(cap=True)
                 + " " + what + " at "
                 + str(handling.get("at") or "unknown time")
                 + " — a loud noise plus a presence change, "
                 "not proof of a handling.")
        else:
            line("Last possible handling: none yet.")

        section("Presence")
        tracked = st.get("classes") or []
        if not tracked:
            line("No classes tracked.")
        for cls in tracked:
            present = cls.get("present")
            state = ("seen" if present is True
                     else "not seen" if present is False else "unknown")
            conf = cls.get("confidence")
            text = f"{cls.get('name')}: {state}"
            if isinstance(conf, (int, float)):
                text += f" (confidence {conf:.2f})"
            if cls.get("last_seen"):
                text += f", last seen {cls.get('last_seen')}"
            line(text)

        section("Activity today")
        summaries = None
        if self._activity_summary is not None:
            try:
                summaries = self._activity_summary()
            except Exception:
                summaries = None
        if not summaries:
            if not settings.get("activity_enabled"):
                line("Activity tracking is off "
                     "(activity_enabled is false).")
            else:
                line("Activity tracking is on but no activity "
                     "data is available.")
        else:
            for snap in summaries:
                text = (f"{snap.get('class')} ({snap.get('date')}): "
                        f"now in {snap.get('current_zone')}; "
                        f"basking {mins(snap.get('basking_minutes'))} min, "
                        f"hide {mins(snap.get('hide_minutes'))} min, "
                        f"feed {mins(snap.get('feed_minutes'))} min, "
                        f"elsewhere {mins(snap.get('elsewhere_minutes'))} min, "
                        f"unknown {mins(snap.get('unknown_minutes'))} min; "
                        f"{snap.get('basking_visits', 0)} basking visits; "
                        f"first seen {snap.get('first_seen') or '—'}, "
                        f"last seen {snap.get('last_seen') or '—'}")
                if snap.get("baseline_basking_minutes") is not None:
                    text += (f"; 14-day baseline basking "
                             f"{mins(snap.get('baseline_basking_minutes'))} "
                             f"min/day over {snap.get('baseline_days')} days")
                line(text)

        section("Diagnostics")
        diag = self._diagnostics_last
        if diag and diag.get("checks"):
            line("Last run: " + str(diag.get("at") or "unknown")
                 + " — " + str(diag.get("summary") or ""))
            for check in diag["checks"]:
                line(f"- {check.get('label')}: {check.get('status')} — "
                     f"{check.get('detail')}")
        else:
            line("Diagnostics have not been run yet — tap \"Run all "
                 "checks\" in the panel, or GET /api/diagnostics.")
        line("Camera status: " + str(st.get("camera_status") or "unknown"))
        hist = st.get("source_history") or []
        if hist:
            line("Frame source changes (every change is logged):")
            for entry in hist:
                line(f"  {entry.get('at')}: {entry.get('from')} -> "
                     f"{entry.get('to')} ({entry.get('reason')})")
        else:
            line("No frame source change has been recorded yet.")
        line(f"Inference runs: {st.get('inference_runs')}, "
             f"reused on identical frames: {st.get('inference_reused')}")

        section("Behaviour history")
        behaviour = self.behaviour_history()
        hourly = behaviour.get("hourly") or []
        trend = behaviour.get("trend") or []
        timeline = behaviour.get("timeline") or []
        if not hourly and not trend and not timeline:
            line("No behaviour history yet — activity tracking "
                 "records it once " + self.pet_display() + " is seen.")
        else:
            # v1.12.65 honest display (mirrors the panel): a zone
            # column only when that zone is defined, undefined
            # zones named in words, and elsewhere / unknown / rest
            # shown — the counters that hold most real days.
            zd = behaviour.get("zones_defined") or {
                "basking": True, "hide": True, "feed": True}
            zone_names = (("basking", "Basking"), ("hide", "Hide"),
                          ("feed", "Feed"))
            shown = [key for key, _name in zone_names if zd.get(key)]
            for key, name in zone_names:
                if not zd.get(key):
                    line(f"No {name} zone drawn — {key} time is "
                         "not tracked.")

            def zone_parts(row):
                return [f"{key} {row.get(key + '_s', 0) / 60:.1f}"
                        for key in shown]

            # Hide the empty report (owner's ask, 2026-10-27;
            # mirrors renderBehaviour in the panel): when nothing
            # actually happened, the tables and timeline below do
            # not print at all — only the zone notes above (setup
            # honesty, not activity data) stay. Activity means any
            # recorded zone / active / rest time or basking visit
            # in anything the report would show; unknown time
            # NEVER counts, and the timeline alone does not count
            # either (see renderBehaviour). Activity tracking OFF
            # is untouched: no tracker means no rows, which is the
            # "No behaviour history yet" case above, and the
            # explicit check here keeps that promise regardless.
            def _row_has_activity(row):
                for _k in ("basking_s", "hide_s", "feed_s",
                           "elsewhere_s", "active_s", "rest_s"):
                    try:
                        _v = float(row.get(_k) or 0)
                    except (TypeError, ValueError):
                        _v = 0.0
                    if _v > 0:
                        return True
                try:
                    return int(row.get("basking_visits") or 0) > 0
                except (TypeError, ValueError):
                    return False

            show_report = (
                settings.get("activity_enabled") is False
                or any(_row_has_activity(r) for r in hourly)
                or any(_row_has_activity(r) for r in trend))

            if hourly and show_report:
                head = " / ".join(shown + ["elsewhere", "unknown"])
                line(f"Today by hour (minutes {head}):")
                for h in hourly:
                    parts = zone_parts(h)
                    parts.append(
                        f"elsewhere {h.get('elsewhere_s', 0) / 60:.1f}")
                    parts.append(
                        f"unknown {h.get('unknown_s', 0) / 60:.1f}")
                    line(f"  {int(h.get('hour', 0)):02d}:00 — "
                         + ", ".join(parts))
            if trend and show_report:
                head = " / ".join(
                    shown + ["elsewhere", "unknown", "active", "rest"])
                line(f"Last {len(trend)} days (minutes {head}):")
                for d in trend:
                    parts = zone_parts(d)
                    parts.append(
                        f"elsewhere {d.get('elsewhere_s', 0) / 60:.1f}")
                    parts.append(
                        f"unknown {d.get('unknown_s', 0) / 60:.1f}")
                    parts.append(
                        f"active {d.get('active_s', 0) / 60:.1f}")
                    parts.append(
                        f"rest {d.get('rest_s', 0) / 60:.1f}")
                    line(f"  {d.get('date')} — " + ", ".join(parts))
            if timeline and show_report:
                line("Timeline (newest first):")
                for entry in timeline[:10]:
                    line(f"  {entry.get('ts')}: {entry.get('type')} "
                         f"({entry.get('zone') or ''}) "
                         f"{entry.get('detail') or ''}")

        section("Feeding")
        feeding_events = behaviour.get("feeding_events") or []
        if feeding_events:
            line("Possible feeding events (labelled possible — "
                 "not proof " + self.pet_display() + " ate):")
            for entry in feeding_events[:10]:
                conf = entry.get("confidence")
                line(f"  {entry.get('ts')}: possible feeding"
                     + (f" (confidence {conf:.2f})"
                        if isinstance(conf, (int, float)) else "")
                     + f" — verdict: {entry.get('verdict') or 'not answered'}")
        else:
            line("No possible feeding events yet.")
        line("Camera observations are not a veterinary diagnosis.")

        section("Zones")
        zones = st.get("zones") or []
        if not zones:
            line("No zones drawn.")
        for zone in zones:
            text = (f"{zone.get('name')}: {zone.get('shape')} "
                    f"({len(zone.get('points') or [])} points)")
            if zone.get("classic"):
                text += f" [classic: {zone.get('classic')}]"
            line(text)

        section("Cage objects")
        cage = st.get("cage_objects") or []
        if not cage:
            line("No cage objects saved.")
        for obj in cage:
            moved = obj.get("moved_to")
            line(f"{obj.get('name')}: {obj.get('status')}"
                 + (f" (status at {obj.get('status_at')})"
                    if obj.get("status_at") else "")
                 + (f", moved to {moved}" if moved else "")
                 + (", baseline saved" if obj.get("has_baseline")
                    else ", no baseline yet")
                 + f", box {obj.get('box')}")

        section("Object suggestions")
        sugg = st.get("object_suggestions") or []
        osug = st.get("object_suggest") or {}
        line(f"Object check runs: {osug.get('runs')}")
        line(f"Object check model available: {osug.get('model_available')}")
        if osug.get("message"):
            line(f"Object check: {osug.get('message')}")
        if not sugg:
            line("No object suggestions yet.")
        for s in sugg:
            line(f"{s.get('object_name') or s.get('object') or s.get('name')}: "
                 f"{s.get('suggested_name') or s.get('suggested_label') or s.get('suggestion') or s.get('label') or ''}"
                 + (f" (score {s.get('score')})" if s.get('score') is not None else ""))

        section("Counts")
        _snap_total = st.get('snapshot_total')
        _snap_total = _snap_total if isinstance(_snap_total, int) \
            else st.get('snapshot_count')
        line(f"Snapshots kept: {_snap_total} "
             f"({st.get('snapshot_count')} to teach, "
             f"{st.get('taught_snapshot_count') or 0} already taught)")
        line("Frames waiting for an answer: "
             f"{st.get('uncertain_waiting')}")
        line(f"Lessons given: {st.get('lessons_total')}")
        events = st.get("events") or []
        line(f"Presence events kept: {len(events)}")
        for event in events[:10]:
            line(f"  {event.get('at')}: {event.get('kind')} "
                 f"{event.get('class')}")

        section("Settings (non-secret)")
        if not settings:
            line("No settings reported.")
        for key in sorted(settings):
            value = settings[key]
            low = key.lower()
            if key == "snapshot_url":
                line(f"{key}: {redact_url_credentials(str(value))}")
            elif (key in _REPORT_SECRET_KEYS
                    or "password" in low or "token" in low
                    or "secret" in low):
                line(key + ": "
                     + ("set" if str(value).strip()
                        not in ("", "not set") else "not set"))
            elif isinstance(value, (list, dict)):
                line(f"{key}: {value!r}")
            else:
                line(f"{key}: {value}")

        section("PC health")
        sys = st.get("system") or {}

        def sysline(label: str, value, unit: str = "") -> None:
            line(f"{label}: "
                 + (f"{value}{unit}" if value is not None
                    else "not available"))

        sysline("CPU", sys.get("cpu_percent"), "%")
        sysline("CPU temperature", sys.get("cpu_temp_c"), " °C")
        sysline("Memory", sys.get("mem_percent"), "%")
        sysline("Load (1 min)", sys.get("load1"))
        sysline("GPU", sys.get("gpu_percent"), "%")

        section("MQTT")
        line("Broker: "
             + str(settings.get("mqtt_host")
                   or "(from Home Assistant Supervisor)")
             + ":" + str(settings.get("mqtt_port") or ""))
        line("TLS: " + str(settings.get("mqtt_use_tls")))
        line("Username: " + str(settings.get("mqtt_username")
                                 or "(none)"))
        line("Discovery prefix: "
             + str(settings.get("discovery_prefix") or ""))
        line("Live connection state is not tracked by the panel. "
             "The detector only starts once the broker answers at "
             "startup; if the broker does not answer, the add-on "
             "exits with 'MQTT unavailable'.")

        section("Problems")
        problems = []
        if st.get("camera_ok") is False:
            problems.append("Camera is offline (camera_ok is false).")
        if st.get("camera_ok") is False and st.get("camera_error"):
            problems.append("Camera last error: "
                            + str(st.get("camera_error")) + ".")
        if st.get("stale"):
            problems.append("Latest frame is stale.")
        if (st.get("failures_today") or 0) > 0:
            problems.append("Camera failures today: "
                            f"{st.get('failures_today')}.")
        if update:
            problems.append("Add-on update available: "
                            f"{update.get('current')} -> "
                            f"{update.get('latest')}.")
        names = _crash_report_names(self._crash_log_dir)
        if names:
            problems.append("Crash reports on disk: "
                            + ", ".join(names)
                            + " (names only — contents stay on the box).")
        elif names is None:
            problems.append("Crash report folder is not available "
                            "to the panel.")
        if problems:
            for problem in problems:
                line("- " + problem)
        else:
            line("None noted.")
        return "\n".join(out) + "\n"

    def learning_report(self) -> str:
        """Plain-text learning report (v1.9.7).

        The AI's feedback to Muse: a readout and download of
        (1) whether the AI is actually detecting with its model
        right now, and (2) how its learning is going — lessons
        given, frames still waiting, and what it is getting
        wrong. The owner hands this to their AI assistant, which uses it to help
        the AI learn (more lessons of a kind, a retrain, a
        threshold change). So it is built ONLY from what
        status() already reports plus the feedback store
        (ask_status + lessons_status) — counts, never invented
        progress — and it says plainly that lessons are training
        data for the NEXT model: they never change the running
        detector, a new model has to be trained from them and
        installed before the AI gets any better. No secret value
        ever appears: no settings are printed at all, only the
        model file path and its hash.
        """
        st = self.status()
        out: list[str] = []

        def line(text: str = "") -> None:
            out.append(text)

        def section(title: str) -> None:
            line()
            line(title)
            line("-" * len(title))

        line("Bearded Dragon Detector — learning report")
        line("Generated: "
             + datetime.now().astimezone().isoformat())
        update = st.get("update") or {}
        line("Add-on version: " + str(
            update.get("current")
            or "unknown (no update check result)"))
        line("Panel started: " + str(st.get("started_at") or "unknown"))

        section("Detection")
        ai = st.get("ai_status") or {}
        line("Mode: " + str(st.get("mode") or "unknown")
             + (" (AI model on)" if ai.get("ai_on")
                else " (AI unavailable — motion is off)"
                if ai.get("mode") == "unavailable"
                else " (motion only)"))
        model_path = str(ai.get("model_path") or "").strip()
        if model_path:
            line("Model file: " + model_path)
            digest = _sha256_file(model_path)
            line("Model SHA-256 on disk: "
                 + (digest or "unavailable (cannot read the file)"))
            # v1 pin only would always fail a correct v3 file
            # (v3 pin e5ec4b0b...). Show the pin for the file
            # actually on disk: v3 pin when it matches v3,
            # otherwise the v1 pin, so a correct v3 is 'yes'.
            from model_download import EXPECTED_V3_SHA256 as _V3PIN
            _pin = _V3PIN if digest == _V3PIN else EXPECTED_SHA256
            line("Pinned model SHA-256: " + _pin)
            if digest:
                line("Model matches the pinned download: "
                     + ("yes" if digest == _pin
                        else "no — a different model is configured"))
        else:
            line("Model file: none configured ("
                 + ("AI unavailable — motion is off"
                    if ai.get("mode") == "unavailable"
                    else "motion only") + ")")
            if ai.get("mode") == "unavailable":
                line("No AI model configured and motion is off "
                     "— detection is unavailable, so nothing "
                     "here is the AI recognising "
                     + self.pet_display() + ".")
            else:
                line("No AI model configured — detection is "
                     "motion only, so nothing here is the AI "
                     "recognising " + self.pet_display() + ".")
        classes = ai.get("classes")
        line("Classes: " + (", ".join(classes) if classes
                             else "unavailable (labelmap cannot be read)"))
        tracked = st.get("classes") or []
        if not tracked:
            line("No classes tracked.")
        for cls in tracked:
            present = cls.get("present")
            state = ("seen" if present is True
                     else "not seen" if present is False else "unknown")
            conf = cls.get("confidence")
            text = f"{cls.get('name')}: {state}"
            if isinstance(conf, (int, float)):
                text += f" (confidence {conf:.2f})"
            if cls.get("last_seen"):
                text += f", last seen {cls.get('last_seen')}"
            line(text)
        camera_ok = st.get("camera_ok")
        line("Camera OK: " + ("yes" if camera_ok is True
                              else "no" if camera_ok is False
                              else "unknown"))
        _fs = st.get("frame_source")
        _fe = st.get("frame_entity")
        line("Frame source: " + (f"{_fs} ({_fe})" if _fs else "none yet"))
        line(self._camera_report_line(st, st.get("settings") or {}))
        for _fl in self._camera_status_lines(st):
            line(_fl)

        section("Learning")
        ask = self.ask_status()
        lessons, total = self.lessons_status()
        line(f"Lessons given: {total}")
        line(f"Yes: {ask.get('yes', 0)}")
        line(f"No: {ask.get('no', 0)}")
        line(f"Boxed: {ask.get('boxed', 0)}")
        _bpc = ask.get("boxed_per_class") or {}
        if _bpc:
            line("Boxed per class: " + ", ".join(
                f"{c} {n}" for c, n in sorted(
                    _bpc.items(), key=lambda kv: learn.CLASS_INDEX.get(kv[0], 99))))
        _learn_state = learn.load_state(self._learn_state_path)
        _cand = _learn_state.get("candidate") or {}
        if _cand.get("classes"):
            line("Candidate classes: " + ", ".join(_cand["classes"]))
        _prom = _learn_state.get("promoted_model") or {}
        if _prom.get("classes"):
            line("Promoted model classes: " + ", ".join(_prom["classes"]))
        # Nightly morning record (v1.12.53): same dated words
        # as the panel Learn section and the Learn report.
        _nightly = _learn_state.get("nightly") or {}
        if _nightly.get("text"):
            line(str(_nightly["text"]))
        line("Frames waiting for your answer: "
             f"{ask.get('awaiting', 0)}")
        nxt = ask.get("next")
        if nxt:
            line("Newest frame waiting: "
                 + str(nxt.get("filename") or "")
                 + (f" at {nxt.get('timestamp')}"
                    if nxt.get("timestamp") else "")
                 + (f" (confidence {nxt.get('confidence')})"
                    if nxt.get("confidence") is not None else ""))
        if not total:
            line("No lessons yet — answers you give in the Teach "
                 "the AI spot will show up here.")
        else:
            line("Newest lessons:")
            for lesson in lessons[:10]:
                text = ("  " + str(lesson.get("ts") or "unknown time")
                        + ": " + str(lesson.get("verdict"))
                        + " — " + str(lesson.get("stored_name")))
                if lesson.get("source_frame"):
                    text += (" (from "
                             + str(lesson.get("source_frame")) + ")")
                line(text)

        section("What the AI is telling Muse")
        no_lessons = [l for l in lessons
                      if l.get("verdict") == "no"]
        line("Times corrected (said " + self.pet_display()
             + ", was wrong): "
             f"{ask.get('no', 0)}")
        for lesson in no_lessons[:10]:
            line("  " + str(lesson.get("ts") or "unknown time")
                 + ": " + str(lesson.get("stored_name")))
        line("Frames it is unsure about (waiting for your answer): "
             f"{ask.get('awaiting', 0)}")
        if not ask.get("boxed", 0):
            line("No boxed lessons yet — a drawn box is the "
                 "strongest training example the AI can get.")
        line()
        line("These lessons are training data for the next model. "
             "They never change the running detector — a new model "
             "has to be trained from them and installed before the "
             "AI gets any better. Hand this report to Muse: it is "
             "the AI's feedback on what it is getting wrong and "
             "what it still needs to learn.")
        return "\n".join(out) + "\n"

    def learn_report(self) -> str:
        """Plain-text Learn bug report (v1.12.25).

        One tap in the Teach -> Learn section ("Copy Learn
        report") produces this, so the owner can paste it to
        Muse instead of describing a failed cycle from memory.
        It is built ONLY from learn_status() (public_state:
        status, last_error, gate_report, package, cycle — never
        a key), lesson counts, and the running model/version
        from status(). It never prints a secret: the Kaggle key
        appears only as "key set: yes/no", never the value, never
        a fragment, and the key's field name is not printed at
        all. A running cycle reports running + step, never a
        stale failed line (last_error is shown only when the
        status is actually failed). No state file yet means the
        report says so honestly, with no invented numbers.
        """
        lst = self.learn_status()
        st = self.status()
        out: list[str] = []

        def line(text: str = "") -> None:
            out.append(text)

        def section(title: str) -> None:
            line()
            line(title)
            line("-" * len(title))

        line("Bearded Dragon Detector — Learn report")
        line("Generated: "
             + datetime.now().astimezone().isoformat())
        update = st.get("update") or {}
        line("Add-on version: " + str(
            update.get("current")
            or "unknown (no update check result)"))
        line("Panel started: " + str(st.get("started_at") or "unknown"))
        ai = st.get("ai_status") or {}
        line("Running model: " + str(ai.get("model_path") or "none")
             + (f" (version {ai.get('model_version')})"
                if ai.get("model_version") else ""))

        section("Learn sign-in")
        line("Learning on: " + ("yes" if lst.get("enabled") else "no"))
        line("Signed in as: " + (str(lst.get("username"))
                                  if lst.get("username") else "not signed in"))
        line("Kaggle key set: " + ("yes" if lst.get("token_set") else "no"))
        username = str(lst.get("username") or "")
        line("Dataset: " + (username + "/animal-detector-dataset"
                            if username
                            else "unknown (not signed in)"))

        section("Learn cycle")
        has_state = os.path.isfile(self._learn_state_path)
        if not has_state:
            line("Learn state: none yet — no Prepare, Start, or "
                 "cycle has been recorded.")
        running = bool(lst.get("cycle_running"))
        cycle = lst.get("cycle") or {}
        line("Cycle status: " + str(lst.get("status") or "unknown"))
        if running:
            line("Cycle: running — step "
                 + str(cycle.get("step") or "unknown")
                 + (f" (run {cycle.get('run_slug')}"
                    if cycle.get("run_slug") else "")
                 + (f", attempt {cycle.get('attempt')})"
                    if cycle.get("attempt") else ")")
                 if cycle else " (step unknown)")
            line("Note: a previous cycle error is not shown while "
                 "a cycle is running.")
        else:
            if cycle:
                line("Cycle: run " + str(cycle.get("run_slug") or "unknown")
                     + ", attempt " + str(cycle.get("attempt") or "unknown")
                     + ", step " + str(cycle.get("step") or "unknown")
                     + (f", dataset version "
                        f"{cycle.get('dataset_version')}"
                        if cycle.get("dataset_version") is not None
                        else ""))
            if lst.get("status") == "failed":
                line("Last error: " + str(lst.get("last_error")
                                          or "unknown (no reason recorded)"))
                gate = lst.get("gate_report") or {}
                reasons = gate.get("reasons") or []
                if reasons:
                    line("Gate reasons: " + "; ".join(str(r) for r in reasons))
                if gate.get("outcome"):
                    line("Gate outcome: " + str(gate.get("outcome")))
        pkg = lst.get("package") or {}
        if pkg:
            line("Package: merged " + str(pkg.get("merged"))
                 + ", skipped " + str(pkg.get("skipped"))
                 + ", rebox queue " + str(pkg.get("rebox_queue"))
                 + ", days " + str(pkg.get("days")))
        else:
            line("Package: none staged yet.")
        # Nightly morning record (v1.12.53): the dated result
        # of last night's automatic run, if one happened.
        # Same words as the panel (learn.nightly_text).
        _nightly = lst.get("nightly") or {}
        if _nightly.get("text"):
            line(str(_nightly["text"]))
        else:
            line("Last night: no nightly run recorded yet.")

        section("Lessons")
        try:
            ask = self.ask_status()
            _lessons, total = self.lessons_status()
        except Exception:
            ask, total = {}, 0
        line(f"Lessons given: {total}")
        line(f"Yes: {ask.get('yes', 0)}")
        line(f"No: {ask.get('no', 0)}")
        line(f"Boxed: {ask.get('boxed', 0)}")
        line("Frames waiting for your answer: "
             f"{ask.get('awaiting', 0)}")
        line()
        line("Safe to paste to Muse: this report contains no "
             "Kaggle key, password, or token.")
        return "\n".join(out) + "\n"

    def _resolved_zones(self) -> list:
        """The Zones drawer's zone list (Zones v2, v1.7.0):
        zones_json parsed when it holds a list, else the
        classic-seeded list — an existing calibration appears
        intact. A malformed zones_json must never crash the
        panel: log it (no value beyond the error's own words)
        and fall back to the classic seed."""
        settings = dict(self._settings)
        raw = settings.get("zones_json")
        if isinstance(raw, str) and raw.strip() not in ("", "[]"):
            try:
                return parse_zones_json(raw)
            except ConfigError as exc:
                log.warning(
                    "zones_json in saved options is malformed (%s) "
                    "— the Zones section falls back to the classic "
                    "zone values", exc)
                return seed_zones_from_classics(settings)
        if isinstance(raw, str) and raw.strip() == "[]":
            return []
        return seed_zones_from_classics(settings)

    def _all_snapshots(self) -> list[str]:
        """Every snapshot filename, newest first (names sort by time)."""
        try:
            names = [
                name for name in os.listdir(self.snapshot_dir)
                if _SNAP_NAME.match(name)
                and os.path.isfile(os.path.join(self.snapshot_dir, name))
            ]
        except OSError:
            return []
        names.sort(reverse=True)
        return names

    def _taught_snapshot_names(self) -> set[str]:
        """Snapshot basenames already taught (v1.12.19).

        Read from the lessons index (feedback/verdicts.jsonl):
        every lesson whose recorded source_frame is a snapshot
        basename (yes/no/boxed — the verdict a snapshot lesson
        is filed as) counts as taught, whatever the verdict.
        Uncertain-frame and live-frame lessons never match a
        snapshot basename, so they never hide a snapshot. A
        lesson whose source cannot be matched (corrupt index
        line, missing source_frame, or a snapshot file renamed
        or deleted since) simply does not exclude anything —
        that snapshot stays in the queue, and is never deleted
        on the strength of a guess. A broken/missing index
        degrades to an empty set, never a broken status call.
        """
        taught: set[str] = set()
        try:
            index_path = os.path.join(self.feedback_root, "verdicts.jsonl")
            with open(index_path, encoding="utf-8") as fh:
                lines = fh.read().splitlines()
        except OSError:
            return taught
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            if str(record.get("verdict", "")).strip().lower() not in (
                    "yes", "no", "boxed"):
                continue
            source = record.get("source_frame")
            if not isinstance(source, str) or not source:
                continue
            taught.add(os.path.basename(source))
        return taught

    def _untaught_snapshots(self) -> list[str]:
        """All snapshots minus already-taught ones, newest first."""
        taught = self._taught_snapshot_names()
        return [n for n in self._all_snapshots() if n not in taught]

    def snapshots(self, limit: int = 8) -> list[str]:
        # The gallery list: untaught only (v1.12.19). The full
        # on-disk list is still _all_snapshots(), used for
        # serving and Zones-canvas fallback / membership checks.
        return self._untaught_snapshots()[:limit]

    def _uncertain_count(self) -> int:
        if not self.uncertain_dir:
            return 0
        return len(glob.glob(os.path.join(self.uncertain_dir, "uncertain_*.jpg")))

    def ask_status(self) -> dict:
        """The ask spot's data (v1.5.4; teach list v1.9.0):
        lesson counts plus the unanswered frames, from
        app/feedback.py.

        {"awaiting", "yes", "no", "boxed", "next", "frames"}
        where next is {"filename", "timestamp", "confidence"}
        for the newest unanswered frame, or None when there is
        nothing to ask, and frames is that same metadata for
        EVERY unanswered frame, newest first — the teach
        list's rows. feedback.py reports only metadata
        the collector actually recorded (timestamp/confidence
        parsed from the filename, None when unparseable) —
        nothing is invented here either. A feedback failure
        must never break the panel's status, so any error
        degrades to all-zeros with next None and no frames.
        """
        try:
            counts = feedback.summary(self.feedback_root, self.uncertain_dir)
            frames = feedback.list_unanswered(self.uncertain_dir)
        except Exception:  # the ask spot is an extra, never a fault
            return {"awaiting": 0, "yes": 0, "no": 0, "boxed": 0,
                    "boxed_per_class": {}, "object_lessons": 0,
                    "next": None, "frames": []}
        slim = [
            {
                "filename": entry["filename"],
                "timestamp": entry["timestamp"],
                "confidence": entry["confidence"],
            }
            for entry in frames
        ]
        return {
            "awaiting": counts["awaiting"],
            "yes": counts["yes"],
            "no": counts["no"],
            "boxed": counts.get("boxed", 0),
            "boxed_per_class": counts.get("boxed_per_class", {}),
            "object_lessons": counts.get("object_lessons", 0),
            "next": slim[0] if slim else None,
            "frames": slim,
        }

    def lessons_status(self) -> tuple[list, int]:
        """The "Lessons you've given" list's data (v1.9.0):
        (lessons, total) from feedback.list_lessons — the
        newest lessons, capped, plus the store's total, each
        lesson slimmed to exactly what its row shows (when,
        verdict, filed picture's name, the drawn box when one
        was filed, and the recorded source). Read-only. Any
        feedback failure degrades to ([], 0), never a fault."""
        try:
            lessons, total = feedback.list_lessons(self.feedback_root)
        except Exception:  # the lessons list is an extra, never a fault
            return [], 0
        slim = [
            {
                "ts": entry["ts"],
                "verdict": entry["verdict"],
                "stored_name": entry["stored_name"],
                "box": entry["box"],
                "boxes": entry.get("boxes", []),
                "classes": entry.get("classes", []),
                "source_frame": entry["source_frame"],
            }
            for entry in lessons
        ]
        return slim, total

    def progress_status(self, ask: dict,
                        snapshots_waiting: int) -> dict:
        """The Progress section's figures (v1.12.77).

        The phone app's Progress block, fed from THIS app's
        own records — never from the phone's queues, which
        this app cannot see: lessons still waiting on the
        phone to be sent have no figure here, by design.
        Lessons come from one full pass over the feedback
        store (the same records list_lessons totals):
        the filed total, how many arrived from the phone
        (their stored names carry the phone_ prefix the
        phone-lesson handler files under), and the verdict
        split. Teach waiting is the ask's awaiting count —
        the questions this app is holding for answers.
        Learn is the panel's own learn status, slimmed to
        its state word plus the nightly line. Display only:
        this reads and never writes."""
        try:
            entries, total = feedback.list_lessons(
                self.feedback_root, limit=1000000)
        except Exception:
            entries, total = [], 0

        def _verdicts(v):
            return sum(1 for e in entries
                       if e.get("verdict") == v)

        phone = sum(
            1 for e in entries
            if str(e.get("stored_name") or "").startswith("phone_"))
        try:
            ls = self.learn_status()
        except Exception:
            ls = {}
        try:
            nightly = learn.nightly_text(ls.get("nightly"))
        except Exception:
            nightly = ""
        return {
            "lessons": {"total": total, "phone": phone,
                        "yes": _verdicts("yes"),
                        "no": _verdicts("no"),
                        "boxed": _verdicts("boxed")},
            "teach": {
                "awaiting": int((ask or {}).get("awaiting") or 0),
                "snapshots_waiting": int(snapshots_waiting or 0)},
            "learn": {"status": ls.get("status") or "off",
                      "enabled": bool(ls.get("enabled")),
                      "nightly_text": nightly},
        }

    def lesson_bytes(self, verdict: str, name: str) -> bytes | None:
        """One filed lesson picture by verdict + name; anything
        else is refused (v1.9.0).

        The same membership discipline as uncertain_bytes: the
        verdict must be one of the three lesson folders, the
        name must be a plain basename AND one
        feedback.list_lessons reports (checked against the
        uncapped store, so a lesson beyond the display cap is
        still a real lesson — though the page only links the
        ones it shows) — no path ever leaves the feedback
        folder's verdict subfolder.
        """
        if verdict not in feedback.VERDICTS \
                and verdict != feedback.BOXED_VERDICT:
            return None
        if not name or ".." in name or "/" in name or "\\" in name:
            return None
        try:
            lessons, _total = feedback.list_lessons(
                self.feedback_root, limit=None)
        except Exception:
            return None
        known = {entry["stored_name"] for entry in lessons
                 if entry["verdict"] == verdict}
        if name not in known:
            return None
        try:
            with open(os.path.join(
                    self.feedback_root, verdict, name), "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def download_model(self, version: str = "v1") -> tuple[bool, str]:
        """Run the caller-supplied model downloader, if any.

        The downloader (app/model_download.py) fetches exactly
        one pinned, fingerprint-verified file — the one for
        ``version`` ("v1" or "v3", its own release asset);
        this state only delegates. Without one, the honest
        answer is that the download is not available here.
        """
        if self._model_downloader is None:
            return False, "Model download is not available on this page."
        return self._model_downloader.download(version)

    def uncertain_bytes(self, name: str) -> bytes | None:
        """One uncertain frame by name; anything else is refused.

        The same traversal discipline as snapshot_bytes: the name
        must be a plain basename AND one feedback.list_unanswered
        reports for the uncertain dir — no path ever leaves
        uncertain_dir.
        """
        if not name or ".." in name or "/" in name or "\\" in name:
            return None
        if not self.uncertain_dir:
            return None
        known = {entry["filename"]
                 for entry in feedback.list_unanswered(self.uncertain_dir)}
        if name not in known:
            return None
        try:
            with open(os.path.join(self.uncertain_dir, name), "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def snapshot_bytes(self, name: str) -> bytes | None:
        """One snapshot by name; anything else is refused.

        The name must match the snapshot pattern AND be one the
        directory scan reports — no path ever leaves snapshot_dir.
        """
        if not name or ".." in name or not _SNAP_NAME.match(name):
            return None
        if name not in self._all_snapshots():
            return None
        try:
            with open(os.path.join(self.snapshot_dir, name), "rb") as fh:
                return fh.read()
        except OSError:
            return None


def _make_handler(state: PanelState):
    class PanelHandler(BaseHTTPRequestHandler):
        server_version = "AnimalDetectorPanel/1"
        protocol_version = "HTTP/1.1"

        def do_GET(self):  # noqa: N802 (handler API name)
            path = urlparse(self.path).path
            if path in ("/", "/index.html"):
                page = (_PAGE_HTML
                        .replace("__PANEL_TOKEN__", state.form_token)
                        .replace("__PET_NAME_CAP__",
                                 state.pet_display(cap=True))
                        .replace("__PET_NAME__", state.pet_display())
                        # Dragon Learner download: the section
                        # is rendered server-side from the phone
                        # update feed (cached, pinned fallback),
                        # before the pairing substitution below —
                        # the feed values are strictly validated
                        # (plain x.y.z version, this project's own
                        # release-asset URL), so nothing the feed
                        # says can pose as a later placeholder.
                        .replace("__LEARNER_SECTION__",
                                 state.learner_section_html())
                        # Phone pairing (v1.12.59): the Connect
                        # section is rendered server-side from the
                        # pairing provider (the payload is a secret
                        # and never travels via /api/status); it is
                        # substituted LAST so its content is never
                        # scanned by the replacements above.
                        .replace("__PAIRING_SECTION__",
                                 state.pairing_section_html()))
                self._send(200, page.encode("utf-8"),
                           "text/html; charset=utf-8")
            elif path == "/api/standalone-trainer/settings":
                runner = state.standalone_trainer
                self._send_json(200, {"name": runner.name, "url": runner.url} if runner else {})
            elif path == "/api/standalone-trainer/status":
                runner = state.standalone_trainer
                result = runner.request("status") if runner else {}
                self._send_json(200, {**result, "configured": runner is not None,
                                      "name": runner.name if runner else "",
                                      "secondary_camera": bool(state._settings.get("secondary_camera_entity"))})
            elif path == "/api/status":
                self._send(200, json.dumps(state.status()).encode("utf-8"),
                           "application/json")
            elif path == "/health":
                # Watchdog probe (audit H1, v1.12.9): Supervisor
                # hits this against the container IP + port
                # (see config.yaml watchdog). Deliberately a
                # bare "ok" — no state, no lock, no auth, no
                # settings, nothing that could leak or flap.
                # Liveness only: it means "process and panel
                # thread alive", NOT "camera healthy" — a camera
                # outage is a handled state and must never
                # trigger a watchdog restart.
                self._send(200, b"ok", "text/plain; charset=utf-8")
            elif path == "/api/learn/status":
                # Kaggle login status: Ingress-authenticated read,
                # username + token_set only — the key never leaves
                # the server in any response.
                self._send(200, json.dumps(state.learn_status()).encode("utf-8"),
                           "application/json")
            elif path == "/api/report":
                # Full app report (v1.9.0): a read like
                # /api/status on the same Ingress-authenticated
                # channel — plain text, copied by the panel's
                # "Copy full report" button, never posted anywhere.
                self._send(200, state.full_report().encode("utf-8"),
                           "text/plain; charset=utf-8")
            elif path == "/api/learning-report":
                # Learning progress report (v1.9.7): the AI's
                # feedback to Muse — plain text, downloaded by
                # the panel's "Download learning report" link.
                # Same Ingress-authenticated channel as
                # /api/report; never posted anywhere.
                self._send(200, state.learning_report().encode("utf-8"),
                           "text/plain; charset=utf-8",
                           extra_headers={
                               "Content-Disposition":
                                   "attachment; filename="
                                   "\"animal-detector-learning-report.txt\""})
            elif path == "/api/learn-report":
                # Learn bug report (v1.12.25): plain text, copied
                # by the panel's "Copy Learn report" button, never
                # posted anywhere. Safe to paste: learn_report()
                # never includes a key or password value.
                self._send(200, state.learn_report().encode("utf-8"),
                           "text/plain; charset=utf-8")
            elif path == "/api/diagnostics":
                # v1.10.0: the last diagnostics run (or an empty
                # "not run yet" result) as JSON.
                result = state._diagnostics_last or {
                    "checks": [], "summary": "not run yet", "at": None}
                self._send(200, json.dumps(result).encode("utf-8"),
                           "application/json")
            elif path == "/api/diagnostics-report":
                # v1.10.0: plain-text diagnostics report download.
                self._send(200, state.diagnostics_report().encode("utf-8"),
                           "text/plain; charset=utf-8",
                           extra_headers={
                               "Content-Disposition":
                                   "attachment; filename="
                                   "\"animal-detector-diagnostics.txt\""})
            elif path == "/api/diagnostics-bundle":
                # Diagnostics & downloads bundle: one plain-text
                # file assembled by PanelState.diagnostics_bundle
                # from the existing report generators. The query
                # token is CSRF protection only (Ingress HA auth
                # is the boundary, per audit item 33) — it is
                # checked, never rotated, so the panel tick
                # keeps working after a download.
                query = parse_qs(urlparse(self.path).query)
                token = query.get("token", [""])[0]
                if not hmac.compare_digest(token, state.form_token):
                    self._send(403, b"invalid form token",
                               "text/plain; charset=utf-8")
                else:
                    text, meta = state.diagnostics_bundle()
                    if meta.get("too_large"):
                        self._send(500, text.encode("utf-8"),
                                   "text/plain; charset=utf-8")
                    else:
                        stamp = datetime.now().astimezone().strftime(
                            "%Y%m%d-%H%M%S")
                        self._send(
                            200, text.encode("utf-8"),
                            "text/plain; charset=utf-8",
                            extra_headers={
                                "Content-Disposition":
                                    "attachment; filename="
                                    f'"bearded-dragon-diagnostics-'
                                    f'{stamp}.txt"'})
            elif path == "/pairing/qr":
                # Phone pairing QR (v1.12.59): the pairing link as
                # an SVG QR code, rendered locally by
                # app/qrencode.py. Follows the diagnostics-bundle
                # query-token pattern exactly — the query token is
                # CSRF protection only (Ingress HA auth is the
                # boundary), checked, never rotated. The payload
                # carries the broker password, so it is served
                # nowhere else and never logged.
                query = parse_qs(urlparse(self.path).query)
                given = query.get("token", [""])[0]
                if not hmac.compare_digest(given, state.form_token):
                    self._send(403, b"invalid form token",
                               "text/plain; charset=utf-8")
                else:
                    svg = state.pairing_qr_svg()
                    if svg is None:
                        self._send(404, b"pairing not available",
                                   "text/plain; charset=utf-8")
                    else:
                        self._send(200, svg.encode("utf-8"),
                                   "image/svg+xml")
            elif path == "/frame.jpg":
                data = state.frame()
                if data is None:
                    self._send(404, b"no frame yet", "text/plain")
                else:
                    self._send(200, data, "image/jpeg")
            elif path == "/live.mjpg":
                self._stream_live()
            elif path == "/liveframe.jpg":
                # One frozen live frame (v1.6.0): the draw-the-
                # box canvas for the live moment, and the Zones
                # drawer's canvas. Serving it freezes the frame
                # in PanelState with a freeze id, sent back as a
                # header so a later save can prove it is filing
                # the exact frame that was drawn on. 404 when
                # there is no live frame — never a faked picture.
                data, freeze_id = state.freeze_live_frame()
                if data is None:
                    self._send(404, b"no live frame yet", "text/plain")
                else:
                    self._send(200, data, "image/jpeg",
                               extra_headers={
                                   "X-Freeze-Id": str(freeze_id)})
            elif path == "/saved-zones-picture.jpg":
                # The saved Zones manual picture (see
                # zones_picture_save_live): fixed filename, no
                # path input, 404 when no manual picture saved.
                data = state.zones_picture_bytes()
                if data is None:
                    self._send(404, b"no zones picture saved", "text/plain")
                else:
                    self._send(200, data, "image/jpeg")
            elif path == "/art/hero.jpg":
                # Panel art (v1.9.2): the pet banner at the
                # top of the page. The bytes live in
                # app/hero_art.py as base64 text, so the art
                # ships with the code — nothing extra to upload,
                # and it is there on a fresh install.
                self._send(200, hero_jpeg(), "image/jpeg")
            elif path.startswith("/snapshots/"):
                data = state.snapshot_bytes(unquote(path[len("/snapshots/"):]))
                if data is None:
                    self._send(404, b"not found", "text/plain")
                else:
                    self._send(200, data, "image/jpeg")
            elif path.startswith("/uncertain/"):
                data = state.uncertain_bytes(
                    unquote(path[len("/uncertain/"):]))
                if data is None:
                    self._send(404, b"not found", "text/plain")
                else:
                    self._send(200, data, "image/jpeg")
            elif path.startswith("/lessons/"):
                # One filed lesson's picture (v1.9.0): the
                # Lessons list's thumbnails. Verdict + name only,
                # membership-checked in lesson_bytes.
                rest = unquote(path[len("/lessons/"):])
                parts = rest.split("/", 1)
                data = state.lesson_bytes(parts[0], parts[1]) \
                    if len(parts) == 2 else None
                if data is None:
                    self._send(404, b"not found", "text/plain")
                else:
                    self._send(200, data, "image/jpeg")
            else:
                self._send(404, b"not found", "text/plain")

        def _stream_live(self):
            """MJPEG stream of the live view's newest frames.

            Polls the attached source for a new sequence number and
            writes each fresh frame as one multipart part. Runs until
            the viewer goes away or the panel server stops.

            RTSP mode (v1.12.0): the source is always on (the
            worker's shared ffmpeg session), so there is no
            viewer gate — acquire/release are no-ops. In HA
            mode the source is viewer-gated (HaCameraStream):
            acquire starts the upstream on the first viewer
            and release stops it on the last. The
            request still waits briefly for the first frame or
            the failure, so a stream that cannot deliver gets
            an honest error answer, not an empty stream, and a
            source that fails mid-stream ends the request so
            the page falls back to its labelled stills instead
            of staring at a dead feed. The request captures the
            source it acquired and releases THAT same object
            in the finally — the panel may swap in a different
            live source mid-request, and the in-flight request
            must keep its old source and never release the new
            one.

            Keepalive (v1.12.5): the reader stalls on every
            RTSP reconnect — backoff up to 60s plus the
            connect wait — and this loop used to write
            nothing at all during the gap, so an idle
            connection was free to be killed by a proxy
            (Ingress) or the phone browser, and the page
            then rebuilt the stream from scratch, over and
            over. Now a gap longer than _LIVE_KEEPALIVE_S
            re-sends the last frame, so bytes keep flowing
            through any gap and the stream stays up; the
            part is the newest real frame, never an invented
            one, and the page's own labels already say the
            feed is stale while it lasts. A send timeout
            (_LIVE_SEND_TIMEOUT_S) bounds a viewer that
            stopped draining, so one wedged phone cannot
            hold its handler thread forever — a timed-out
            write ends the stream. A source that truly
            fails (failed()) still ends the stream at once,
            so the page falls back to stills and says so;
            nothing here fakes a feed.

            Chunked (v1.12.9): the stream used to be
            close-delimited (Connection: close, no
            Content-Length, ends at EOF) — the least
            standard way to stream over HTTP/1.1, and the
            only response-visible change since the video
            streamed steadily in the panel. A close-delimited
            response is what proxies and browsers expect
            least: it is the prime suspect for live.mjpg
            never displaying through Ingress on 1.12.5,
            while the server provably served it. The stream
            is now chunked (Transfer-Encoding: chunked):
            each multipart part goes out as one chunk, and
            a clean end is the terminating 0-chunk — the
            standard HTTP/1.1 streaming format, the one
            proxies and browsers handle best. Keep-alive
            stays on (the default), so after a clean end
            the connection is still usable for the next
            request instead of being thrown away. The
            terminating chunk is written only on a clean
            break (source failed, panel stopping) — never
            when the viewer went away mid-write, where
            there is nobody left to read it.
            """
            source = state.acquire_live_source()
            if source is None:
                if not state.has_live():
                    self._send(404, b"live view not configured",
                               "text/plain")
                else:
                    self._send(503, b"camera stream unavailable",
                               "text/plain")
                return
            try:
                # Wait briefly for the first frame or the
                # failure, so a stream that cannot deliver gets
                # an honest error answer, not an empty stream.
                # The frame this wait finds is KEPT and written
                # first below — a source that hands out a fresh
                # frame per latest() call must not lose it here.
                first_data, first_seq = None, 0
                deadline = time.monotonic() + 5.0
                while time.monotonic() < deadline:
                    data, seq = source.latest()
                    if data is not None:
                        first_data, first_seq = data, seq
                        break
                    if source.failed():
                        self._send(
                            503, b"camera stream unavailable",
                            "text/plain")
                        return
                    time.sleep(0.05)
                else:
                    # No frame in 5s and no failure reported:
                    # still nothing to stream — say so.
                    data, seq = source.latest()
                    if data is None:
                        self._send(
                            503, b"camera stream unavailable",
                            "text/plain")
                        return
                    first_data, first_seq = data, seq
                self.send_response(200)
                self.send_header(
                    "Content-Type",
                    "multipart/x-mixed-replace; boundary=frame")
                self.send_header("Cache-Control", "no-store")
                # Chunked stream (v1.12.9): each part goes out
                # as one chunk, and a clean end is the
                # terminating 0-chunk. This replaces the
                # v1.12.5 close-delimited form (Connection:
                # close, ends at EOF), which was the only
                # response-visible change since the video
                # streamed steadily — and the prime suspect
                # for live.mjpg never displaying through
                # Ingress. Chunked is the standard HTTP/1.1
                # streaming format: proxies and browsers
                # handle it best, and keep-alive stays on, so
                # the connection survives a clean end for the
                # next request instead of being thrown away.
                # The old form's failure mode is gone too: a
                # break out of the loop below used to leave
                # the keep-alive connection open with the
                # picture frozen; now the 0-chunk ends the
                # response, and the page sees the end at once.
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                # A long-lived write: bound how long a stalled
                # viewer can wedge this handler thread. The
                # timeout bites on writes only — this handler
                # reads nothing after the request line.
                try:
                    self.connection.settimeout(_LIVE_SEND_TIMEOUT_S)
                except OSError:
                    pass

                def _part(data: bytes) -> None:
                    part = (
                        b"--frame\r\n"
                        b"Content-Type: image/jpeg\r\n"
                        b"Content-Length: "
                        + str(len(data)).encode("ascii")
                        + b"\r\n\r\n" + data + b"\r\n")
                    self.wfile.write(
                        ("%x\r\n" % len(part)).encode("ascii")
                        + part + b"\r\n")
                    self.wfile.flush()

                try:
                    last_seq = 0
                    last_write_at = None
                    if first_data is not None:
                        last_seq = first_seq
                        _part(first_data)
                        last_write_at = time.monotonic()
                    while not getattr(
                            self.server, "_panel_stopping", False):
                        if source.failed():
                            break  # the page falls back to stills
                        data, seq = source.latest()
                        now = time.monotonic()
                        if data is not None and seq != last_seq:
                            last_seq = seq
                            _part(data)
                            last_write_at = now
                        elif (data is not None
                              and last_write_at is not None
                              and now - last_write_at >= _LIVE_KEEPALIVE_S):
                            # No new frame for a while (reconnect
                            # gap, stall): re-send the last one so
                            # the connection never sits idle.
                            _part(data)
                            last_write_at = now
                        else:
                            time.sleep(0.05)
                except (BrokenPipeError, ConnectionResetError,
                        ConnectionAbortedError, TimeoutError):
                    pass  # the viewer closed the page, or
                    # stopped draining it; nothing to do
                else:
                    # Clean break (source failed, panel
                    # stopping): end the chunked response
                    # with the terminating 0-chunk, so the
                    # page sees the end at once and falls
                    # back to stills — and the connection
                    # stays usable for the next request.
                    # (No terminator on the except path:
                    # the viewer is gone, nobody reads it.)
                    try:
                        self.wfile.write(b"0\r\n\r\n")
                        self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError,
                            ConnectionAbortedError, TimeoutError,
                            OSError):
                        pass
            finally:
                release = getattr(source, "release", None)
                if release is not None:
                    release()

        def _reject(self):
            self._send(405, b"read-only panel", "text/plain")

        def do_POST(self):  # noqa: N802 (handler API name)
            # The writes the panel accepts (owner rule
            # changes, v1.5.2 + v1.5.4 + v1.9.10 + v1.10.0):
            # the settings form, one verdict on one uncertain
            # frame, the pinned model download,
            # v1.10.0 diagnostics run / test connection /
            # feeding log / feeding confirm (all token-guarded,
            # all panel-owned data only).
            # Every other POST — and every other verb below —
            # keeps the blanket rejection.
            path = urlparse(self.path).path
            if path == "/settings":
                self._save_settings()
            elif path == "/answer":
                self._answer()
            elif path == "/model/download":
                self._download_model()
            elif path == "/diagnostics/run":
                # v1.10.0: Run all checks. Token-guarded like
                # /settings; no user input beyond the token.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                result = state.run_diagnostics()
                self._send_json(200, {"ok": True, "diagnostics": result})
            elif path == "/pairing/rotate":
                # Phone pairing (v1.12.59): rotate the pairing
                # token. Token-guarded like every other POST (via
                # _read_form/_token_ok); no user input beyond the
                # token. Phones paired with the old token get a
                # plain error ack on their next lesson and must
                # connect again from the panel's Connect section.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.rotate_pairing()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/live-event":
                # Live-feed event log: one browser transition
                # (hero promote, live error/end, parser start/
                # error). Token-guarded like every other POST;
                # the ring caps at 200 and detail at 300 chars
                # in record_live_event. Never per-frame: the
                # client only posts on transitions.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                state.record_live_event(
                    form.get("kind", ""), form.get("detail", ""))
                self._send_json(200, {"ok": True})
            elif path == "/test-connection":
                # v1.10.0: Test camera connection. Token-guarded;
                # no user input beyond the token — it tests the
                # the configured camera only, adopts nothing.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                result = state.test_connection()
                self._send_json(200, {"ok": bool(result.get("ok")),
                                      "detail": result.get("detail", ""),
                                      "cameras": result.get("cameras", [])})
            elif path == "/feeding/confirm":
                # v1.10.0: confirm/correct a possible-feeding event.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.confirm_feeding(
                    form.get("event_id"), form.get("verdict", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/signin":
                # Kaggle sign-in: token-guarded, saves ONLY this
                # add-on's own learn options via on_save (the
                # Settings writer path, deferred restart).
                # The key value itself is never logged here.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_signin(
                    form.get("learn_kaggle_username", ""),
                    form.get("learn_kaggle_api_key", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/test":
                # Test login: token-guarded, tests exactly what
                # was typed, saves nothing, trains nothing.
                # The key value itself is never logged here.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_test(
                    form.get("learn_kaggle_username", ""),
                    form.get("learn_kaggle_api_key", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/logout":
                # Log out: token-guarded, wipes the stored key
                # via on_save (logout_options), like a Settings
                # save with deferred restart.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_logout()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/prepare":
                # Learn cycle: stage a local package from filed
                # lessons. Token-guarded, no restart, no Kaggle
                # call, no key (the panel never holds one).
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_prepare()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/approve":
                # Learn cycle: install a trained candidate.
                # Refuses cleanly until a candidate exists
                # (training execution is the next piece).
                # Saves model_path/model_sha256 via on_save
                # (deferred restart, like a Settings save).
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_approve()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/reject":
                # Learn cycle: reject a candidate, install nothing.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_reject()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/rollback":
                # Learn cycle: restore the previous model via
                # on_save (deferred restart, like a Settings save).
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_rollback()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/toggle":
                # Learning ON/OFF toggle (v1.12.20): token-guarded,
                # saves ONLY learn_enabled via on_save (deferred
                # restart, like a Settings save). The Kaggle key
                # is never read, logged, or returned here.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                raw = str(form.get("learn_enabled", "")).strip().lower()
                if raw not in ("true", "false", "1", "0", "on", "off", "yes", "no"):
                    self._send_json(400, {"ok": False,
                                          "message": "learn_enabled must be true or false."})
                    return
                ok, message = state.learn_toggle(raw in ("true", "1", "on", "yes"))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/learn/auto-promote":
                # Auto-promote ON/OFF toggle (v1.12.53): the
                # Learn toggle pattern exactly — token-guarded,
                # saves ONLY learn_auto_promote via on_save
                # (deferred restart, like a Settings save).
                # The Kaggle key is never read, logged, or
                # returned here.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                raw = str(form.get("learn_auto_promote", "")).strip().lower()
                if raw not in ("true", "false", "1", "0", "on", "off", "yes", "no"):
                    self._send_json(400, {"ok": False,
                                          "message": "learn_auto_promote must be true or false."})
                    return
                ok, message = state.learn_auto_promote_toggle(
                    raw in ("true", "1", "on", "yes"))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/activity/toggle":
                # Activity tracking ON/OFF toggle (v1.12.22):
                # token-guarded, saves ONLY activity_enabled
                # via on_save (deferred restart, like a
                # Settings save) — the Learn toggle pattern,
                # without the Kaggle sign-in requirement.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                raw = str(form.get("activity_enabled", "")).strip().lower()
                if raw not in ("true", "false", "1", "0", "on", "off", "yes", "no"):
                    self._send_json(400, {"ok": False,
                                          "message": "activity_enabled must be true or false."})
                    return
                ok, message = state.activity_toggle(raw in ("true", "1", "on", "yes"))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/cage-objects/save":
                # Cage objects: save a named object + its box,
                # baselined from the latest frame. Token-guarded
                # like the other panel writes; the box arrives
                # as a JSON [x1, y1, x2, y2] form field.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                try:
                    box = json.loads(form.get("box", ""))
                except (ValueError, TypeError):
                    box = None
                ok, message = state.cage_save(
                    form.get("name", ""), box)
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/cage-objects/rebaseline":
                # Cage objects: "this is where it is now" — take
                # a fresh baseline for one object, learning
                # its new place. Token-guarded.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                try:
                    rbox = json.loads(form.get("box", ""))                         if form.get("box") else None
                except (ValueError, TypeError):
                    rbox = None
                ok, message = state.cage_rebaseline(
                    form.get("id", ""), rbox)
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/cage-objects/rebaseline-all":
                # Cage objects: re-baseline ALL objects from the
                # latest frame, boxes unchanged. Token-guarded,
                # same pattern as the per-object rebaseline.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.cage_rebaseline_all()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            elif path == "/api/object-suggest/check":
                # Object suggester: on-demand only, token-guarded.
                # Never called by the tick, never per frame.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.object_suggest()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "suggestions":
                                     state.object_suggestions_view()})
            elif path == "/api/cage-objects/remove":
                # Cage objects: forget one object. Token-guarded.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.cage_remove(form.get("id", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "cage_objects":
                                     state.cage_objects_view()})
            elif path == "/api/camera-shift/check":
                # Camera-shift auto-move, phase 1: run the
                # shift estimate on the latest frame now.
                # Token-guarded. Proposes, never adopts.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.camera_shift_check()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "camera_shift":
                                     state.camera_shift_view()})
            elif path == "/api/camera-shift/confirm":
                # Camera-shift: owner confirms a proposal.
                # Shifts zones via the zones_json save path,
                # moves + re-baselines cage boxes, replaces
                # the reference, keeps Undo. Token-guarded.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.camera_shift_confirm()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "camera_shift":
                                     state.camera_shift_view()})
            elif path == "/api/camera-shift/dismiss":
                # Camera-shift: owner rejects a proposal.
                # Nothing is saved or moved. Token-guarded.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.camera_shift_dismiss()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "camera_shift":
                                     state.camera_shift_view()})
            elif path == "/api/camera-shift/restore":
                # Camera-shift: restore the pre-Confirm view
                # (zones, boxes, reference). One-tap, single
                # use. Token-guarded.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.camera_shift_undo()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "camera_shift":
                                     state.camera_shift_view()})
            elif path == "/api/object-move/check":
                # Object-move phase 2: search moved objects
                # now. Token-guarded. Proposes, never adopts.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.object_move_check()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "object_move":
                                     state.object_move_view()})
            elif path == "/api/object-move/confirm":
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.object_move_confirm(form.get("id", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "object_move":
                                     state.object_move_view()})
            elif path == "/api/object-move/dismiss":
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.object_move_dismiss(form.get("id", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "object_move":
                                     state.object_move_view()})
            elif path == "/api/object-move/revert-auto":
                # Undo one AI auto-move from a Re-baseline tap.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.object_move_undo_auto(form.get("id", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "object_move":
                                     state.object_move_view()})
            elif path == "/api/camera-shift/new-picture":
                # Camera-shift: Update picture got a NEW picture.
                # Token-guarded. Records the new picture time
                # only — it does NOT overwrite the reference,
                # move zones/boxes, or clear a proposal/Undo.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.camera_shift_new_picture(
                    form.get("picture_at", ""))
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "camera_shift":
                                     state.camera_shift_view()})
            elif path == "/api/camera-shift/pin-picture":
                # Zones Update picture: save the current live
                # frame as the Zones picture. Token-guarded.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, frame_at = state.zones_picture_save_live()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "frame_at": frame_at,
                                 "message": ("Zones picture saved."
                                             if ok else
                                             "No live frame to save.")})
            elif path == "/api/camera-shift/clear-picture":
                # Zones Update picture, snapshot fallback: drop
                # the saved manual picture so the next tick
                # cannot swap the snapshot back to it.
                # Token-guarded.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok = state.zones_picture_clear()
                self._send_json(200 if ok else 400,
                                {"ok": ok,
                                 "message": ("Saved picture cleared."
                                             if ok else
                                             "Could not clear saved picture.")})
            elif path == "/api/camera-shift/anchor-picture":
                # Zones Update picture, live branch, AFTER the
                # shift check: anchor the AI reference to the
                # new picture. Token-guarded. Never moves zones.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.zones_picture_anchor_reference()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message,
                                 "camera_shift":
                                     state.camera_shift_view()})
            elif path == "/api/check-now":
                # Check-now (v1.12.47): one immediate
                # scan on the current live frame, via the
                # worker runner. Token-guarded. Check +
                # report only — no teaching, no Learn.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                result = state.check_now()
                self._send_json(200 if result.get("ok") else 400,
                                result)
            elif path == "/api/standalone-trainer/pair":
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                from standalone_trainer import StandaloneTrainer
                try:
                    current = state.standalone_trainer
                    url = form.get("url", "").strip().rstrip("/")
                    token = form.get("pairing_token", "").strip()
                    keep_pairing = not token and current is not None and current.url == url
                    config = {"url": url, "name": form.get("name", "").strip(),
                              "token": current.token if keep_pairing else token}
                    runner = StandaloneTrainer(config)
                    if not keep_pairing and runner.request("status").get("state") == "unavailable":
                        raise ValueError("Check the trainer address and pairing token.")
                    runner.save(config, state.standalone_trainer_config_path)
                    state.standalone_trainer = runner
                except (OSError, ValueError) as exc:
                    self._send_json(400, {"ok": False, "message": str(exc)})
                    return
                self._send_json(200, {"ok": True, "message": "Windows trainer settings saved."})
            elif path == "/api/standalone-trainer/capture-secondary":
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                capture = getattr(state, "capture_secondary", None)
                try:
                    if capture is None:
                        raise ValueError("Secondary camera is unavailable.")
                    capture()
                    result = {"ok": True, "message": "Secondary snapshot added to Teach."}
                except (OSError, ValueError) as exc:
                    result = {"ok": False, "message": str(exc)}
                self._send_json(200 if result["ok"] else 400, result)
            elif path == "/api/standalone-trainer/install":
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.install_windows_model(form.get("job", ""), form.get("camera", "primary"))
                self._send_json(200 if ok else 400, {"ok": ok, "message": message})
            elif path == "/api/standalone-trainer/cancel":
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                runner = state.standalone_trainer
                result = runner.request("cancel") if runner else {"ok": False, "message": "Trainer not paired."}
                self._send_json(200 if result.get("ok") else 400, result)
            elif path == "/api/learn/start":
                # Learn cycle: trigger the worker's background
                # cycle. Token-guarded; returns at once, the
                # cycle itself runs in the worker thread.
                form = self._read_form()
                if form is None or not self._token_ok(form):
                    return
                ok, message = state.learn_start_cycle()
                self._send_json(200 if ok else 400,
                                {"ok": ok, "message": message})
            else:
                self._reject()

        do_PUT = _reject
        do_PATCH = _reject
        do_DELETE = _reject
        do_HEAD = _reject

        def _read_form(self) -> dict | None:
            """The POSTed form as {key: first value}, or None after
            sending a 400 for an empty/oversized body. Blank values
            are kept: a field submitted empty is a real answer
            ("" clears a text field; the chooser's "None" option is
            value ""), and it must not look like an absent field —
            absence is what the two-form scoping keys off."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                length = 0
            if length <= 0 or length > 65536:
                self._send_json(
                    400, {"ok": False, "message": "empty or oversized form"})
                return None
            return {
                key: values[0]
                for key, values in parse_qs(
                    self.rfile.read(length).decode(
                        "utf-8", errors="replace"),
                    keep_blank_values=True).items()
                if values
            }

        def _token_ok(self, form: dict) -> bool:
            token = form.pop("token", "")
            if not hmac.compare_digest(token, state.form_token):
                self._send_json(
                    403, {"ok": False, "message": "invalid form token"})
                return False
            return True

        def _save_settings(self):
            form = self._read_form()
            if form is None or not self._token_ok(form):
                return
            # Three forms post here (v1.5.4, +zones v1.6.0): the
            # settings form, the Teach-the-AI chooser's mini-form,
            # and the Zones drawer's form. Each is parsed scoped
            # to its own fields, so none can wipe the others'
            # values — see PanelState.parse_settings_form.
            marker = form.pop("_form", "")
            if marker == "teach":
                submitted, error = state.parse_settings_form(
                    form, only={"model_path"})
            elif marker == "zones":
                # Zones v2 (v1.7.0): the drawer submits ONLY
                # zones_json; the writer's validate_config
                # derives the three classic options from it
                # (bounding rect, [] when removed), so the
                # tracker-facing values stay in sync and
                # everything else in the merged options —
                # model_path included — survives untouched.
                # A post carrying the classic keys but no
                # zones_json (the v1.6.0 form's shape) still
                # parses as the classic keys only, and never
                # fabricates a zones_json that would wipe the
                # drawer's list.
                if "zones_json" in form:
                    submitted, error = state.parse_settings_form(
                        form, only={"zones_json"})
                else:
                    submitted, error = state.parse_settings_form(
                        form, only={"basking_zone", "hide_zone",
                                    "feed_zone"})
            else:
                # The settings form renders neither model_path
                # (the Teach chooser's field) nor the zone keys
                # or zones_json (the Zones drawer's — no zone
                # numbers appear in the settings menus at all),
                # nor panel_enabled (v1.9.4: no "Live view &
                # panel" menu — the panel is the app itself),
                # nor the 12 fenced Detection / Zones &
                # behaviour / AI model options (v1.10.4: their
                # menus are gone but the detector keeps using
                # them), so all are skipped when absent rather
                # than fabricated. live_stream_url IS in the
                # form now (v1.11.0 — Camera & scanning;
                # RTSP mode in v1.12.0), so it is parsed, never skipped:
                # blank means "keep current" (password field).
                # The bool matters most: an absent
                # panel_enabled would parse as False and a
                # plain save would switch the panel off; an
                # absent activity_enabled would do the same to
                # activity tracking, and an absent number would
                # fail the save.
                submitted, error = state.parse_settings_form(
                    form, skip_absent={
                        "secondary_camera_entity", "secondary_model_path", "secondary_model_sha256",
                        "model_path", "basking_zone", "hide_zone",
                        "feed_zone", "zones_json", "panel_enabled",
                        "motion_threshold", "min_blob_area",
                        "confidence_threshold",
                        "moving_motion_threshold",
                        "basking_settle_seconds",
                        "hide_timeout_minutes", "activity_enabled",
                        "activity_gap_seconds", "track_grace_seconds",
                        "feeding_settle_seconds", "model_sha256",
                        "labelmap_path",
                        "model_version", "use_home_model",
                        "use_internet_model", "internet_model_path",
                        "internet_labelmap_path", "internet_model_sha256",
                        "learn_backend",
                        # Learn on its own keys: saved only via
                        # the Learn section's own form, never
                        # via a Settings save that does not
                        # carry them (see renderSettings fence).
                        "learn_enabled", "learn_kaggle_username",
                        "learn_kaggle_api_key",
                        "learn_trigger_min_new",
                        "learn_trigger_min_boxed",
                        "learn_trigger_min_days",
                        "learn_time_cap_days",
                        "learn_auto_promote"})
            if error is not None:
                self._send_json(400, {"ok": False, "message": error})
                return
            ok, message = state.save_settings(submitted)
            self._send_json(
                200 if ok else 400, {"ok": ok, "message": message})

        def _download_model(self):
            """POST /model/download (v1.5.4): the third write.

            Token-guarded exactly like /settings. There is NO
            user input to validate beyond the token — the
            downloader's URL, filename, and fingerprint are
            pinned constants (app/model_download.py). Success
            returns the refreshed model-file list so the page
            can show the chooser with the model in it; failure
            is a 502 carrying the downloader's one honest
            message (the specific reason stays in the log).
            """
            form = self._read_form()
            if form is None or not self._token_ok(form):
                return
            # v1.12.3: which pinned file to fetch — the version
            # picked in Settings (AI model). Anything else
            # falls back to v1; the downloader itself rejects
            # an unknown version honestly (its own message).
            ok, message = state.download_model(
                form.get("version", "v1"))
            if not ok:
                self._send_json(502, {"ok": False, "message": message})
                return
            self._send_json(200, {
                "ok": True,
                "message": message,
                "model_files": _scan_model_files(state._model_dir),
            })

        def _answer(self):
            """POST /answer (v1.5.4; three answers + three picture
            sources since v1.6.0): one verdict on one picture.

            Token-guarded exactly like /settings. The body names
            the picture — source "uncertain" (the default) with
            frame = a basename resolving inside the uncertain
            dir; source "snapshot" with frame = a snapshot
            basename the gallery lists; source "live" for the
            live moment (the newest live frame, or the frozen
            frame when a freeze_id is presented) — plus verdict
            yes|no|boxed, and for boxed the drawn rectangle as
            box=x1,y1,x2,y2 frame fractions. app/feedback.py
            does the filing: uncertain frames are removed once
            answered (never asked twice), snapshot lessons are
            copies (the gallery keeps its picture), a "no"
            gains an empty label file, a boxed lesson lands in
            boxed/ with its YOLO label. 200 returns the updated
            lesson counts; a malformed name, verdict or box is
            a 400; a well-formed name for a picture that is not
            there is a 404. Nothing here touches detection,
            presence, or the model — a verdict is a training
            lesson, full stop.
            """
            form = self._read_form()
            if form is None or not self._token_ok(form):
                return
            verdict = str(form.get("verdict", "")).strip().lower()
            if verdict not in feedback.VERDICTS \
                    and verdict != feedback.BOXED_VERDICT:
                self._send_json(
                    400, {"ok": False,
                          "message": "verdict must be yes, no or boxed"})
                return
            box = None
            boxes = None
            if verdict == feedback.BOXED_VERDICT:
                try:
                    box = [float(p) for p in
                           str(form.get("box", "")).split(",")
                           if p.strip() != ""]
                    if len(box) != 4:
                        raise ValueError("box needs 4 numbers")
                except ValueError:
                    # A multi-box save carries its boxes in
                    # "boxes"; the single "box" field is then
                    # optional and a missing one is not a fault.
                    if not str(form.get("boxes", "") or "").strip():
                        self._send_json(
                            400, {"ok": False, "message": "bad box"})
                        return
                    box = None
                # Multi-box object lesson (v1.12.34): boxes is a
                # JSON list of {"class": name-or-id, "box":
                # [x1,y1,x2,y2]}. A single-box dragon answer
                # sends no boxes and keeps the old path.
                raw_boxes = str(form.get("boxes", "") or "").strip()
                if raw_boxes:
                    try:
                        parsed_boxes = json.loads(raw_boxes)
                    except (ValueError, TypeError):
                        self._send_json(
                            400, {"ok": False,
                                  "message": "bad boxes"})
                        return
                    if not isinstance(parsed_boxes, list) \
                            or not parsed_boxes:
                        self._send_json(
                            400, {"ok": False,
                                  "message": "bad boxes"})
                        return
                    boxes = parsed_boxes
                    # Incomplete-label guard (mandatory, not a
                    # hint): an object lesson must either draw
                    # every taught object the owner can see or
                    # carry the owner's confirmation that none
                    # of the others are visible. An unlabelled
                    # visible object would be trained as
                    # background, so the save is refused until
                    # the owner confirms.
                    _has_object = False
                    for _b in boxes:
                        if not isinstance(_b, dict):
                            continue
                        _c = _b.get("class")
                        if isinstance(_c, str) and _c != "bearded_dragon":
                            _has_object = True
                        elif isinstance(_c, int) and _c > 0:
                            _has_object = True
                    if _has_object and str(
                            form.get("confirm_all_visible", "")).strip().lower() \
                            not in ("1", "true", "yes"):
                        self._send_json(
                            400, {"ok": False,
                                  "message": "Draw every taught object you "
                                  "can see in this picture, or confirm "
                                  "none of the others are visible, before "
                                  "saving — an unlabelled visible object "
                                  "would be taught as background."})
                        return
            source_kind = str(form.get("source", "uncertain")) \
                .strip().lower()
            if source_kind not in ("uncertain", "snapshot", "live"):
                self._send_json(
                    400, {"ok": False, "message": "bad picture source"})
                return
            try:
                if source_kind == "live":
                    self._answer_live(form, verdict, box)
                    return
                filename = str(form.get("frame", ""))
                if not filename or filename in (".", "..") \
                        or filename != os.path.basename(filename):
                    self._send_json(
                        400, {"ok": False, "message": "bad frame name"})
                    return
                if source_kind == "snapshot":
                    if filename not in state._all_snapshots():
                        self._send_json(
                            404, {"ok": False,
                                  "message": "frame not found"})
                        return
                    root = os.path.abspath(state.snapshot_dir)
                    frame_path = os.path.join(root, filename)
                    keep_source = True
                else:
                    if not state.uncertain_dir:
                        self._send_json(
                            404, {"ok": False,
                                  "message": "frame not found"})
                        return
                    root = os.path.abspath(state.uncertain_dir)
                    frame_path = os.path.join(root, filename)
                    keep_source = False
                if os.path.dirname(os.path.abspath(frame_path)) != root \
                        or not os.path.isfile(frame_path):
                    self._send_json(
                        404, {"ok": False, "message": "frame not found"})
                    return
                if verdict == feedback.BOXED_VERDICT:
                    if boxes is not None:
                        feedback.record_multi_boxed(
                            frame_path, boxes, state.feedback_root,
                            remove_source=not keep_source)
                    else:
                        feedback.record_boxed(
                            frame_path, box, state.feedback_root,
                            remove_source=not keep_source)
                else:
                    feedback.record_verdict(
                        frame_path, verdict, state.feedback_root,
                        remove_source=not keep_source)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "message": str(exc)})
                return
            except FileNotFoundError:
                self._send_json(
                    404, {"ok": False, "message": "frame not found"})
                return
            except OSError:
                # feedback.py has already kept the original safe;
                # the failure is reported, never hidden.
                self._send_json(
                    500, {"ok": False,
                          "message": "could not save that answer"})
                return
            self._answer_done()

        def _answer_live(self, form, verdict, box):
            """The live-moment branch of _answer: the picture is
            a live frame. A boxed answer carrying a freeze_id
            files THE frozen frame the owner drew on — a stale
            freeze id is a 400, never a silent swap for a newer
            frame; any other live answer files the live view's
            newest frame. No live frame at all is a 404."""
            data = None
            freeze_id = form.get("freeze_id")
            # Object lessons must file the frozen frame the
            # owner drew on, never the frame at tap time: a
            # cage object may have moved since the ask frame.
            # (Dragon live answers keep the old tap-time
            # behaviour for backward compatibility.)
            _live_boxes = None
            if verdict == feedback.BOXED_VERDICT:
                _raw = str(form.get("boxes", "") or "").strip()
                if _raw:
                    try:
                        _live_boxes = json.loads(_raw)
                    except (ValueError, TypeError):
                        _live_boxes = None
                    _live_has_object = False
                    if isinstance(_live_boxes, list):
                        for _b in _live_boxes:
                            if not isinstance(_b, dict):
                                continue
                            _c = _b.get("class")
                            if (isinstance(_c, str)
                                    and _c != "bearded_dragon") or \
                                    (isinstance(_c, int) and _c > 0):
                                _live_has_object = True
                    if _live_has_object and not freeze_id:
                        self._send_json(
                            400, {"ok": False,
                                  "message": "Object lessons need the "
                                  "frozen frame you drew on — draw the "
                                  "boxes again on the live picture."})
                        return
                    if _live_has_object and str(
                            form.get("confirm_all_visible", "")).strip().lower() \
                            not in ("1", "true", "yes"):
                        self._send_json(
                            400, {"ok": False,
                                  "message": "Draw every taught object you "
                                  "can see in this picture, or confirm "
                                  "none of the others are visible, before "
                                  "saving."})
                        return
            if verdict == feedback.BOXED_VERDICT and freeze_id:
                data = state.frozen_live_frame(freeze_id)
                if data is None:
                    self._send_json(
                        400, {"ok": False,
                              "message": "that frozen frame is gone "
                                         "— draw the box again"})
                    return
            if data is None:
                data = state.live_frame_bytes()
            if data is None:
                self._send_json(
                    404, {"ok": False, "message": "no live frame yet"})
                return
            filename = "live_" + time.strftime(
                "%Y%m%d-%H%M%S", time.localtime()) + ".jpg"
            try:
                if verdict == feedback.BOXED_VERDICT:
                    if _live_boxes is not None:
                        feedback.record_multi_boxed_bytes(
                            data, filename, _live_boxes,
                            state.feedback_root)
                    else:
                        feedback.record_boxed_bytes(
                            data, filename, box, state.feedback_root)
                else:
                    feedback.record_verdict_bytes(
                        data, filename, verdict, state.feedback_root)
            except ValueError as exc:
                self._send_json(400, {"ok": False, "message": str(exc)})
                return
            except OSError:
                self._send_json(
                    500, {"ok": False,
                          "message": "could not save that answer"})
                return
            self._answer_done()

        def _answer_done(self):
            ask = state.ask_status()
            self._send_json(200, {
                "ok": True,
                "message": "Saved.",
                "awaiting": ask["awaiting"],
                "yes": ask["yes"],
                "no": ask["no"],
                "boxed": ask["boxed"],
                "boxed_per_class": ask.get("boxed_per_class", {}),
                "object_lessons": ask.get("object_lessons", 0),
                "ask": ask,
            })

        def _send_json(self, code, payload: dict):
            self._send(code, json.dumps(payload).encode("utf-8"),
                       "application/json")

        def _send(self, code, body: bytes, content_type: str,
                  extra_headers: dict | None = None):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in (extra_headers or {}).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def log_message(self, fmt, *args):  # keep panel hits at debug
            log.debug("panel: %s", fmt % args)

    return PanelHandler


class PanelServer:
    """The panel HTTP server on a background thread."""

    def __init__(self, state: PanelState, port: int):
        self._state = state
        self._port = int(port)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def port(self) -> int:
        """The bound port (differs from the request when port=0)."""
        if self._server is not None:
            return int(self._server.server_address[1])
        return self._port

    def start(self) -> None:
        self._server = ThreadingHTTPServer(
            ("0.0.0.0", self._port), _make_handler(self._state))
        # Streaming handlers watch this flag and wind down on stop().
        self._server._panel_stopping = False
        self._thread = threading.Thread(
            target=self._server.serve_forever,
            name="panel-http", daemon=True)
        self._thread.start()
        log.info(
            "sidebar panel serving on container port %d "
            "(Ingress only — no host port is published)", self.port)

    def stop(self) -> None:
        if self._server is not None:
            self._server._panel_stopping = True
            try:
                self._server.shutdown()
                self._server.server_close()
            except Exception:  # shutdown is best-effort
                pass
            self._server = None
