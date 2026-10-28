"""Zones editor picture blink (owner recording 2026-10-27 ~22:05 NDT):
in the Zones tab the drawing picture + marks kept flashing in and
out while he drew — at one point mid-draw the picture collapsed to
the thin broken-image strip (its alt text) and a drawn Feed rect
vanished.

Root cause pinned here: buildZones() rebuilds the whole #zones
section (innerHTML) on every editor interaction — chip tap, mode
switch, Add, Cancel, Remove — and on any tick whose rebuild key
moved with no work flagged. Every rebuild created a brand-new
<img> whose src (live/manual canvas) was cache-busted with
Date.now(), and every panel response is no-store, so the browser
had to download the picture again from the add-on every time;
the wrap reserves no height, so until the fetch landed the
picture was the alt-text strip, marks and all. Typing a mark
name was not one of the tick's work-in-progress guards either.

The fix: (1) the picture has a stable identity (source +
snapshot name, or the pinned frame's time; a live canvas keeps
the identity of the still first built from it) and the src
cache-buster is that identity, not Date.now(); (2) buildZones
keeps the already-loaded <img> element across a rebuild when
the identity is unchanged (transplant), so a rebuild repaints
marks over the same still with no refetch; (3) renderZones'
work-in-progress guard also covers a half-typed mark name.

These tests execute the SHIPPED zones code extracted from
_PAGE_HTML (not a copy) against a DOM stub with real innerHTML
recreation semantics, mirroring test_cage_flash_fix.py. The
stub's Date.now() advances on every call, so a Date.now()-based
src differs deterministically between two calls.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
const start = script.indexOf("const ZONE_CLASSICS");
const end = script.indexOf("// Cage objects (held feature)", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
// ---- minimal DOM stub with real innerHTML recreation semantics ----
let zonesRebuilds = 0;
let registry = {};
function makeEl(id) {
  const el = {id: id, dataset: {}, style: {}, value: "", _html: "",
    hidden: false, disabled: false, textContent: "",
    classList: {add: function(){}, remove: function(){},
      toggle: function(){}},
    listeners: {},
    addEventListener: function(t, f) { this.listeners[t] = f; },
    querySelector: function(sel) {
      return (this.id === "zonewrap" && sel === "img") ? this._img : null; },
    querySelectorAll: function() { return []; },
    replaceChild: function(n, o) { if (this._img === o) this._img = n; }};
  Object.defineProperty(el, "innerHTML", {
    get: function() { return this._html; },
    set: function(v) {
      this._html = v;
      if (this.id === "zones") {
        zonesRebuilds++;
        const re = /id="([^"]+)"/g; let m;
        while ((m = re.exec(v)) !== null) registry[m[1]] = makeEl(m[1]);
        const im = /<img[^>]*>/ .exec(v);
        if (im && registry["zonewrap"]) {
          const tag = im[0];
          const src = /src="([^"]*)"/.exec(tag);
          const pid = /data-picid="([^"]*)"/.exec(tag);
          registry["zonewrap"]._img = {
            dataset: {picid: pid ? pid[1] : undefined},
            src: src ? src[1] : "",
            complete: true, naturalWidth: 640};
        }
      }
    }});
  return el;
}
registry["zones"] = makeEl("zones");
global.$ = (id) => registry[id] || null;
global.document = {activeElement: null, querySelectorAll: () => []};
global.esc = (s) => String(s).replace(/&/g, "&amp;")
  .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
global.fmtTime = () => "10:04 pm";
global.snapCaption = (n) => n;
global.normRect = (r) => [Math.min(r[0], r[2]), Math.min(r[1], r[3]),
  Math.max(r[0], r[2]), Math.max(r[1], r[3])];
global.saveZones = async () => {};
let dn = 1000000;
Date.now = () => (dn += 1000);
eval(code);
const BASK = [{id: "basking", name: "Basking", classic: "basking",
  shape: "rect", points: [[0.63, 0.04], [0.97, 0.36]]}];
function status(canvas) {
  return {zones_canvas: canvas, zones: BASK, cage_objects: []};
}
const LIVE = {source: "live", snapshot: null,
  frame_at: "2026-10-27T22:04:10", live_available: true};
let out = {};
if (scenario === "src-stability") {
  const m1 = {source: "manual", snapshot: null,
    frame_at: "2026-10-27T22:04:10"};
  const a = zonesPictureSrc(m1), b = zonesPictureSrc(m1);
  const m2 = {source: "manual", snapshot: null,
    frame_at: "2026-10-27T22:15:00"};
  const l1 = {source: "live", snapshot: null,
    frame_at: "2026-10-27T22:04:10"};
  out = {manualSame: a === b, manualAB: a, manualNewDiffers: a !== zonesPictureSrc(m2),
    liveSame: zonesPictureSrc(l1) === zonesPictureSrc(l1),
    snap: zonesPictureSrc({source: "snapshot", snapshot: "a b.jpg"}),
    picid: typeof zonesPictureId === "function"
      ? zonesPictureId(m1) : "missing"};
} else if (scenario === "rebuild-same") {
  renderZones(status(LIVE));
  const img1 = $("zonewrap").querySelector("img");
  const svg1 = $("zonesvg").innerHTML;
  buildZones();  // any editor tap rebuilds the section
  const img2 = $("zonewrap").querySelector("img");
  out = {rebuilds: zonesRebuilds, imgSame: img1 === img2,
    srcSame: img1.src === img2.src,
    svgHasShape: svg1.indexOf("polygon") >= 0 &&
      $("zonesvg").innerHTML.indexOf("polygon") >= 0};
} else if (scenario === "typing-guard") {
  renderZones(status({source: "snapshot", snapshot: "a.jpg",
    frame_at: null, live_available: false}));
  const img1 = $("zonewrap").querySelector("img");
  const inp = $("zonename");
  inp.value = "Roc";
  inp.listeners["input"]();
  renderZones(status({source: "snapshot", snapshot: "b.jpg",
    frame_at: null, live_available: false}));
  const mid = {rebuilds: zonesRebuilds,
    imgSame: $("zonewrap").querySelector("img") === img1};
  const inp2 = $("zonename");
  inp2.value = "";
  inp2.listeners["input"]();
  renderZones(status({source: "snapshot", snapshot: "b.jpg",
    frame_at: null, live_available: false}));
  out = {midRebuilds: mid.rebuilds, midImgSame: mid.imgSame,
    finalRebuilds: zonesRebuilds,
    finalSrc: $("zonewrap").querySelector("img").src};
} else if (scenario === "new-picture") {
  renderZones(status(LIVE));
  const img1 = $("zonewrap").querySelector("img");
  renderZones(status({source: "manual", snapshot: null,
    frame_at: "2026-10-27T22:15:00", live_available: true}));
  const img2 = $("zonewrap").querySelector("img");
  out = {imgSame: img1 === img2, src: img2.src,
    picid: (img2.dataset && img2.dataset.picid) || null};
} else { throw new Error("unknown scenario " + scenario); }
console.log(JSON.stringify(out));
"""


def _run(scenario):
    with tempfile.TemporaryDirectory() as td:
        script_path = os.path.join(td, "panel.js")
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(_script())
        driver_path = os.path.join(td, "driver.js")
        with open(driver_path, "w", encoding="utf-8") as fh:
            fh.write(_DRIVER)
        out = subprocess.run(
            ["node", driver_path, script_path, scenario],
            capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "EXTRACT-FAIL" not in out.stdout
    return json.loads(out.stdout.strip().splitlines()[-1])


class ZonesSteadyPictureTests(unittest.TestCase):
    def test_picture_src_is_stable_for_the_same_picture(self):
        r = _run("src-stability")
        self.assertTrue(r["manualSame"],
                        "same pinned picture minted a new src: " + r["manualAB"])
        self.assertTrue(r["liveSame"])
        self.assertTrue(r["manualNewDiffers"],
                        "a genuinely new pinned frame must get a new src")
        self.assertEqual(r["snap"], "snapshots/a%20b.jpg")
        self.assertEqual(r["picid"], "manual|2026-10-27T22:04:10")

    def test_editor_rebuild_keeps_the_loaded_picture(self):
        r = _run("rebuild-same")
        self.assertEqual(r["rebuilds"], 2)
        self.assertTrue(r["imgSame"],
                        "a rebuild destroyed and recreated the picture element")
        self.assertTrue(r["srcSame"])
        self.assertTrue(r["svgHasShape"],
                        "marks must still repaint over the kept picture")

    def test_typing_a_mark_name_blocks_the_tick_rebuild(self):
        r = _run("typing-guard")
        self.assertEqual(r["midRebuilds"], 1,
                         "tick rebuilt the editor while a name was half-typed")
        self.assertTrue(r["midImgSame"])
        self.assertEqual(r["finalRebuilds"], 2,
                         "once the name is cleared the pending rebuild applies")
        self.assertIn("snapshots/b.jpg", r["finalSrc"])

    def test_a_new_picture_still_loads(self):
        r = _run("new-picture")
        self.assertFalse(r["imgSame"],
                         "a new pinned picture must replace the element")
        self.assertIn("saved-zones-picture.jpg", r["src"])
        self.assertEqual(r["picid"], "manual|2026-10-27T22:15:00")


if __name__ == "__main__":
    unittest.main()
