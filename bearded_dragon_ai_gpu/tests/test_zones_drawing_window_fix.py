"""Zones drawing window fix (v1.12.60) — the 2026-10-27 09:55 case.

Owner screenshot (Zones tab): the drawing picture is a broken
<img> (broken-image icon + alt text on a thin black strip, so
the drawing window looks collapsed/closed), while the Draw mode
says Rectangle AND the outline-only controls (Finish outline /
Undo point / Cancel drawing + "Tap the first point again to
close the outline") are on show at the same time. His saved
zones/marks data is intact in the same shot — the fault is the
drawing window, not his data.

Proven causes, pinned here:

1. Mixed mode controls. buildZones renders the outline draft
   bar with the HTML `hidden` attribute as its only hide, but
   the page CSS sets `.zonedraftbar { display: flex; ... }` —
   an author `display` rule beats the UA `[hidden]` rule, so
   the bar (outline buttons + outline help) was visible in
   EVERY mode and state. buildZones also keyed the bar on the
   draft alone, never the mode, so a draft left over in
   rectangle mode showed it too. Fix: the bar renders hidden
   unless mode is outline AND a draft exists, paintZones keeps
   `hidden` in sync as points change, and the CSS gains a
   `.zonedraftbar[hidden] { display: none; }` guard so the
   attribute can never be overridden again.

2. A failed Zones picture load never recovered. The Zones
   <img> had no retry and no error path: renderZones rebuilds
   only when its key changes and never while a drawing is
   pending/dirty — by design — so ONE failed load (the picture
   route answering 404 at that moment) left a broken image for
   the whole session, exactly like the Live hero bug fixed in
   v1.12.2 and the cage picture's never-loaded retry. Fix:
   renderZones retries ONLY the <img> src (fresh cache-buster
   via zonesPictureSrc, the same builder buildZones uses)
   while the img is complete with naturalWidth 0 — no rebuild,
   so a draft/pending/dirty drawing and every saved zone are
   untouched, and a loaded picture is never refreshed (it
   stays a still).

Server flow driven end-to-end here the way the page drives it
(pin -> status -> bytes -> the /saved-zones-picture.jpg route):
info and bytes must agree — a pinned picture on disk serves
its exact bytes (also after a restart), and an orphan jpg
without its meta is NOT dressed up as a manual picture.
Zones data (zones_json classics + customs) must load and save
unchanged through the whole fixed flow.
"""
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import cage_objects  # noqa: E402,F401  (PanelState default wiring)
from webui import PanelServer, PanelState, _PAGE_HTML  # noqa: E402


def _frame(patch_color=(200, 50, 50)):
    arr = np.full((120, 160, 3), 40, dtype=np.uint8)
    arr[30:60, 40:80] = patch_color
    return arr


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _src():
    with open(os.path.join(
            os.path.dirname(__file__), "..", "app", "webui.py"),
            encoding="utf-8") as fh:
        return fh.read()


def _extract(src, start, end):
    a = src.index(start)
    b = src.index(end, a)
    return src[a:b]


def _extract_opt(src, start, end):
    if start not in src:
        return ""
    return _extract(src, start, end)


# ----------------------------------------------------------------
# 1. Draft bar: CSS + real buildZones output, per mode/state.
# ----------------------------------------------------------------

class DraftBarCssTests(unittest.TestCase):
    def test_hidden_attribute_wins_over_draftbar_display(self):
        # The author rule `.zonedraftbar { display: flex }`
        # defeated the `hidden` attribute (UA [hidden] loses to
        # any author display rule). A scoped guard must exist
        # so hidden always hides this bar.
        self.assertRegex(
            _PAGE_HTML,
            r"\.zonedraftbar\[hidden\]\s*\{\s*display:\s*none",
            "no .zonedraftbar[hidden] display:none guard — the "
            "hidden attribute is overridden by display:flex and "
            "the outline bar shows in every mode")


BUILDZONES_DRIVER = r"""
function makeEl(id){
  const el = { id: id, innerHTML: "", textContent: "", hidden: false,
    disabled: false, style: {}, dataset: {}, value: "",
    classList: { add(){}, remove(){}, toggle(){} },
    addEventListener(){}, querySelector: () => null,
    querySelectorAll: () => [], getAttribute: () => null,
    getBoundingClientRect: () => ({left: 0, top: 0, width: 100, height: 100}) };
  return el;
}
const els = {};
const document = {
  getElementById: (id) => (els[id] = els[id] || makeEl(id)),
  querySelectorAll: () => [],
  createElement: () => { const o = { _t: "" };
    Object.defineProperty(o, "textContent",
      { set(v){ this._t = String(v); }, get(){ return this._t; } });
    Object.defineProperty(o, "innerHTML",
      { get(){ return this._t; } });
    return o; },
  activeElement: null,
};
const $ = (id) => document.getElementById(id);
let FORM_TOKEN = "tok";
function saveZones(){}
function cageRebaselineAll(){}
%s
(async () => {
  const out = {};
  const zone = {id: "basking", name: "Basking", classic: "basking",
    shape: "rect", points: [[0.55, 0.05], [0.95, 0.45]]};
  zonesCanvasInfo = {source: "snapshot",
    snapshot: "20261027_090000_motion.jpg", frame_at: null,
    live_available: false};
  zonesList = [zone]; zonesActiveId = "basking";
  zoneCageObjects = [];
  const draft = {points: [[0.1, 0.1], [0.3, 0.1], [0.3, 0.3]]};
  const scenarios = {
    rect_with_stuck_draft: {mode: "rect", draft: draft},
    outline_with_draft: {mode: "outline", draft: draft},
    rect_no_draft: {mode: "rect", draft: null},
    outline_no_draft: {mode: "outline", draft: null},
  };
  for (const name of Object.keys(scenarios)){
    const sc = scenarios[name];
    zonesMode = sc.mode; zonesDraft = sc.draft; zonesPending = null;
    els.zones = makeEl("zones");
    buildZones();
    const html = els.zones.innerHTML;
    const m = html.match(/<div class="zonedraftbar"[^>]*>/);
    out[name] = {tag: m ? m[0] : null,
      hidden: m ? /\bhidden\b/.test(m[0]) : null,
      hasFinish: html.indexOf("Finish outline") >= 0};
  }
  console.log(JSON.stringify(out));
})();
"""


def _run_buildzones():
    src = _src()
    fns = "\n".join([
        _extract(src, "function esc(s)", "function fmtTime"),
        _extract(src, "function fmtTime", "// Live-stream retry"),
        _extract(src, "function normRect", "// Ask spot:"),
        _extract(src, "const ZONE_CLASSICS", "function renderZones"),
    ])
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "driver.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(BUILDZONES_DRIVER % fns)
        out = subprocess.run(["node", path],
                             capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "node not available")
class DraftBarRenderTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = _run_buildzones()

    def test_rect_mode_with_stuck_draft_hides_outline_bar(self):
        # The screenshot state: Rectangle selected, an outline
        # draft left over — the outline-only bar must be hidden.
        self.assertTrue(
            self.res["rect_with_stuck_draft"]["hidden"],
            "outline draft bar visible in rectangle mode: %s"
            % self.res["rect_with_stuck_draft"]["tag"])

    def test_outline_mode_with_draft_shows_bar(self):
        self.assertFalse(self.res["outline_with_draft"]["hidden"])
        self.assertTrue(self.res["outline_with_draft"]["hasFinish"])

    def test_no_draft_hides_bar_in_both_modes(self):
        self.assertTrue(self.res["rect_no_draft"]["hidden"])
        self.assertTrue(self.res["outline_no_draft"]["hidden"])


# ----------------------------------------------------------------
# 2. Zones picture retry: a never-loaded img heals on the tick;
#    a loaded one is never refreshed; drafts are never touched.
# ----------------------------------------------------------------

RENDERZONES_DRIVER = r"""
function makeEl(id){
  const el = { id: id, innerHTML: "", textContent: "", hidden: false,
    disabled: false, style: {}, dataset: {}, value: "",
    classList: { add(){}, remove(){}, toggle(){} },
    addEventListener(){}, querySelector: () => null,
    querySelectorAll: () => [], getAttribute: () => null };
  return el;
}
const els = {};
const document = {
  getElementById: (id) => (els[id] = els[id] || makeEl(id)),
  querySelectorAll: () => [], activeElement: null,
};
const $ = (id) => document.getElementById(id);
let zonesKey = "", zonesList = null, zonesActiveId = null;
let cameraShift = null;
let zonesMode = "rect", zonesDraft = null, zonesPending = null;
let zonesDirty = false, zonesDragging = false;
let zonesCanvasInfo = null, zonesLivePinned = false;
let zonesNameDraft = "";  // page state the tick guard reads
let zoneCageObjects = [];
let buildCount = 0;
function buildZones(){ buildCount++; }
function updateZoneCountsEl(){}
function esc(s){ return String(s); }
const img = { complete: true, naturalWidth: 0, _src: "saved-zones-picture.jpg?t=1", sets: 0 };
Object.defineProperty(img, "src",
  { get(){ return this._src; }, set(v){ this._src = v; this.sets++; } });
els.zonewrap = makeEl("zonewrap");
els.zonewrap.querySelector = (sel) => (sel === "img" ? img : null);
%s
(async () => {
  const out = {};
  const zone = {id: "basking", name: "Basking", classic: "basking",
    shape: "rect", points: [[0.55, 0.05], [0.95, 0.45]]};
  const manual = {source: "manual", snapshot: null,
    frame_at: "2026-10-27T09:40:00-02:30", live_available: true};
  const status = {zones: [zone], zones_canvas: manual,
    cage_objects: [], camera_shift: null};
  // First tick establishes the drawer + keys (stub build).
  renderZones(status);
  out.afterFirst = {buildCount: buildCount, pinned: zonesLivePinned};
  // Tick again, nothing changed, img still broken: the src
  // must be retried (fresh assignment) with NO rebuild.
  img.sets = 0; const buildsBefore = buildCount;
  renderZones(status);
  out.brokenTick = {imgSets: img.sets, src: img.src,
    builds: buildCount - buildsBefore,
    listKept: zonesList.length === 1 && zonesList[0].id === "basking"};
  // A loaded picture is a still: never refreshed by a tick.
  img.naturalWidth = 800; img.sets = 0;
  renderZones(status);
  out.loadedTick = {imgSets: img.sets};
  // Broken again, now with a drawing pending: retry must
  // still fire and the pending mark must survive untouched.
  img.naturalWidth = 0; img.sets = 0;
  zonesPending = {id: "custom-x", name: "Rock", classic: null};
  const pendingBefore = JSON.stringify(zonesPending);
  renderZones(status);
  out.pendingTick = {imgSets: img.sets,
    pendingKept: JSON.stringify(zonesPending) === pendingBefore,
    builds: buildCount - buildsBefore};
  console.log(JSON.stringify(out));
})();
"""


def _run_renderzones():
    src = _src()
    fns = "\n".join([
        _extract(src, "function cameraShiftKey", "let zonesMode"),
        _extract(src, "function zonesPinnedKey",
                 "// Zones manual picture update"),
        _extract_opt(src, "function zonesPictureSrc",
                     "function zonesPictureLabel"),
        _extract(src, "function renderZones", "function cageStatusText"),
    ])
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "driver.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(RENDERZONES_DRIVER % fns)
        out = subprocess.run(["node", path],
                             capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@unittest.skipUnless(shutil.which("node"), "node not available")
class PictureRetryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.res = _run_renderzones()

    def test_broken_picture_retries_src_without_rebuild(self):
        self.assertGreaterEqual(
            self.res["brokenTick"]["imgSets"], 1,
            "a never-loaded Zones picture was never retried — "
            "one failed load stays broken for the session")
        self.assertIn("saved-zones-picture.jpg",
                      self.res["brokenTick"]["src"])
        self.assertEqual(self.res["brokenTick"]["builds"], 0)
        self.assertTrue(self.res["brokenTick"]["listKept"])

    def test_loaded_picture_is_never_refreshed(self):
        self.assertEqual(self.res["loadedTick"]["imgSets"], 0)

    def test_retry_preserves_pending_drawing(self):
        self.assertGreaterEqual(self.res["pendingTick"]["imgSets"], 1)
        self.assertTrue(self.res["pendingTick"]["pendingKept"])


# ----------------------------------------------------------------
# 3. Server flow, the way the page drives it.
# ----------------------------------------------------------------

class PictureServingFlowTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.cage_path = os.path.join(self._tmp.name, "cage.json")
        self.state = PanelState(
            "camera.example", "model", self.snaps, self.uncertain,
            cage_objects_path=self.cage_path)
        self.state._source_mode = "http_jpeg"
        self.state.update(frame=_jpeg(_frame()),
                          frame_at="2026-10-27T09:40:00-02:30",
                          stale=False)

    def _get(self, base, path):
        try:
            with urllib.request.urlopen(base + path, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_pin_status_bytes_route_agree_even_after_restart(self):
        ok, _at = self.state.zones_picture_save_live()
        self.assertTrue(ok)
        self.assertEqual(
            self.state.status()["zones_canvas"]["source"], "manual")
        expected = self.state.zones_picture_bytes()
        self.assertIsNotNone(expected)
        self.assertEqual(expected[:2], b"\xff\xd8")
        server = PanelServer(self.state, 0)
        server.start()
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"
        code, body = self._get(base, "/saved-zones-picture.jpg?t=12345")
        self.assertEqual(code, 200)
        self.assertEqual(body, expected)
        # Restart: a fresh PanelState on the same share dir must
        # still report the manual picture AND serve its bytes.
        st2 = PanelState(
            "camera.example", "model", self.snaps, self.uncertain,
            cage_objects_path=self.cage_path)
        self.assertEqual(
            st2.status()["zones_canvas"]["source"], "manual")
        self.assertEqual(st2.zones_picture_bytes(), expected)

    def test_orphan_jpg_without_meta_is_not_a_manual_picture(self):
        ok, _at = self.state.zones_picture_save_live()
        self.assertTrue(ok)
        jpg, meta = self.state._zones_picture_paths()
        os.remove(meta)
        # Info and bytes agree: no meta, no manual picture —
        # the page falls back honestly instead of rendering an
        # <img> the route would 404.
        self.assertIsNone(self.state.zones_picture_info())
        self.assertIsNone(self.state.zones_picture_bytes())
        self.assertNotEqual(
            self.state.status()["zones_canvas"]["source"], "manual")
        self.assertTrue(os.path.isfile(jpg))  # orphan left as-is

    def test_missing_jpg_is_honest_404_not_silent_disagreement(self):
        ok, _at = self.state.zones_picture_save_live()
        self.assertTrue(ok)
        jpg, _meta = self.state._zones_picture_paths()
        os.remove(jpg)
        self.assertIsNone(self.state.zones_picture_info())
        self.assertIsNone(self.state.zones_picture_bytes())
        server = PanelServer(self.state, 0)
        server.start()
        self.addCleanup(server.stop)
        code, _body = self._get(
            f"http://127.0.0.1:{server.port}",
            "/saved-zones-picture.jpg")
        self.assertEqual(code, 404)


# ----------------------------------------------------------------
# 4. The owner's saved zones survive the fixed flow untouched.
# ----------------------------------------------------------------

ZONES_FIXTURE = [
    {"id": "basking", "name": "Basking", "classic": "basking",
     "shape": "rect", "points": [[0.55, 0.05], [0.95, 0.45]]},
    {"id": "hide", "name": "Hide", "classic": "hide",
     "shape": "poly",
     "points": [[0.02, 0.55], [0.30, 0.55], [0.30, 0.95],
                [0.02, 0.95]]},
    {"id": "feed", "name": "Feed", "classic": "feed",
     "shape": "rect", "points": [[0.40, 0.60], [0.60, 0.95]]},
    {"id": "custom-rock", "name": "Rock", "classic": None,
     "shape": "rect", "points": [[0.62, 0.10], [0.80, 0.30]]},
    {"id": "custom-supply", "name": "Basket of supply",
     "classic": None, "shape": "poly",
     "points": [[0.35, 0.30], [0.55, 0.30], [0.55, 0.55],
                [0.35, 0.55]]},
]


class ZonesDataPreservationTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.settings = {
            "zones_json": json.dumps(ZONES_FIXTURE),
            "basking_zone": [0.55, 0.05, 0.95, 0.45],
            "hide_zone": [0.02, 0.55, 0.30, 0.95],
            "feed_zone": [0.40, 0.60, 0.60, 0.95],
        }
        self.saved = []

        def _on_save(submitted):
            self.saved.append(dict(submitted))
            return True, "saved"

        self.state = PanelState(
            "camera.example", "model", self.snaps, self.uncertain,
            settings=dict(self.settings), on_save=_on_save,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"))
        self.state._source_mode = "http_jpeg"
        self.state.update(frame=_jpeg(_frame()),
                          frame_at="2026-10-27T09:40:00-02:30",
                          stale=False)

    def test_zones_load_intact(self):
        self.assertEqual(self.state.status()["zones"], ZONES_FIXTURE)

    def test_picture_cycle_and_zones_save_leave_zones_unchanged(self):
        before = self.state.status()["zones"]
        self.assertTrue(self.state.zones_picture_save_live()[0])
        self.assertTrue(self.state.zones_picture_clear())
        self.assertTrue(self.state.zones_picture_save_live()[0])
        self.assertEqual(self.state.status()["zones"], before)
        # A zones save round-trip of the same list (what Save
        # zones posts) keeps every zone and the synced classic
        # options exactly as they were.
        ok, _msg = self.state.save_settings(
            {"zones_json": json.dumps(ZONES_FIXTURE)})
        self.assertTrue(ok)
        self.assertEqual(self.state.status()["zones"], ZONES_FIXTURE)
        settings = self.state.status()["settings"]
        self.assertEqual(settings["basking_zone"],
                         [0.55, 0.05, 0.95, 0.45])
        self.assertEqual(settings["hide_zone"],
                         [0.02, 0.55, 0.30, 0.95])
        self.assertEqual(settings["feed_zone"],
                         [0.40, 0.60, 0.60, 0.95])


# ----------------------------------------------------------------
# 5. Live-evidence round (2026-10-27 10:17 diagnostics bundle):
#    the owner's install is http_jpeg (go2rtc frame URL, no live
#    source object attached to the panel, frames flowing, frame
#    age ~1s) — so the whole pin flow is driven here over real
#    HTTP with production-shaped wiring (settings-seeded
#    source_mode + per-cycle update(source_mode=...)), and with
#    a synthetic zones state: zones_json = ONLY the Basking
#    classic rect, hide_zone/feed_zone empty.
# ----------------------------------------------------------------

JPEG_FIXTURE_ZONES = [
    {"id": "basking", "name": "Basking", "classic": "basking",
     "shape": "rect", "points": [[0.62, 0.08], [0.91, 0.34]]},
]
JPEG_FIXTURE_SETTINGS = {
    "source_mode": "http_jpeg",
    "zones_json": json.dumps(JPEG_FIXTURE_ZONES),
    "basking_zone": [0.62, 0.08, 0.91, 0.34],
    "hide_zone": [],
    "feed_zone": [],
}


class HttpJpegPictureFlowTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.frame = _jpeg(_frame())
        self.state = PanelState(
            "", "model", self.snaps, self.uncertain,
            settings=dict(JPEG_FIXTURE_SETTINGS),
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"))
        # The worker's per-cycle handoff, http_jpeg shape.
        self.state.update(frame=self.frame,
                          frame_at="2026-10-27T09:55:00-02:30",
                          stale=False, source_mode="http_jpeg")
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _get(self, path):
        try:
            with urllib.request.urlopen(self.base + path,
                                        timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _post(self, path, fields):
        import urllib.parse
        data = urllib.parse.urlencode(fields).encode()
        req = urllib.request.Request(self.base + path, data=data,
                                     method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_http_jpeg_full_pin_flow_over_http(self):
        # His zones load exactly (one classic, nothing invented).
        code, body = self._get("/api/status")
        self.assertEqual(code, 200)
        status = json.loads(body)
        self.assertEqual(status["zones"], JPEG_FIXTURE_ZONES)
        self.assertEqual(status["source_mode"], "http_jpeg")
        # The client's probe: /liveframe.jpg serves the scan
        # frame in http_jpeg mode (the freeze fallback).
        code, body = self._get("/liveframe.jpg")
        self.assertEqual(code, 200)
        self.assertEqual(body, self.frame)
        # Pin over HTTP, the way Update picture does.
        code, out = self._post("/api/camera-shift/pin-picture",
                               {"token": self.state.form_token})
        self.assertEqual(code, 200, out)
        self.assertTrue(out["ok"], out)
        # Status now reports the manual picture...
        code, body = self._get("/api/status")
        status = json.loads(body)
        self.assertEqual(status["zones_canvas"]["source"], "manual")
        # ...and the route serves the exact pinned frame bytes.
        code, body = self._get("/saved-zones-picture.jpg?t=4242")
        self.assertEqual(code, 200)
        self.assertEqual(body, self.frame)
        # Zones untouched by the whole flow.
        self.assertEqual(status["zones"], JPEG_FIXTURE_ZONES)

    def test_http_jpeg_no_frame_pin_is_honest_failure(self):
        fresh = PanelState(
            "", "model", self.snaps, self.uncertain,
            settings=dict(JPEG_FIXTURE_SETTINGS),
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"))
        server = PanelServer(fresh, 0)
        server.start()
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"
        import urllib.parse
        data = urllib.parse.urlencode(
            {"token": fresh.form_token}).encode()
        req = urllib.request.Request(
            base + "/api/camera-shift/pin-picture", data=data,
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                code, out = resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            code, out = exc.code, json.loads(exc.read())
        # No frame yet: the pin refuses plainly (never a faked
        # picture), status offers NO picture (the page's honest
        # "No picture yet" words), and the route 404s.
        self.assertFalse(out["ok"], out)
        self.assertEqual(
            fresh.status()["zones_canvas"]["source"], None)
        try:
            with urllib.request.urlopen(
                    base + "/saved-zones-picture.jpg",
                    timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertEqual(code, 404)


PENDING_DRIVER = r"""
function makeEl(id){
  const el = { id: id, innerHTML: "", textContent: "", hidden: false,
    disabled: false, style: {}, dataset: {}, value: "",
    classList: { add(){}, remove(){}, toggle(){} },
    addEventListener(){}, querySelector: () => null,
    querySelectorAll: () => [], getAttribute: () => null,
    getBoundingClientRect: () => ({left: 0, top: 0, width: 100, height: 100}) };
  return el;
}
const els = {};
const document = {
  getElementById: (id) => (els[id] = els[id] || makeEl(id)),
  querySelectorAll: () => [],
  createElement: () => { const o = { _t: "" };
    Object.defineProperty(o, "textContent",
      { set(v){ this._t = String(v); }, get(){ return this._t; } });
    Object.defineProperty(o, "innerHTML",
      { get(){ return this._t; } });
    return o; },
  activeElement: null,
};
const $ = (id) => document.getElementById(id);
let FORM_TOKEN = "tok";
function saveZones(){}
function cageRebaselineAll(){}
%s
(async () => {
  const out = {};
  // The owner's exact state: only the Basking classic saved,
  // and a pending mark for that same classic (draw entered).
  zonesCanvasInfo = {source: "manual", snapshot: null,
    frame_at: "2026-10-27T09:55:00-02:30", live_available: true};
  zonesList = [{id: "basking", name: "Basking", classic: "basking",
    shape: "rect", points: [[0.62, 0.08], [0.91, 0.34]]}];
  zonesActiveId = "basking";
  zoneCageObjects = [];
  zonesMode = "rect"; zonesDraft = null;
  zonesPending = {id: "basking", name: "Basking", classic: "basking"};
  els.zones = makeEl("zones");
  buildZones();
  const during = els.zones.innerHTML;
  out.during = {
    drawingHint: during.indexOf("Drawing:") >= 0,
    cancelPresent: during.indexOf('id="zonecancelpending"') >= 0,
    removePresent: during.indexOf('id="zoneremove"') >= 0,
  };
  // Escape: Cancel the pending mark. The saved zone must
  // survive exactly, and the section must return to its
  // normal state (no Drawing hint, Remove back).
  const before = JSON.stringify(zonesList);
  cancelPending();
  const after = els.zones.innerHTML;
  out.after = {
    pendingGone: zonesPending === null,
    zonesKept: JSON.stringify(zonesList) === before,
    drawingHint: after.indexOf("Drawing:") >= 0,
    removePresent: after.indexOf('id="zoneremove"') >= 0,
  };
  console.log(JSON.stringify(out));
})();
"""


@unittest.skipUnless(shutil.which("node"), "node not available")
class ExactStatePendingDrawTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        src = _src()
        fns = "\n".join([
            _extract(src, "function esc(s)", "function fmtTime"),
            _extract(src, "function fmtTime", "// Live-stream retry"),
            _extract(src, "function normRect", "// Ask spot:"),
            _extract(src, "const ZONE_CLASSICS", "function renderZones"),
        ])
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "driver.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(PENDING_DRIVER % fns)
            out = subprocess.run(["node", path],
                                 capture_output=True, text=True,
                                 timeout=60)
        assert out.returncode == 0, out.stderr
        cls.res = json.loads(out.stdout)

    def test_pending_draw_for_same_classic_is_consistent(self):
        # While the mark is pending: the Drawing hint + its
        # Cancel are on show, and Remove is suppressed (the
        # pending draw owns the section, nothing half-shown).
        self.assertTrue(self.res["during"]["drawingHint"])
        self.assertTrue(self.res["during"]["cancelPresent"])
        self.assertFalse(self.res["during"]["removePresent"])

    def test_cancel_escapes_without_losing_the_saved_zone(self):
        self.assertTrue(self.res["after"]["pendingGone"])
        self.assertTrue(self.res["after"]["zonesKept"])
        self.assertFalse(self.res["after"]["drawingHint"])
        self.assertTrue(self.res["after"]["removePresent"])


if __name__ == "__main__":
    unittest.main()
