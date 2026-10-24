"""Read-only sidebar panel, served through Home Assistant Ingress.

Owner decision (2026-10-24): this add-on originally shipped with no
web surface at all. The owner explicitly chose a Frigate-style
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
  exactly THREE, all fenced by the per-boot form token the page
  itself was served with (anything else, any verb, gets 403/405):
  POST /settings — the settings form, whose parsed values go to
  ONE callback the caller supplies, which saves this add-on's
  OWN options through the Supervisor (app/selfconfig.py);
  POST /answer — one Yes/No verdict on one uncertain frame,
  filed with its picture as a training lesson by
  app/feedback.py, which also removes the answered frame from
  the uncertain dir so it is never asked twice; and
  POST /model/download — fetch the pinned profile-#1 model
  (app/model_download.py: one fixed GitHub-release URL,
  SHA-256-verified before it lands, into the app's own share
  folder — no user-supplied URL or filename, ever). Verdicts
  are TRAINING DATA ONLY: they never reach detection, presence,
  or the running model. Nothing else can be written, and
  detection-only toward the home is unchanged.
- No other path to action. Beyond that callback the handler is
  handed a PanelState (plain data the worker updates each cycle)
  and nothing else: no API client, no publisher, no config object.
  An HTTP request cannot reach any other behaviour in the add-on.
- Optional live view. When the owner configures an RTSP stream URL,
  a frame grabber (app/liveview.py) attaches to the state and
  /live.mjpg serves its newest frames as an MJPEG stream. Still
  view-only: detection never uses that stream.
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
- Grouped settings menus (v1.5.3; nine menus since v1.5.4).
  The settings form's fields are grouped into collapsible
  menus purely for presentation: one form, one Save button,
  pure client-side show/hide, and the save flow, token,
  validation and Supervisor write are exactly as in v1.5.2.
- "Teach the AI" spot (v1.5.3 as a settings menu; since
  v1.5.4 its OWN section at the bottom of the page, on the
  owner's placement ruling — not inside the settings menus
  and not inside the settings form). It holds two things:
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
- Ask spot (v1.5.4). In the same bottom "Teach the AI"
  section, a card titled "Is this Spike?" shows the newest
  unanswered uncertain frame (app/feedback.py over the
  collector's dir): its picture, its time, the confidence the
  AI had, and Yes/No buttons, with the lesson counts beneath.
  The picture is served at /uncertain/<name> under the same
  traversal discipline as snapshots (basename only, resolved
  inside the uncertain dir, 404 otherwise). Answers post to
  POST /answer under the same per-boot form token as
  /settings; app/feedback.py files them as training lessons.
  Honest empty states: no unanswered frames says so, and with
  AI detection off the card says the ask spot needs it on —
  the page never fakes a question. The card is rebuilt only
  when the frame it shows changes, so the 3-second refresh
  cannot yank a picture mid-answer.
- Model download (v1.5.4). When the model folder holds no
  model files, the Teach the AI spot offers one button —
  "Download Spike's model" — instead of asking the owner to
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
import hmac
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

import feedback
from sysstats import SysStats

log = logging.getLogger("animal_detector.panel")

_SNAP_NAME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpg|jpeg|png)$", re.IGNORECASE)

#: Model files the "What to look for" chooser offers (v1.5.3):
#: ONNX models and NCNN param files. The .ncnn.bin half is never
#: offered on its own — it is not a selectable model by itself.
_MODEL_SUFFIXES = (".onnx", ".ncnn.param")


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
    labelmap_path = (labelmap_path or "").strip()
    if labelmap_path:
        return _read_labelmap_names(labelmap_path)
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
    ]
    for candidate in dict.fromkeys(candidates):
        names = _read_labelmap_names(candidate)
        if names is not None:
            return names
    return None

_PAGE_HTML = r"""
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Animal Detector</title>
<style>
  :root { color-scheme: dark; --mint: #63e6a4; --amber: #f0b95c;
          --ink: #e9f0ec; --dim: #9db4a7; --card: #16211b; --line: #24352b; }
  * { box-sizing: border-box; }
  body { margin: 0; padding: 20px 18px 28px; color: var(--ink);
         background: radial-gradient(1200px 600px at 85% -10%, #1d3a29 0%, transparent 60%),
                     linear-gradient(160deg, #0a100d 0%, #0e1712 55%, #0a120d 100%);
         min-height: 100vh;
         font-family: system-ui, -apple-system, "Segoe UI", Roboto, sans-serif; }
  .wrap { max-width: 980px; margin: 0 auto; }
  .updatebanner { display: none; align-items: center; justify-content: space-between;
        gap: 10px; background: #3a3018; border: 1px solid #57471f; color: var(--amber);
        border-radius: 16px; padding: 12px 16px; margin-bottom: 14px; font-weight: 600; }
  .updatebanner a { padding: 8px 14px; border-radius: 999px; background: #1d2f24;
        color: var(--mint); border: 1px solid #2b4636; text-decoration: none;
        font-weight: 700; white-space: nowrap; }
  header { display: flex; align-items: center; justify-content: space-between;
           gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
  h1 { font-size: 24px; margin: 0; letter-spacing: .2px; }
  h1 .accent { color: var(--mint); }
  h2 { font-size: 13px; text-transform: uppercase; letter-spacing: 1.6px;
       color: var(--dim); margin: 24px 0 10px; }
  .badge { display: inline-flex; align-items: center; gap: 6px; padding: 5px 12px;
           border-radius: 999px; font-size: 12.5px; font-weight: 600;
           background: #1d2f24; color: var(--mint); border: 1px solid #2b4636; }
  .badge.bad { background: #3d1f1f; color: #f0a3a3; border-color: #5a2b2b; }
  .badge.warn { background: #3a3018; color: var(--amber); border-color: #57471f; }
  .badge .dot { width: 8px; height: 8px; border-radius: 50%; background: currentColor; }
  .sub { color: var(--dim); font-size: 13px; }
  .hero { position: relative; border-radius: 20px; overflow: hidden;
          background: #000; box-shadow: 0 18px 40px rgba(0,0,0,.45);
          border: 1px solid var(--line); }
  .hero img { width: 100%; display: block; }
  .hero .noframe { padding: 64px 16px; text-align: center; color: var(--dim);
                   background: #131a16; }
  .chip { position: absolute; top: 12px; display: inline-flex; align-items: center;
          gap: 7px; padding: 6px 12px; border-radius: 999px; font-size: 12.5px;
          font-weight: 600; background: rgba(10,16,12,.72); color: var(--ink);
          backdrop-filter: blur(6px); }
  .chip.left { left: 12px; } .chip.right { right: 12px; }
  .chip .dot { width: 8px; height: 8px; border-radius: 50%; background: var(--mint);
               animation: pulse 1.6s infinite; }
  @keyframes pulse { 0% { opacity: 1; } 50% { opacity: .35; } 100% { opacity: 1; } }
  .hero-meta { display: flex; justify-content: space-between; gap: 8px;
               margin-top: 8px; color: var(--dim); font-size: 12.5px; }
  .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(230px, 1fr));
           gap: 12px; }
  .card { background: linear-gradient(165deg, #182720, var(--card));
          border: 1px solid var(--line); border-radius: 18px; padding: 16px;
          box-shadow: 0 10px 24px rgba(0,0,0,.35); }
  .card .name { font-size: 13px; color: var(--dim); text-transform: capitalize; }
  .card .verdict { font-size: 21px; font-weight: 700; margin: 3px 0 8px; }
  .present { color: var(--mint); } .absent { color: var(--amber); }
  .bar { height: 7px; border-radius: 99px; background: #0d130f; overflow: hidden; }
  .bar i { display: block; height: 100%; border-radius: 99px;
           background: linear-gradient(90deg, #2f9e68, var(--mint)); }
  .card .meta { font-size: 12.5px; color: var(--dim); margin-top: 8px; }
  .panelbox { background: var(--card); border: 1px solid var(--line);
              border-radius: 18px; padding: 8px 16px;
              box-shadow: 0 10px 24px rgba(0,0,0,.3); }
  .event { display: flex; align-items: center; gap: 12px; padding: 10px 0;
           border-bottom: 1px solid #1d2a21; }
  .event:last-child { border-bottom: none; }
  .event img { width: 92px; height: 58px; object-fit: cover; border-radius: 10px; }
  .event .what { font-size: 14.5px; text-transform: capitalize; }
  .event .when { color: var(--dim); font-size: 12.5px; margin-top: 2px; }
  .pill { margin-left: auto; padding: 4px 12px; border-radius: 999px;
          font-size: 12px; font-weight: 700; }
  .pill.on { background: #1d2f24; color: var(--mint); }
  .pill.off { background: #3a3018; color: var(--amber); }
  .snaps { display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr));
           gap: 12px; }
  .snap img { width: 100%; height: 96px; object-fit: cover; border-radius: 12px;
              display: block; border: 1px solid var(--line); }
  .snap .cap { font-size: 11.5px; color: var(--dim); margin-top: 5px; }
  .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
           gap: 12px; }
  .tile { background: var(--card); border: 1px solid var(--line); border-radius: 16px;
          padding: 13px 15px; }
  .tile .k { font-size: 12px; color: var(--dim); }
  .tile .v { font-size: 24px; font-weight: 700; margin-top: 3px; color: var(--mint); }
  .tile .v.amber { color: var(--amber); } .tile .v.plain { color: var(--ink);
          font-size: 17px; padding-top: 4px; }
  .tile .v.bad { color: #f0a3a3; }
  .kv { display: flex; justify-content: space-between; gap: 14px;
        padding: 7px 0; border-bottom: 1px solid #1d2a21; font-size: 13.5px; }
  .kv:last-child { border-bottom: none; }
  .kv .kk { color: var(--dim); }
  .kv .vv { text-align: right; word-break: break-word; }
  .field { margin: 10px 0; }
  .field label { display: block; font-size: 12.5px; color: var(--dim);
        margin-bottom: 4px; text-transform: capitalize; }
  .field input[type="text"], .field input[type="number"],
  .field input[type="password"], .field select { width: 100%;
        padding: 8px 10px; border-radius: 10px; border: 1px solid var(--line);
        background: #0d130f; color: var(--ink); font-size: 14px; }
  .field .hint { font-size: 11.5px; color: var(--dim); margin-top: 3px; }
  .field.check { display: flex; gap: 9px; align-items: center; }
  .field.check label { margin: 0; }
  .menu { border: 1px solid var(--line); border-radius: 14px;
        margin: 10px 0; overflow: hidden; background: rgba(0,0,0,.12); }
  .menu-head { width: 100%; display: flex; align-items: center;
        justify-content: space-between; gap: 10px; padding: 12px 14px;
        background: #1a2820; color: var(--ink); border: none; cursor: pointer;
        font-size: 14px; font-weight: 700; text-align: left;
        font-family: inherit; }
  .menu-head:hover { background: #1f3126; }
  .menu-head .chev { color: var(--dim); font-size: 13px; flex: none; }
  .menu-body { padding: 4px 14px 12px; }
  .menu-body[hidden] { display: none; }
  .savebtn { margin-top: 12px; padding: 10px 18px; border-radius: 999px;
        border: 1px solid #2b4636; background: #1d2f24; color: var(--mint);
        font-weight: 700; font-size: 14px; cursor: pointer; }
  #savemsg { margin-top: 10px; font-size: 13.5px; }
  #savemsg.ok { color: var(--mint); } #savemsg.err { color: #f0a3a3; }
  #teachmsg, #askmsg, #dlmsg { margin-top: 10px; font-size: 13.5px; }
  #teachmsg.ok, #askmsg.ok, #dlmsg.ok { color: var(--mint); }
  #teachmsg.err, #askmsg.err, #dlmsg.err { color: #f0a3a3; }
  .askspot { border-top: 1px solid #1d2a21; margin-top: 14px;
        padding-top: 12px; }
  .asktitle { font-size: 17px; font-weight: 700; margin: 2px 0 8px; }
  .askimg { width: 100%; display: block; border-radius: 12px;
        border: 1px solid var(--line); }
  .askmeta { color: var(--dim); font-size: 12.5px; margin-top: 7px; }
  .askbtns { display: flex; gap: 10px; margin-top: 12px; flex-wrap: wrap; }
  .askbtn { padding: 10px 18px; border-radius: 999px; cursor: pointer;
        border: 1px solid #2b4636; background: #1d2f24;
        color: var(--mint); font-weight: 700; font-size: 14px;
        font-family: inherit; }
  .askbtn.no { background: #2a2118; color: var(--amber);
        border-color: #57471f; }
  .askcounts { color: var(--dim); font-size: 13px; margin-top: 12px; }
  .foot { color: #6f8577; font-size: 12.5px; margin-top: 22px; line-height: 1.5; }
</style>
</head>
<body>
<div class="wrap">
  <div class="updatebanner" id="updatebanner"></div>
  <header>
    <h1>Animal <span class="accent">Detector</span></h1>
    <span id="camstate" class="badge"><span class="dot"></span>…</span>
  </header>
  <div class="hero" id="hero">
    <div class="noframe" id="noframe">Waiting for the first frame…</div>
    <span class="chip left"><span class="dot"></span><span id="chipcam">camera</span></span>
    <span class="chip right" id="chipmode">Latest frame</span>
  </div>
  <div class="hero-meta"><span id="modetext"></span><span id="frameat"></span></div>

  <h2>Presence</h2>
  <div class="cards" id="cards"></div>

  <h2>Events</h2>
  <div class="panelbox" id="events"><span class="sub">No presence changes yet.</span></div>

  <h2>Snapshots</h2>
  <div class="snaps" id="snaps"><span class="sub">None yet.</span></div>

  <h2>System</h2>
  <div class="tiles" id="system"></div>

  <h2>Settings</h2>
  <div class="panelbox">
    <div id="settings"><span class="sub">…</span></div>
    <div id="savemsg"></div>
  </div>

  <h2>Teach the AI</h2>
  <div class="panelbox">
    <div id="teach"><span class="sub">…</span></div>
    <div class="askspot" id="askspot"></div>
  </div>

  <p class="foot">This page shows what the detector sees. Its controls
    do two things only: edit this app's own settings (saved through
    Home Assistant and applied when the app restarts), and save your
    Yes/No answers in the Teach the AI spot — with the picture, as
    lessons for the next training. Answers never change the running
    detector. Detection only toward your home — it never controls
    lights, heating, or anything else. Password-type settings are
    never displayed, only whether they are set; leave one blank to
    keep it.</p>
</div>
<script>
const $ = id => document.getElementById(id);
const FORM_TOKEN = "__PANEL_TOKEN__";
let lastSnaps = "", lastFrameAt = "", formBuilt = false;
let teachBuilt = false, askKey = "";
function esc(s){ const d = document.createElement("div");
  d.textContent = String(s); return d.innerHTML; }
function fmtTime(iso){ return iso ? new Date(iso).toLocaleString() : "—"; }
function ageText(iso){
  if (!iso) return "";
  const sec = Math.max(0, Math.round((Date.now() - new Date(iso).getTime()) / 1000));
  return sec < 5 ? "just now" : sec < 60 ? sec + "s ago" : Math.round(sec / 60) + "m ago";
}
function snapCaption(name){
  const m = name.match(/^(\d{4})(\d{2})(\d{2})_(\d{2})(\d{2})(\d{2})_(.+)\.jpg$/i);
  if (!m) return name;
  const when = new Date(+m[1], +m[2]-1, +m[3], +m[4], +m[5], +m[6]);
  return when.toLocaleString() + " — " + m[7].replace(/_/g, " ");
}
function setHero(s){
  const hero = $("hero");
  $("chipcam").textContent = s.camera_entity;
  let img = hero.querySelector("img");
  if (s.live){
    $("chipmode").textContent = "● LIVE";
    if (!img || img.dataset.kind !== "live"){
      hero.querySelectorAll("img").forEach(i => i.remove());
      img = document.createElement("img");
      img.dataset.kind = "live"; img.alt = "Live camera view";
      img.src = "live.mjpg"; hero.prepend(img);
      const nf = $("noframe"); if (nf) nf.style.display = "none";
    }
    return;
  }
  $("chipmode").textContent = "Latest frame";
  if (img && img.dataset.kind === "live"){ img.remove(); img = null; }
  if (!s.has_frame) return;
  const nf = $("noframe"); if (nf) nf.style.display = "none";
  if (!img){
    img = document.createElement("img");
    img.dataset.kind = "frame"; img.alt = "Latest frame the detector saw";
    hero.prepend(img);
  }
  if (s.frame_at !== lastFrameAt){ lastFrameAt = s.frame_at; img.src = "frame.jpg?t=" + Date.now(); }
}
function render(s){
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
  const cam = $("camstate");
  if (s.camera_ok === null){ cam.innerHTML = '<span class="dot"></span>Waiting'; cam.className = "badge"; }
  else if (!s.camera_ok){ cam.innerHTML = '<span class="dot"></span>Camera unreachable'; cam.className = "badge bad"; }
  else if (s.stale){ cam.innerHTML = '<span class="dot"></span>Frozen frame'; cam.className = "badge warn"; }
  else { cam.innerHTML = '<span class="dot"></span>Camera OK'; cam.className = "badge"; }
  $("modetext").textContent = (s.mode === "model" ? "AI model" : "Motion only") +
    " · " + s.camera_entity;
  $("frameat").textContent = s.live ? "" :
    (s.frame_at ? "Frame " + ageText(s.frame_at) + " · " + new Date(s.frame_at).toLocaleTimeString() : "");
  setHero(s);
  $("cards").innerHTML = s.classes.map(c =>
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
    $("snaps").innerHTML = s.snapshots.length ? s.snapshots.map(n =>
      '<div class="snap"><img src="snapshots/' + encodeURIComponent(n) + '" alt="">' +
      '<div class="cap">' + esc(snapCaption(n)) + '</div></div>').join("")
      : '<span class="sub">None yet.</span>';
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
    pcTile("PC CPU temp", sys.cpu_temp_c == null ? null : Math.round(sys.cpu_temp_c) + "°C",
           sys.cpu_temp_c != null && sys.cpu_temp_c >= 80),
    pcTile("PC memory", sys.mem_percent == null ? null : Math.round(sys.mem_percent) + "%", false),
    pcTile("PC load (1 min)", sys.load1 == null ? null : sys.load1, false),
    ["PC GPU", sys.gpu_percent == null ? "not used" : Math.round(sys.gpu_percent) + "%", "plain"],
  );
  $("system").innerHTML = tiles.map(t =>
    '<div class="tile"><div class="k">' + esc(t[0]) + '</div>' +
    '<div class="v ' + t[2] + '">' + esc(t[1]) + '</div></div>').join("");
  renderSettings(s);
  renderTeach(s);
  renderAsk(s);
}
const SETTINGS_GROUPS = [
  {title: "Camera & scanning", keys: ["camera_entity", "scan_interval", "analysis_width"]},
  {title: "Detection", keys: ["motion_threshold", "min_blob_area", "confidence_threshold", "moving_motion_threshold"]},
  {title: "Zones & behaviour", keys: ["basking_zone", "hide_zone", "feed_zone", "basking_settle_seconds", "hide_timeout_minutes", "activity_enabled", "activity_gap_seconds"]},
  {title: "AI model", keys: ["model_sha256", "labelmap_path"]},
  {title: "Snapshots & storage", keys: ["snapshot_on_event", "max_snapshots", "retention_days_observations", "retention_days_summaries", "retention_days_snapshots"]},
  {title: "Live view & panel", keys: ["panel_enabled", "live_stream_url"]},
  {title: "Connection (MQTT)", keys: ["mqtt_host", "mqtt_port", "mqtt_use_tls", "mqtt_username", "mqtt_password", "discovery_prefix"]},
  {title: "Notifications", keys: ["notify_service", "notify_events"]},
  {title: "System", keys: ["log_level"]},
];
function fieldHtmlFor(f, st){
  const label = k => k.replace(/_/g, " ");
  const k = f.key, v = st[k];
  if (f.kind === "bool"){
    return '<div class="field check"><input type="checkbox" id="f_' + k +
      '" name="' + k + '"' + (v ? " checked" : "") + '><label for="f_' + k +
      '">' + esc(label(k)) + '</label></div>';
  } else if (f.kind === "password"){
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="password" id="f_' + k + '" name="' + k +
      '" autocomplete="new-password" placeholder="' +
      (v === "set" ? "saved" : "not set") + '">' +
      '<div class="hint">' + (v === "set" ? "Saved. " : "") +
      'Leave blank to keep the current value.</div></div>';
  } else if (f.kind === "log_level"){
    const opts = (f.choices || []).map(c =>
      '<option value="' + esc(c) + '"' + (c === v ? " selected" : "") +
      '>' + esc(c) + '</option>').join("");
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><select id="f_' + k + '" name="' + k + '">' + opts +
      '</select></div>';
  } else if (f.kind === "int" || f.kind === "float" || f.kind === "port"){
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="number" step="' + (f.kind === "float" ? "any" : "1") +
      '" id="f_' + k + '" name="' + k + '" value="' +
      esc(v === null || v === undefined ? "" : v) + '"></div>';
  } else if (f.kind === "zone"){
    return '<div class="field"><label for="f_' + k + '">' + esc(label(k)) +
      '</label><input type="text" id="f_' + k + '" name="' + k + '" value="' +
      esc(Array.isArray(v) ? v.join(",") : "") + '">' +
      '<div class="hint">x1,y1,x2,y2 — fractions of the frame, 0 to 1.</div></div>';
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
function modelChooserHtml(s, st, byKey){
  const ai = s.ai_status || {};
  const files = Array.isArray(s.model_files) ? s.model_files : [];
  const current = st["model_path"] || "";
  const statusLines =
    '<div class="hint">AI detection: ' +
    (ai.ai_on ? "ON — model" : "OFF — motion only") + '</div>' +
    '<div class="hint">Looking for: ' +
    (ai.classes && ai.classes.length
      ? esc(ai.classes.join(", ")) : "class names unavailable") +
    '</div>';
  if (!files.length){
    const fmp = byKey["model_path"];
    return (fmp ? fieldHtmlFor(fmp, st) : "") +
      '<div class="hint">No model files in the app folder yet — the AI has nothing to look for.</div>' +
      (s.model_download_available
        ? '<button type="button" class="savebtn" id="modeldownload">' +
          'Download Spike\'s model</button><div id="dlmsg"></div>'
        : "") +
      statusLines;
  }
  const opts = ['<option value=""' + (current ? "" : " selected") +
    '>None — motion only</option>'];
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
  return '<div class="field"><label for="f_model_path">' +
    'What to look for</label>' +
    '<select id="f_model_path" name="model_path">' + opts.join("") +
    '</select>' + statusLines + '</div>';
}
function renderSettings(s){
  const st = s.settings || {};
  const form = s.settings_form || {};
  if (!form.enabled || !form.fields || !form.fields.length){
    const stKeys = Object.keys(st).sort();
    const fmtVal = v => Array.isArray(v) ? v.join(", ")
      : (v === null || v === undefined ? "—" : String(v));
    $("settings").innerHTML = stKeys.length ? stKeys.map(k =>
      '<div class="kv"><span class="kk">' + esc(k.replace(/_/g, " ")) + '</span>' +
      '<span class="vv">' + esc(fmtVal(st[k])) + '</span></div>').join("")
      : '<span class="sub">No settings to show.</span>';
    return;
  }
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
  const parts = ['<form id="settingsform">',
    '<input type="hidden" name="_form" value="settings">'];
  SETTINGS_GROUPS.forEach((group, gi) => {
    const groupFields = group.keys.map(k => byKey[k]).filter(Boolean);
    if (!groupFields.length) return;
    const open = gi === 0;
    parts.push('<div class="menu" data-group="' + esc(group.title) + '">');
    parts.push('<button type="button" class="menu-head" data-menu-toggle="' +
      esc(group.title) + '" aria-expanded="' + (open ? "true" : "false") +
      '"><span>' + esc(group.title) + '</span>' +
      '<span class="chev" aria-hidden="true">' + (open ? "▾" : "▸") + '</span></button>');
    parts.push('<div class="menu-body" data-menu-body="' + esc(group.title) + '"' +
      (open ? "" : " hidden") + '>');
    if (group.title === "AI model"){
      // Advanced fields only: model_sha256 / labelmap_path.
      // model_path itself lives in the "Teach the AI" spot at
      // the bottom of the page, so it still renders exactly
      // once across the page.
      let advancedShown = false;
      for (const f of groupFields){
        if (!advancedShown){
          advancedShown = true;
          parts.push('<div class="hint">Advanced — file paths</div>');
        }
        rendered.add(f.key); parts.push(fieldHtml(f));
      }
    } else {
      for (const f of groupFields){ rendered.add(f.key); parts.push(fieldHtml(f)); }
    }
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
  $("settings").innerHTML = parts.join("");
  document.querySelectorAll("[data-menu-toggle]").forEach(btn => {
    btn.addEventListener("click", () => {
      const body = btn.parentElement
        ? btn.parentElement.querySelector(".menu-body") : null;
      if (!body) return;
      const open = body.hidden;
      body.hidden = !open;
      btn.setAttribute("aria-expanded", open ? "true" : "false");
      const chev = btn.querySelector(".chev");
      if (chev) chev.textContent = open ? "▾" : "▸";
    });
  });
  $("settingsform").addEventListener("submit", async ev => {
    ev.preventDefault();
    const msg = $("savemsg");
    msg.className = ""; msg.textContent = "Saving…";
    try {
      const r = await fetch("settings", {method: "POST",
        body: new URLSearchParams(new FormData(ev.target))});
      const out = await r.json();
      msg.className = out.ok ? "ok" : "err";
      msg.textContent = out.message || (out.ok ? "Saved." : "Save failed.");
    } catch (e) {
      msg.className = "err"; msg.textContent = "Save failed: " + e;
    }
  });
}
// "Teach the AI" spot (v1.5.4): its own section at the bottom
// of the page — the owner's placement ruling — NOT a settings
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
      try {
        const r = await fetch("settings", {method: "POST",
          body: new URLSearchParams(new FormData(ev.target))});
        const out = await r.json();
        msg.className = out.ok ? "ok" : "err";
        msg.textContent = out.message || (out.ok ? "Saved." : "Save failed.");
      } catch (e) {
        msg.className = "err"; msg.textContent = "Save failed: " + e;
      }
    });
    // One-tap model download (v1.5.4): present only when the
    // chooser found no model files and a downloader is wired.
    // On success the spot is rebuilt so the chooser appears
    // with the downloaded model in it — no manual reload.
    const dl = $("modeldownload");
    if (dl) dl.addEventListener("click", async () => {
      const msg = $("dlmsg");
      dl.disabled = true;
      if (msg){ msg.className = ""; msg.textContent = "Downloading Spike's model…"; }
      try {
        const r = await fetch("model/download", {method: "POST",
          body: new URLSearchParams({token: FORM_TOKEN})});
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
               : "None — motion only") + '</div></div>' +
      '<div class="hint">AI detection: ' +
      (ai.ai_on ? "ON — model" : "OFF — motion only") + '</div>' +
      '<div class="hint">Looking for: ' +
      (ai.classes && ai.classes.length
        ? esc(ai.classes.join(", ")) : "class names unavailable") +
      '</div>';
  }
}
// Ask spot (v1.5.4): "Is this Spike?" — the newest unanswered
// uncertain frame, its time and the confidence the AI had, and
// Yes/No buttons. Rebuilt ONLY when what it shows changes
// (askKey): the 3-second refresh must not yank a picture
// mid-answer, so while the same frame is up only the counts
// line is refreshed in place.
function renderAsk(s){
  const ask = s.ask || {awaiting: 0, yes: 0, no: 0, next: null};
  const ai = s.ai_status || {};
  const countsText = "Waiting to ask: " + ask.awaiting +
    " · Lessons saved: " + ask.yes + " yes, " + ask.no + " no";
  let key, html;
  if (!ai.ai_on){
    key = "off";
    html = '<div class="asktitle">Is this Spike?</div>' +
      '<div class="sub">The ask spot needs AI detection on. Right ' +
      'now the AI is off (motion only), so it never gets unsure ' +
      'about a picture. Pick a model above and, once the AI is ' +
      'running, the pictures it is not sure about will show up ' +
      'here.</div>' +
      '<div class="askcounts">' + esc(countsText) + '</div>';
  } else if (ask.next){
    key = "ask:" + ask.next.filename;
    const meta = [];
    if (ask.next.timestamp) meta.push(fmtTime(ask.next.timestamp));
    if (ask.next.confidence !== null && ask.next.confidence !== undefined)
      meta.push("the AI was " + Math.round(ask.next.confidence * 100) +
                "% sure — not sure enough");
    html = '<div class="asktitle">Is this Spike?</div>' +
      '<img class="askimg" src="uncertain/' +
      encodeURIComponent(ask.next.filename) +
      '" alt="A picture the AI is not sure about">' +
      (meta.length ? '<div class="askmeta">' + esc(meta.join(" · ")) +
                     '</div>' : "") +
      '<div class="askbtns">' +
      '<button type="button" class="askbtn" id="askyes">' +
      'Yes — that\'s Spike</button>' +
      '<button type="button" class="askbtn no" id="askno">No</button>' +
      '</div><div id="askmsg"></div>' +
      '<div class="askcounts">' + esc(countsText) + '</div>';
  } else {
    key = "empty";
    html = '<div class="asktitle">Is this Spike?</div>' +
      '<div class="sub">Nothing to ask right now — when the AI ' +
      'isn\'t sure about a picture, it will show up here.</div>' +
      '<div class="askcounts">' + esc(countsText) + '</div>';
  }
  if (key !== askKey){
    askKey = key;
    $("askspot").innerHTML = html;
    const yes = $("askyes"), no = $("askno");
    if (yes && ask.next)
      yes.addEventListener("click", () => answerAsk(ask.next.filename, "yes"));
    if (no && ask.next)
      no.addEventListener("click", () => answerAsk(ask.next.filename, "no"));
  } else {
    const box = $("askspot").querySelector(".askcounts");
    if (box) box.textContent = countsText;
  }
}
async function answerAsk(filename, verdict){
  const msg = $("askmsg");
  if (msg){ msg.className = ""; msg.textContent = "Saving…"; }
  try {
    const r = await fetch("answer", {method: "POST",
      body: new URLSearchParams(
        {token: FORM_TOKEN, frame: filename, verdict: verdict})});
    const out = await r.json();
    if (out.ok){
      if (msg){
        msg.className = "ok";
        msg.textContent = "Saved — that's a lesson for the next training.";
      }
      tick();  // pull the next question (or the empty state) now
    } else if (msg){
      msg.className = "err";
      msg.textContent = out.message || "Could not save that answer.";
    }
  } catch (e) {
    if (msg){ msg.className = "err"; msg.textContent = "Could not save that answer: " + e; }
  }
}
async function tick(){
  try {
    const r = await fetch("api/status", {cache: "no-store"});
    if (r.ok) render(await r.json());
  } catch (e) { /* next tick retries */ }
}
tick(); setInterval(tick, 3000);
</script>
</body>
</html>
"""


class PanelState:
    """Latest detector state for the panel; the worker writes, the
    HTTP handler reads. Plain data only — no behaviour attached."""

    def __init__(self, camera_entity: str, mode: str, snapshot_dir: str,
                 uncertain_dir: str = "", settings: dict | None = None,
                 sampler=None, settings_fields: list | None = None,
                 on_save=None, update_checker=None, model_dir: str = "",
                 feedback_root: str = "", model_downloader=None):
        # "What to look for" chooser (v1.5.3): the folder the panel
        # scans, display-only, for model files the owner can pick
        # as model_path (main.py passes /share/animal_detector).
        # Empty means no scan — the chooser then offers no files.
        self._model_dir = model_dir or ""
        # Ask spot (v1.5.4): where app/feedback.py files the
        # owner's Yes/No verdicts as training lessons. main.py
        # passes the configured feedback_root; the default is
        # feedback.py's own live default.
        self.feedback_root = feedback_root or feedback.DEFAULT_FEEDBACK_ROOT
        # Model download (v1.5.4): the caller-supplied downloader
        # (app/model_download.ModelDownloader) behind the Teach
        # spot's "Download Spike's model" button. None means the
        # button is not offered and POST /model/download refuses.
        self._model_downloader = model_downloader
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
        self._stale = False
        self._failures_today = 0
        self._meta: dict = {}
        self._events: deque = deque(maxlen=60)
        self._live = None  # LiveView-like source (app/liveview.py)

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
                    submitted[key] = [float(p) for p in parts if p != ""]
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
        return self._on_save(submitted)

    def add_event(self, kind: str, cls: str, at: str,
                  snapshot: str | None = None) -> None:
        with self._lock:
            self._events.append({
                "kind": kind,
                "class": cls,
                "at": at,
                "snapshot": os.path.basename(snapshot) if snapshot else None,
            })

    def update(self, *, frame=None, frame_at=None, present=None,
               confidence=None, last_seen=None, camera_ok=None,
               stale=None, failures_today=None) -> None:
        with self._lock:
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
            base = {
                "camera_entity": self.camera_entity,
                "mode": self.mode,
                "camera_ok": self._camera_ok,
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
        base["snapshots"] = all_snaps[:24]
        base["snapshot_count"] = len(all_snaps)
        base["uncertain_waiting"] = self._uncertain_count()
        base["ask"] = self.ask_status()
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
            "model_path": _model_path,
            "classes": _model_class_names(_model_path, _labelmap_path),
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
        base["live"] = live_source is not None
        base["live_ok"] = (
            bool(live_source.ok()) if live_source is not None else False)
        return base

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

    def snapshots(self, limit: int = 8) -> list[str]:
        return self._all_snapshots()[:limit]

    def _uncertain_count(self) -> int:
        if not self.uncertain_dir:
            return 0
        return len(glob.glob(os.path.join(self.uncertain_dir, "uncertain_*.jpg")))

    def ask_status(self) -> dict:
        """The ask spot's data (v1.5.4): lesson counts plus the
        newest unanswered frame, from app/feedback.py.

        {"awaiting", "yes", "no", "next"} where next is
        {"filename", "timestamp", "confidence"} for the frame the
        card asks about, or None when there is nothing to ask.
        feedback.py reports only metadata the collector actually
        recorded (timestamp/confidence parsed from the filename,
        None when unparseable) — nothing is invented here either.
        A feedback failure must never break the panel's status,
        so any error degrades to all-zeros with next None.
        """
        try:
            counts = feedback.summary(self.feedback_root, self.uncertain_dir)
            frames = feedback.list_unanswered(self.uncertain_dir)
        except Exception:  # the ask spot is an extra, never a fault
            return {"awaiting": 0, "yes": 0, "no": 0, "next": None}
        nxt = None
        if frames:
            first = frames[0]
            nxt = {
                "filename": first["filename"],
                "timestamp": first["timestamp"],
                "confidence": first["confidence"],
            }
        return {
            "awaiting": counts["awaiting"],
            "yes": counts["yes"],
            "no": counts["no"],
            "next": nxt,
        }

    def download_model(self) -> tuple[bool, str]:
        """Run the caller-supplied model downloader, if any.

        The downloader (app/model_download.py) fetches exactly
        one pinned, fingerprint-verified file; this state only
        delegates. Without one, the honest answer is that the
        download is not available here.
        """
        if self._model_downloader is None:
            return False, "Model download is not available on this page."
        return self._model_downloader.download()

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
                page = _PAGE_HTML.replace("__PANEL_TOKEN__", state.form_token)
                self._send(200, page.encode("utf-8"),
                           "text/html; charset=utf-8")
            elif path == "/api/status":
                self._send(200, json.dumps(state.status()).encode("utf-8"),
                           "application/json")
            elif path == "/frame.jpg":
                data = state.frame()
                if data is None:
                    self._send(404, b"no frame yet", "text/plain")
                else:
                    self._send(200, data, "image/jpeg")
            elif path == "/live.mjpg":
                self._stream_live()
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
            else:
                self._send(404, b"not found", "text/plain")

        def _stream_live(self):
            """MJPEG stream of the live view's newest frames.

            Polls the attached source for a new sequence number and
            writes each fresh frame as one multipart part. Runs until
            the viewer goes away or the panel server stops.
            """
            if not state.has_live():
                self._send(404, b"live view not configured", "text/plain")
                return
            self.send_response(200)
            self.send_header(
                "Content-Type", "multipart/x-mixed-replace; boundary=frame")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            last_seq = 0
            try:
                while not getattr(self.server, "_panel_stopping", False):
                    data, seq = state.live_latest()
                    if data is not None and seq != last_seq:
                        last_seq = seq
                        self.wfile.write(
                            b"--frame\r\n"
                            b"Content-Type: image/jpeg\r\n"
                            b"Content-Length: "
                            + str(len(data)).encode("ascii")
                            + b"\r\n\r\n" + data + b"\r\n")
                        self.wfile.flush()
                    else:
                        time.sleep(0.05)
            except (BrokenPipeError, ConnectionResetError,
                    ConnectionAbortedError):
                pass  # the viewer closed the page; nothing to do

        def _reject(self):
            self._send(405, b"read-only panel", "text/plain")

        def do_POST(self):  # noqa: N802 (handler API name)
            # The three writes the panel accepts (owner rule
            # changes, v1.5.2 + v1.5.4): the settings form, one
            # verdict on one uncertain frame, and the pinned
            # model download. Every other POST — and every other
            # verb below — keeps the blanket rejection.
            path = urlparse(self.path).path
            if path == "/settings":
                self._save_settings()
            elif path == "/answer":
                self._answer()
            elif path == "/model/download":
                self._download_model()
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
            # Two forms post here (v1.5.4): the settings form and
            # the Teach-the-AI chooser's mini-form. Each is parsed
            # scoped to its own fields, so neither can wipe the
            # other's values — see PanelState.parse_settings_form.
            if form.pop("_form", "") == "teach":
                submitted, error = state.parse_settings_form(
                    form, only={"model_path"})
            else:
                submitted, error = state.parse_settings_form(
                    form, skip_absent={"model_path"})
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
            ok, message = state.download_model()
            if not ok:
                self._send_json(502, {"ok": False, "message": message})
                return
            self._send_json(200, {
                "ok": True,
                "message": message,
                "model_files": _scan_model_files(state._model_dir),
            })

        def _answer(self):
            """POST /answer (v1.5.4): one verdict on one frame.

            Token-guarded exactly like /settings. The body names
            the frame by FILENAME (a basename that must resolve
            inside the configured uncertain dir and exist there)
            plus verdict yes|no; app/feedback.py does the filing
            (copy + index, then the original is removed). 200
            returns the updated lesson counts; a malformed name
            or verdict is a 400; a well-formed name for a frame
            that is not there is a 404. Nothing here touches
            detection, presence, or the model — a verdict is a
            training lesson, full stop.
            """
            form = self._read_form()
            if form is None or not self._token_ok(form):
                return
            verdict = str(form.get("verdict", "")).strip().lower()
            if verdict not in feedback.VERDICTS:
                self._send_json(
                    400, {"ok": False,
                          "message": "verdict must be yes or no"})
                return
            filename = str(form.get("frame", ""))
            if not filename or filename in (".", "..") \
                    or filename != os.path.basename(filename):
                self._send_json(
                    400, {"ok": False, "message": "bad frame name"})
                return
            if not state.uncertain_dir:
                self._send_json(
                    404, {"ok": False, "message": "frame not found"})
                return
            root = os.path.abspath(state.uncertain_dir)
            frame_path = os.path.join(root, filename)
            if os.path.dirname(os.path.abspath(frame_path)) != root \
                    or not os.path.isfile(frame_path):
                self._send_json(
                    404, {"ok": False, "message": "frame not found"})
                return
            try:
                feedback.record_verdict(
                    frame_path, verdict, state.feedback_root)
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
            ask = state.ask_status()
            self._send_json(200, {
                "ok": True,
                "message": "Saved.",
                "awaiting": ask["awaiting"],
                "yes": ask["yes"],
                "no": ask["no"],
                "ask": ask,
            })

        def _send_json(self, code, payload: dict):
            self._send(code, json.dumps(payload).encode("utf-8"),
                       "application/json")

        def _send(self, code, body: bytes, content_type: str):
            self.send_response(code)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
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
