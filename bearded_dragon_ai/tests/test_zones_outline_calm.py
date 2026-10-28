"""Zones outlines flicking while drawing (owner recording
2026-10-27 ~22:43 NDT, on the steady-picture build): the photo
sat still, but the Basking outline kept jumping — dashed draft,
solid at a new spot, solid at another — and the red note "That
rectangle is too small — drag a bigger one." was on screen the
whole time, including right after large zones landed.

Frame measurement of that recording (amber-rect bounds per
frame) showed the "revert to the saved rect" was actually a new
drag landing NEAR it (right edge 0.84 of picture width vs the
saved 1.00) — the moving solids are the owner's own drags
committing, which is the editor working as designed (any drag
on the picture redraws the selected zone; the wrap has
touch-action: none, so a drag there cannot be a stolen scroll
gesture). Two things in it were genuinely wrong, pinned here:

1. The "too small" note is set by a rejected draglet and NEVER
   cleared — commitDrawn and buildZones never touch
   #zonesmsg — so it contradicted the screen for the rest of
   the session. Fix: starting a new draw and committing a
   draw both clear the message.
2. The wrap had NO pointercancel handler: an interrupted
   drag (system gesture, second finger, a rebuild removing
   the wrap mid-drag) stranded zonesDragging=true (which
   also freezes the tick's zones refresh forever) and left
   the draft rectangle painted as a phantom. Fix: a
   pointercancel abandons the drag — no commit, no state
   change, repaint without the draft.

Also pinned as fences (already true, must stay true): a
rejected drag changes no zone state, and no status tick can
revert an unsaved committed edit.

The tests execute the SHIPPED zones code extracted from
_PAGE_HTML against a DOM stub with real innerHTML recreation
semantics, firing the wrap's actual pointer handlers (the
same extraction style as test_zones_steady_picture.py).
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
let zonesRebuilds = 0;
let registry = {};
function makeEl(id) {
  const el = {id: id, dataset: {}, style: {}, value: "", _html: "",
    hidden: false, disabled: false, textContent: "", className: "",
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
        const im = /<img[^>]*>/.exec(v);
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
registry["zonesmsg"] = makeEl("zonesmsg");
global.$ = (id) => registry[id] || null;
global.document = {activeElement: null, querySelectorAll: () => []};
global.esc = (s) => String(s).replace(/&/g, "&amp;")
  .replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
global.fmtTime = () => "10:04 pm";
global.snapCaption = (n) => n;
global.normRect = (r) => [Math.min(r[0], r[2]), Math.min(r[1], r[3]),
  Math.max(r[0], r[2]), Math.max(r[1], r[3])];
global.wrapFrac = (wrap, ev) => ev.frac;
global.saveZones = async () => {};
eval(code);
const SAVED = [{id: "basking", name: "Basking", classic: "basking",
  shape: "rect", points: [[0.63, 0.04], [0.97, 0.36]]}];
function status(snap) {
  return {zones_canvas: {source: "snapshot", snapshot: snap,
    frame_at: null, live_available: false},
    zones: SAVED, cage_objects: []};
}
function ev(frac) {
  return {frac: frac, pointerId: 1, preventDefault: function(){}};
}
function fire(type, frac) {
  const w = $("zonewrap");
  const fn = w && w.listeners[type];
  if (fn) fn(ev(frac));
  return !!fn;
}
let out = {};
if (scenario === "stale-warning") {
  renderZones(status("a.jpg"));
  fire("pointerdown", [0.5, 0.5]);
  fire("pointerup", [0.5, 0.5]);  // rejected draglet
  const afterReject = $("zonesmsg").textContent;
  fire("pointerdown", [0.3, 0.3]);  // a real redraw starts
  const atDrawStart = $("zonesmsg").textContent;
  fire("pointermove", [0.6, 0.7]);
  fire("pointerup", [0.6, 0.7]);
  paintZones();
  const svg = $("zonesvg").innerHTML;
  out = {afterReject: afterReject, atDrawStart: atDrawStart,
    afterCommit: $("zonesmsg").textContent,
    committed: svg.indexOf("60,70") >= 0 || svg.indexOf("60.0,70") >= 0};
} else if (scenario === "pointercancel") {
  renderZones(status("a.jpg"));
  fire("pointerdown", [0.2, 0.2]);
  fire("pointermove", [0.5, 0.5]);
  const draftShown = $("zonesvg").innerHTML.indexOf("#ffffff") >= 0;
  const w = $("zonewrap");
  const hasCancel = !!(w && w.listeners["pointercancel"]);
  if (hasCancel) w.listeners["pointercancel"](ev([0.5, 0.5]));
  const draftAfter = $("zonesvg").innerHTML.indexOf("#ffffff") >= 0;
  const before = zonesRebuilds;
  renderZones(status("b.jpg"));  // a tick must not stay frozen
  out = {draftShown: draftShown, hasCancel: hasCancel,
    draftAfter: draftAfter,
    tickRebuilt: zonesRebuilds > before};
} else if (scenario === "tick-cannot-revert") {
  renderZones(status("a.jpg"));
  fire("pointerdown", [0.3, 0.3]);
  fire("pointermove", [0.6, 0.7]);
  fire("pointerup", [0.6, 0.7]);  // unsaved committed edit
  renderZones(status("b.jpg"));  // tick: changed key, server = saved
  paintZones();
  const svg = $("zonesvg").innerHTML;
  out = {stillCommitted: svg.indexOf("60,70") >= 0,
    backToSaved: svg.indexOf("97,36") >= 0 || svg.indexOf("97.0,36") >= 0};
} else if (scenario === "rejected-changes-nothing") {
  renderZones(status("a.jpg"));
  fire("pointerdown", [0.5, 0.5]);
  fire("pointerup", [0.5, 0.5]);
  paintZones();
  const svg = $("zonesvg").innerHTML;
  const before = zonesRebuilds;
  renderZones(status("b.jpg"));
  out = {savedKept: svg.indexOf("97,36") >= 0,
    noteShown: $("zonesmsg").textContent.indexOf("too small") >= 0,
    tickRebuilt: zonesRebuilds > before};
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


class ZonesOutlineCalmTests(unittest.TestCase):
    def test_successful_draw_clears_the_stale_too_small_note(self):
        r = _run("stale-warning")
        self.assertIn("too small", r["afterReject"],
                      "the fresh rejection must still warn")
        self.assertEqual(r["atDrawStart"], "",
                         "starting a new draw must retire the old warning")
        self.assertTrue(r["committed"], "the redraw must land")
        self.assertEqual(r["afterCommit"], "",
                         "the warning must not outlive a successful draw")

    def test_pointercancel_abandons_the_drag(self):
        r = _run("pointercancel")
        self.assertTrue(r["draftShown"], "setup: a draft must be visible")
        self.assertTrue(r["hasCancel"],
                        "the wrap must handle pointercancel")
        self.assertFalse(r["draftAfter"],
                         "a cancelled drag must not leave a phantom draft")
        self.assertTrue(r["tickRebuilt"],
                        "a cancelled drag must not freeze the tick refresh")

    def test_tick_cannot_revert_an_unsaved_edit(self):
        r = _run("tick-cannot-revert")
        self.assertTrue(r["stillCommitted"])
        self.assertFalse(r["backToSaved"])

    def test_rejected_drag_changes_nothing(self):
        r = _run("rejected-changes-nothing")
        self.assertTrue(r["savedKept"])
        self.assertTrue(r["noteShown"])
        self.assertTrue(r["tickRebuilt"])


if __name__ == "__main__":
    unittest.main()
