"""Cage-object flash (owner video 2026-10-26 ~03:33 NDT): Zones -> Cage
objects, picture flashed in/out and the page jumped every ~3s tick,
and it stopped when the saved objects were removed.

Root cause pinned here: renderCageObjects() keyed its rebuild on
JSON.stringify(cage_objects), and public_view() includes last_checked,
which check_all() stamps on EVERY scan even when the status is
unchanged. So the key changed on every tick, host.innerHTML was
rebuilt wholesale, the cagewrap img was destroyed/recreated with a
fresh frame.jpg?t= timestamp, and the name input was recreated
losing focus/cursor.

The fix: a stable key on displayed fields only (never last_checked
or status_at), and a once-built section split into persistent
containers, so a list/status change updates only the list text in
place and never recreates the picture or the input.

These tests execute the SHIPPED renderCageObjects code extracted
from _PAGE_HTML (not a copy), against a small DOM stub that
faithfully implements innerHTML recreation: assigning
host.innerHTML replaces every element inside it (as a real browser
does), while assigning a list container's innerHTML replaces only
that container's children.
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
const start = script.indexOf("function cageStableKey");
const end = script.indexOf("// Cage POST helper", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
// ---- minimal DOM stub with real innerHTML recreation semantics ----
let hostRebuilds = 0;
let registry = {};
function makeEl(id) {
  const el = {id: id, dataset: {}, style: {}, value: "", _html: "",
    listeners: {},
    addEventListener: function(t, f) { this.listeners[t] = f; },
    querySelector: function(sel) { return sel === "img" ? this.img : null; },
    querySelectorAll: function() { return []; }};
  if (id === "cagewrap") el.img = {complete: true, naturalWidth: 640, src: "frame.jpg?t=1"};
  Object.defineProperty(el, "innerHTML", {
    get: function() { return this._html; },
    set: function(v) {
      this._html = v;
      if (this.id === "cageobjects") {
        hostRebuilds++;
        const re = /id="([^"]+)"/g; let m;
        while ((m = re.exec(v)) !== null) registry[m[1]] = makeEl(m[1]);
      }
    }});
  return el;
}
registry["cageobjects"] = makeEl("cageobjects");
global.$ = (id) => registry[id] || null;
global.document = {activeElement: null, querySelectorAll: () => []};
global.esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;");
global.cageStatusText = (o) => o.status === "in_place" ? "In place"
  : o.status === "moved" ? "Moved"
  : o.status === "not_seen" ? "Not seen" : "No baseline yet";
global.cageStatusClass = (o) => o.status === "in_place" ? "ok"
  : o.status === "moved" ? "warn"
  : o.status === "not_seen" ? "err" : "";
global.wrapFrac = () => [0.2, 0.2];
global.normRect = (r) => r;
global.saveCageObject = async () => {};
global.tick = () => {};
let cageKey = "", cageDraft = null, cageDragging = false, cageNameDraft = "";
let zonesPending = null;
let FORM_TOKEN = "t";
function obj(status, last, moved) {
  return {id: "stick", name: "Stick", box: [0.2, 0.2, 0.4, 0.4],
    status: status, status_at: "2026-10-26T03:33:00", last_checked: last,
    moved_to: moved || null, has_baseline: true};
}
eval(code);
const host = $("cageobjects");
let first = {cage_objects: [obj("in_place", "2026-10-26T03:33:00", null)],
  object_suggestions: []};
renderCageObjects(first);
const img1 = $("cagewrap").querySelector("img");
const input1 = $("cagename");
const list1 = $("cagelist").innerHTML;
let second;
if (scenario === "lastchecked-only") {
  // ONLY the timestamps move; everything displayed is identical.
  second = {cage_objects: [obj("in_place", "2026-10-26T03:33:03", null)],
    object_suggestions: []};
  second.cage_objects[0].status_at = "2026-10-26T03:33:03";
} else if (scenario === "status-flip") {
  second = {cage_objects: [obj("moved", "2026-10-26T03:33:03", [0.5, 0.5, 0.7, 0.7])],
    object_suggestions: []};
} else if (scenario === "typing-survives") {
  input1.value = "MyStick"; cageNameDraft = "MyStick";
  document.activeElement = input1;
  second = {cage_objects: [obj("in_place", "2026-10-26T03:33:03", null)],
    object_suggestions: []};
} else { throw new Error("unknown scenario " + scenario); }
renderCageObjects(second);
console.log(JSON.stringify({
  hostRebuilds: hostRebuilds,
  imgSame: $("cagewrap").querySelector("img") === img1,
  inputSame: $("cagename") === input1,
  listBefore: list1,
  listAfter: $("cagelist").innerHTML,
  inputValue: $("cagename").value,
  activeIsInput: document.activeElement === input1}));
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


class CageFlashFixTests(unittest.TestCase):
    def test_lastchecked_only_change_does_not_rebuild(self):
        r = _run("lastchecked-only")
        self.assertEqual(r["hostRebuilds"], 1,
                         "second render rebuilt the host on a timestamp-only change")
        self.assertTrue(r["imgSame"], "cage picture node was recreated")
        self.assertTrue(r["inputSame"], "name input node was recreated")
        self.assertEqual(r["listBefore"], r["listAfter"])

    def test_status_flip_updates_text_without_recreating_picture_or_input(self):
        r = _run("status-flip")
        self.assertEqual(r["hostRebuilds"], 1,
                         "status flip rebuilt the whole host")
        self.assertTrue(r["imgSame"], "cage picture node was recreated on status flip")
        self.assertTrue(r["inputSame"], "name input node was recreated on status flip")
        self.assertIn("In place", r["listBefore"])
        self.assertIn("Moved", r["listAfter"])

    def test_typing_survives_a_tick(self):
        r = _run("typing-survives")
        self.assertTrue(r["inputSame"], "name input node was recreated while typing")
        self.assertEqual(r["inputValue"], "MyStick")
        self.assertTrue(r["activeIsInput"], "input lost focus on a tick")
        self.assertTrue(r["imgSame"])
