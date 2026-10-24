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
- Read-only. GET is the only verb served (everything else gets 405).
  The page shows what the detector sees and has seen: the latest
  frame, presence per class, the event list, saved snapshots, and
  health counters. There are no controls and no actions —
  detection-only applies to the panel too.
- No path to action. The handler is handed a PanelState (plain data
  the worker updates each cycle) and nothing else: no API client, no
  publisher, no config object. An HTTP request cannot reach any
  behaviour in the add-on beyond reading that data.
- Optional live view. When the owner configures an RTSP stream URL,
  a frame grabber (app/liveview.py) attaches to the state and
  /live.mjpg serves its newest frames as an MJPEG stream. Still
  view-only: detection never uses that stream.
- Standard library only; no new dependencies.

PanelState is updated by the worker in main.py; PanelServer runs it
on a background thread alongside the scan loop.
"""
from __future__ import annotations

import glob
import json
import logging
import os
import re
import threading
import time
from collections import deque
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse

log = logging.getLogger("animal_detector.panel")

_SNAP_NAME = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9_.-]*\.(?:jpg|jpeg|png)$", re.IGNORECASE)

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
  .foot { color: #6f8577; font-size: 12.5px; margin-top: 22px; line-height: 1.5; }
</style>
</head>
<body>
<div class="wrap">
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

  <p class="foot">Read-only: this page only shows what the detector sees.
    Detection only — it never controls lights, heating, or anything else.
    Frames the detector is unsure about are saved for labeling — that is how
    it learns your animal.</p>
</div>
<script>
const $ = id => document.getElementById(id);
let lastSnaps = "", lastFrameAt = "";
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
  $("system").innerHTML = tiles.map(t =>
    '<div class="tile"><div class="k">' + esc(t[0]) + '</div>' +
    '<div class="v ' + t[2] + '">' + esc(t[1]) + '</div></div>').join("");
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
                 uncertain_dir: str = ""):
        self.camera_entity = camera_entity
        self.mode = mode
        self.snapshot_dir = snapshot_dir
        self.uncertain_dir = uncertain_dir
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
                self._send(200, _PAGE_HTML.encode("utf-8"),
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

        do_POST = _reject
        do_PUT = _reject
        do_PATCH = _reject
        do_DELETE = _reject
        do_HEAD = _reject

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
