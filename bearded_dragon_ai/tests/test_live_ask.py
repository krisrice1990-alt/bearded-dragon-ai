"""v1.12.21: live AI ask in Teach — no standalone draw button.

Owner question, 2026-10-26 00:00 NDT, Teach tab: "Where the touch
and out line for live" — the Teach live card showed a live picture
but, with Waiting to ask: 0, there was no draw button anywhere,
because drawing was only reached via the ask spot, and the ask spot
only showed a live target when the detector was unsure
(live_candidate + uncertain band).

Fix, scoped to the ask spot only (no standalone button added):
- liveTarget now also returns a threshold-passing bearded_dragon
  detection live, with sure=True — the ask says "the AI thinks
  this is the pet — is that right?" — as well as the old unsure
  candidate. A heating_lamp detection alone never asks "Is this
  the pet?".
- One ask per live moment: answering a live ask suppresses it
  until the live view stops showing the pet, so a continuing
  presence never re-asks every 3s tick.
- Draw stays inside the ask: "He's there — draw the box" freezes
  liveframe.jpg and files a boxed lesson with its freeze id.
- Uncertain-still and snapshot ask flows are untouched.

This test drives the SHIPPED liveTarget/askTarget/renderAsk/
answerAsk/startDraw (extracted from _PAGE_HTML, not a copy) in
node with a browser-like stub DOM.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from webui import _PAGE_HTML  # noqa: E402


def _page_script():
    m = re.search(r"<script>(.*?)</script>", _PAGE_HTML, re.DOTALL)
    assert m, "panel script not found in _PAGE_HTML"
    # v1.12.56: the server substitutes the pet-name tokens at
    # serve time (webui do_GET); model that here with the
    # blank-pet_name generic phrases.
    script = m.group(1).replace("__PET_NAME_CAP__", "Your pet")
    return script.replace("__PET_NAME__", "your pet")


def _excerpt(script):
    helpers_start = script.index("function esc(s)")
    helpers_end = script.index("function snapCaption")
    helpers = script[helpers_start:helpers_end]
    # snapCaption body ends at the next blank-line + comment? Take
    # through the closing brace of snapCaption by finding its end:
    # snapCaption is short; slice to the ask section instead and
    # append a minimal snapCaption (renderAsk only uses it for
    # snapshot meta, which this driver does not exercise for
    # snapshots except as a string — keep the real one if found).
    snap_start = script.index("function snapCaption")
    snap_end = script.index("\n}\n", snap_start) + 3
    snap = script[snap_start:snap_end]
    ask_start = script.index("let focusedAsk")
    ask_end = script.index("// Teach list", ask_start)
    ask = script[ask_start:ask_end]
    draw_start = script.index("async function startDraw")
    draw_end = script.index("async function answerAsk", draw_start)
    draw = script[draw_start:draw_end]
    ans_start = script.index("async function answerAsk")
    ans_end = script.index("// Zones drawer", ans_start)
    ans = script[ans_start:ans_end]
    paint_start = script.index("function paintDetections(")
    paint_end = script.index("\n}\n", paint_start) + 3
    paint = script[script.index("function detName("):paint_end]
    return helpers + "\n" + paint + "\n" + snap + "\n" + ask + "\n" + draw + "\n" + ans


_DRIVER_JS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const scriptSrc = fs.readFileSync(process.argv[2], "utf8");
function check(cond, label){
  if (!cond){ console.error("FAIL: " + label); process.exit(1); }
  console.log("ok: " + label);
}
class FakeEl {
  constructor(id){
    this.id = id || ""; this.children = []; this.style = {};
    this.dataset = {}; this.naturalWidth = 640; this.src = "";
    this.offsetHeight = 360; this.parentElement = null;
    this.tagName = "DIV"; this._html = ""; this._text = "";
    this.disabled = false; this._listeners = {};
  }
  addEventListener(t, fn){ (this._listeners[t] = this._listeners[t] || []).push(fn); }
  click(){ (this._listeners["click"] || []).forEach(fn => fn({preventDefault: () => {}})); }
  fire(t, ev){ (this._listeners[t] || []).forEach(fn => fn(ev)); }
  appendChild(c){ this.children.push(c); c.parentElement = this; return c; }
  remove(){
    if (this.parentElement){
      const i = this.parentElement.children.indexOf(this);
      if (i !== -1) this.parentElement.children.splice(i, 1);
    }
    this.parentElement = null;
  }
  getBoundingClientRect(){ return {left: 0, top: 0, width: 640, height: 480}; }
  setPointerCapture(){}
  querySelector(sel){
    if (sel.startsWith("#")){
      const id = sel.slice(1);
      const walk = (el) => {
        for (const c of el.children){ if (c.id === id) return c; const r = walk(c); if (r) return r; }
        return null;
      };
      return walk(this);
    }
    if (sel === ".askcounts") return this._askcounts || null;
    return null;
  }
  get innerHTML(){ return this._html; }
  set innerHTML(v){
    this._html = String(v); this._text = String(v).replace(/<[^>]*>/g, "");
    this.children = [];
    const re = /id="([^"]+)"/g; let m;
    while ((m = re.exec(String(v))) !== null){
      const el = new FakeEl(m[1]); el.tagName = "DIV"; this.appendChild(el); byId[m[1]] = el;
    }
    const ac = new FakeEl(""); ac.tagName = "DIV"; this.appendChild(ac); this._askcounts = ac;
    if (String(v).indexOf("drawwrap") !== -1){
      const w = byId["drawwrap"]; if (w) w.tagName = "DIV";
    }
  }
  get textContent(){ return this._text; }
  set textContent(v){ this._text = String(v); this._html = String(v); }
}
const askspot = new FakeEl("askspot");
const byId = {askspot};
let answerCalls = [];
let liveframeCalls = 0;
const sandbox = {
  console,
  document: {
    getElementById: id => byId[id] || null,
    createElement: tag => { const e = new FakeEl(""); e.tagName = String(tag).toUpperCase(); return e; },
    querySelector: () => null,
    querySelectorAll: () => [],
  },
  fetch: async (url, opts) => {
    if (String(url).indexOf("liveframe.jpg") !== -1){
      liveframeCalls++;
      return { ok: true, headers: { get: (h) => h === "X-Freeze-Id" ? "freeze-1" : null },
               blob: async () => ({}) };
    }
    if (String(url) === "answer"){
      let body = "";
      if (opts && opts.body && typeof opts.body.toString === "function") body = opts.body.toString();
      else if (opts && opts.body) body = String(opts.body);
      answerCalls.push(body);
      return { ok: true, json: async () => ({ok: true, message: "Saved."}) };
    }
    return { ok: true, json: async () => ({}) };
  },
  URL: { createObjectURL: () => "blob:liveframe", revokeObjectURL: () => {} },
  Blob: class { constructor(parts){ this.parts = parts; } },
  URLSearchParams,
  tick: () => {},
  setTimeout, clearTimeout,
};
sandbox.globalThis = sandbox;
sandbox.$ = id => byId[id] || null;
sandbox.FORM_TOKEN = "tok";
sandbox.askKey = "";
vm.createContext(sandbox);
vm.runInContext(scriptSrc, sandbox, {filename: "liveask.js"});
const wait = ms => new Promise(r => setTimeout(r, ms));
const base = (over) => Object.assign({
  live: true, live_source: "rtsp", live_mode: "live", camera_entity: "",
  has_frame: true, frame_at: "t1", detections: [], live_candidate: null,
  ask: {awaiting: 0, yes: 0, no: 0, boxed: 0, frames: [], next: null},
  ai_status: {ai_on: true},
}, over);
(async () => {
  // 1. Sure live dragon detection -> ask, "is that right?", buttons.
  let s = base({detections: [{label: "bearded_dragon", confidence: 0.9, box: [0.1, 0.1, 0.5, 0.5]}]});
  sandbox.renderAsk(s);
  check(askspot.innerHTML.indexOf("Is this your pet?") !== -1, "live ask: sure dragon shows Is this your pet?");
  check(askspot.innerHTML.indexOf("is that right?") !== -1, "live ask: sure caption asks is that right?");
  check(askspot.innerHTML.indexOf("askdraw") !== -1, "live ask: adjust box button present");
  check(askspot.innerHTML.indexOf("askaccept") !== -1, "live ask: box acceptance button present");
  check(askspot.innerHTML.indexOf("askyes") === -1, "live ask: no unboxed yes button");
  // 2. "Box is good" accepts the detected box immediately. It must
  // file a boxed lesson without reopening the box editor or freezing
  // another live frame.
  byId["askaccept"].click();
  await wait(50);
  check(liveframeCalls === 0, "live ask: box-good does not refreeze liveframe.jpg");
  check(answerCalls.length === 1 && answerCalls[0].indexOf("verdict=boxed") !== -1,
        "live ask: box-good files the detected box as boxed");
  check(askspot.innerHTML.indexOf("Use this box") === -1,
        "live ask: box-good does not reopen the editor");
  vm.runInContext("drawState = null; askKey = '';", sandbox);
  // 3. Detection can be asked about again after leaving the draw flow.
  sandbox.renderAsk(base({detections: [], live_candidate: null}));
  sandbox.renderAsk(s);
  check(askspot.innerHTML.indexOf("Is this your pet?") !== -1, "live ask: ask returns after leaving the draw flow");
  // 4. Start a separate review so the previous image is no longer pinned.
  vm.runInContext("pinnedLiveReview = null; askKey = '';", sandbox);
  // Lamp only -> no the pet ask.
  sandbox.renderAsk(base({detections: [{label: "heating_lamp", confidence: 0.95, box: [0, 0, 1, 1]}]}));
  check(askspot.innerHTML.indexOf("Nothing to ask right now") !== -1, "live ask: lamp alone never asks Is this your pet?");
  // 5. Unsure candidate (old path) still asks, not-sure caption.
  sandbox.renderAsk(base({live_candidate: {label: "bearded_dragon", confidence: 0.3, box: [0, 0, 1, 1], uncertain: true}}));
  check(askspot.innerHTML.indexOf("Is this your pet?") !== -1, "live ask: unsure candidate still asks");
  check(askspot.innerHTML.indexOf("not sure enough") !== -1, "live ask: unsure caption preserved");
  // Leave the live review before exercising the saved queue.
  vm.runInContext("pinnedLiveReview = null; askKey = '';",
                  sandbox);
  // 6. Uncertain still (no live) untouched: img + answers.
  const still = base({live: false, detections: [], live_candidate: null,
    ask: {awaiting: 1, yes: 0, no: 0, boxed: 0, frames: [], next: {filename: "uncertain_1.jpg", timestamp: "2026-10-25T00:00:00", confidence: 0.3}}});
  sandbox.renderAsk(still);
  check(askspot.innerHTML.indexOf("uncertain_1.jpg") !== -1, "live ask: uncertain still ask untouched");
  // 7. Draw path inside the ask: sure live -> draw -> drag -> save boxed with freeze id.
  answerCalls = [];
  sandbox.renderAsk(s);
  byId["askdraw"].click();
  await wait(50);
  check(liveframeCalls >= 1, "live ask: draw freezes liveframe.jpg");
  check(askspot.innerHTML.indexOf("Draw a box around him") !== -1, "live ask: draw canvas opens from ask");
  const wrap = byId["drawwrap"];
  check(!!wrap, "live ask: drawwrap present");
  wrap.fire("pointerdown", {clientX: 64, clientY: 48, pointerId: 1, preventDefault: () => {}});
  wrap.fire("pointermove", {clientX: 320, clientY: 240, pointerId: 1, preventDefault: () => {}});
  wrap.fire("pointerup", {});
  byId["drawsave"].click();
  await wait(50);
  check(answerCalls.length === 1 && answerCalls[0].indexOf("verdict=boxed") !== -1 && answerCalls[0].indexOf("freeze_id=freeze-1") !== -1, "live ask: boxed draw files freeze id");
  // 8. Resizing a detected rectangle starts from its existing corners;
  // it does not clear it and start a brand-new draw.
  await vm.runInContext('startDraw({kind: "uncertain", filename: "uncertain_1.jpg"}, [0.1, 0.1, 0.5, 0.5])', sandbox);
  byId["drawh0"].fire("pointerdown", {pointerId: 2, preventDefault: () => {}, stopPropagation: () => {}});
  byId["drawwrap"].fire("pointermove", {clientX: 128, clientY: 96, pointerId: 2});
  byId["drawwrap"].fire("pointerup", {});
  const resized = JSON.parse(vm.runInContext("JSON.stringify(normRect(drawState.box))", sandbox));
  check(JSON.stringify(resized) === JSON.stringify([0.2, 0.2, 0.5, 0.5]),
        "live ask: dragging a corner keeps the existing box and opposite corner");
  console.log("LIVEASK-OK");
})().catch(e => { console.error("DRIVER-ERROR", e && e.stack || e); process.exit(1); });
"""


class LiveAskCase(unittest.TestCase):
    def test_script_markers(self):
        script = _page_script()
        self.assertIn("liveAskSuppressed", script)
        self.assertIn("the AI thinks this is your pet", script)
        self.assertIn("box is good", script)
        self.assertNotIn('id="askyes"', script)
        # No standalone draw button: the Teach live card must not
        # gain a second draw entry point outside the ask.
        self.assertNotIn("livedrawbtn", script)
        self.assertNotIn("Draw a box on the live view", script)
        # Still ask: uncertain stills and snapshots keep their paths.
        self.assertIn('kind: "uncertain"', script)
        self.assertIn('kind: "snapshot"', script)

    def test_live_ask_in_node(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        script = _excerpt(_page_script())
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        script_path = os.path.join(tmp, "liveask.js")
        with open(script_path, "w") as fh:
            fh.write(script)
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w") as fh:
            fh.write(_DRIVER_JS)
        proc = subprocess.run(
            [node, driver_path, script_path],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         "node live-ask driver failed:\n%s\n%s"
                         % (proc.stdout, proc.stderr))
        self.assertIn("LIVEASK-OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
