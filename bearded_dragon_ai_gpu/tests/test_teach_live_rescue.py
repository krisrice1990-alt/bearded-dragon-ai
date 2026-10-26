"""Teach live card rescue (post-v1.12.16).

Owner evidence, 2026-10-25 22:49 NDT, Teach tab:
- first screenshot: Teach card "Live camera view" with a broken-image
  icon, caption "Live through RTSP stream";
- second screenshot, same tab: the card shows a still timestamped
  22:49:10, caption "Snapshots -- the camera's stream didn't answer".
The v1.12.16 hero fix rescued the Live tab (mjpegExtractFrames /
runLiveParser) but explicitly left the Teach card unchanged, and
the Teach card's only <img> error path flipped straight to
snapshots: one failed live.mjpg load through Ingress (boundary
stripped, so the plain <img> never decodes) became a snapshots
card within one tick, even though the stream itself was fine.

This test drives the SHIPPED renderTeachLive + setHero (extracted
verbatim from _PAGE_HTML, not a copy) in node with a browser-like
stub DOM (teachlive innerHTML actually builds its img/overlay/
hint children, unlike the tab driver's string-only stub) and
asserts:

- silent 0-width Teach MJPEG (Ingress, no error fired) past the
  5s proof window starts the Teach parser; the parser delivers
  live-rate blob frames, hint stays Live, never Snapshots;
- a Teach <img> onerror starts the parser, NOT snapshots at once;
- a parser stream that ended, with its last frame stale past
  10s, restarts on the next tick (the frozen-parser bug: the
  v1.12.16 hero early-returned on a parser frame forever, with
  no staleness check -- fixed here for both surfaces);
- a parser failure (fetch not ok) falls back to snapshots, but
  the live picture is kept while the still warms and is only
  replaced once the still decodes -- no broken icon promoted,
  no collapse (livewrap min-height);
- hero: a decoded-then-stalled plain <img> (naturalWidth > 0,
  60s old, no parser frame) starts the parser, which promotes
  only on its first delivered frame.

Slowness, also covered by static markers: the live source is
2 fps by design (rtsp_source fps=2), so "live" here is 2 fps,
never 30 fps; the parser must not make it slower -- it blobs
only the newest frame of a buffered chunk (frames.slice(-1)),
and it runs only on its own tab (activeTab gate), because
render() runs every tab on every 3s tick and an ungated Teach
parser would double the hero parser on the Live tab.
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
    return m.group(1)


def _excerpt(script):
    start = script.index("const LIVE_RETRY_MS")
    end = script.index("// The ask's focused picture")
    return script[start:end]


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
    this.dataset = {}; this.naturalWidth = 0; this.src = "";
    this.offsetHeight = 360; this.parentElement = null;
    this.tagName = "DIV"; this._html = ""; this._text = "";
  }
  appendChild(c){ this.children.push(c); c.parentElement = this; return c; }
  prepend(c){
    const i = this.children.indexOf(c);
    if (i !== -1) this.children.splice(i, 1);
    this.children.unshift(c); c.parentElement = this; return c;
  }
  remove(){
    if (this.parentElement){
      const i = this.parentElement.children.indexOf(this);
      if (i !== -1) this.parentElement.children.splice(i, 1);
    }
    this.parentElement = null;
  }
  querySelector(sel){
    if (sel === "img") return this.children.find(c => c.tagName === "IMG") || null;
    return null;
  }
  querySelectorAll(sel){
    if (sel === "img") return this.children.filter(c => c.tagName === "IMG");
    return [];
  }
  get innerHTML(){ return this._html; }
  set innerHTML(v){
    this._html = String(v);
    this._text = String(v).replace(/<[^>]*>/g, "");
    if (this.id === "teachlive"){
      // Browser-like: rebuild the Teach card's children from
      // the skeleton HTML the script writes.
      this.children = [];
      const imgM = /<img id="teachliveimg"([^>]*)>/.exec(String(v));
      if (imgM){
        const img = new FakeEl("teachliveimg"); img.tagName = "IMG";
        const srcM = /src="([^"]*)"/.exec(imgM[1]);
        if (srcM) img.src = srcM[1];
        const wrap = new FakeEl(""); wrap.tagName = "DIV";
        wrap.appendChild(img); this.appendChild(wrap);
        byId["teachliveimg"] = img;
      }
      const ov = new FakeEl("teachoverlay"); this.appendChild(ov);
      byId["teachoverlay"] = ov;
      const cap = new FakeEl("teachdetcaption"); this.appendChild(cap);
      byId["teachdetcaption"] = cap;
    }
  }
  get textContent(){ return this._text; }
  set textContent(v){ this._text = String(v); this._html = String(v); }
}
const hero = new FakeEl("hero");
const chipcam = new FakeEl("chipcam"); chipcam.textContent = "";
const chipmode = new FakeEl("chipmode"); chipmode.textContent = "";
const noframe = new FakeEl("noframe"); noframe.style.display = "";
const teachlive = new FakeEl("teachlive");
const byId = {hero, chipcam, chipmode, noframe, teachlive};
let mockNow = 1000000;
const RealDate = Date;
RealDate.now = () => mockNow;
let fetchCalls = 0;
let fetchMode = "frames";
let blobN = 0;
const jpg1 = new Uint8Array([0xFF,0xD8,1,2,3,0xFF,0xD9]);
const jpg2 = new Uint8Array([0xFF,0xD8,4,5,0xFF,0xD9]);
const hdr = new TextEncoder().encode("--frame\r\nContent-Type: image/jpeg\r\n\r\n");
function concatParts(parts){
  let n = 0; parts.forEach(p => n += p.length);
  const out = new Uint8Array(n); let o = 0;
  parts.forEach(p => { out.set(p, o); o += p.length; });
  return out;
}
const bodyBytes = concatParts([hdr, jpg1, hdr, jpg2]);
const sandbox = {
  console,
  document: {
    getElementById: id => byId[id] || null,
    createElement: tag => { const e = new FakeEl(""); e.tagName = String(tag).toUpperCase(); return e; },
    querySelector: () => null,
    querySelectorAll: () => [],
  },
  Date: RealDate,
  fetch: async () => {
    fetchCalls++;
    if (fetchMode === "fail") return { ok: false, body: null };
    let sent = false;
    return { ok: true, body: { getReader: () => ({ read: async () => {
      if (!sent){ sent = true; return {done: false, value: bodyBytes}; }
      return {done: true, value: undefined};
    }})}};
  },
  URL: { createObjectURL: () => "blob:frame-" + (++blobN), revokeObjectURL: () => {} },
  Blob: class { constructor(parts){ this.parts = parts; } },
  AbortController: class { constructor(){ this.signal = {}; } abort(){} },
  btoa: s => Buffer.from(s, "binary").toString("base64"),
  setTimeout, clearTimeout,
  drawState: null,
  activeTab: "teach",
};
sandbox.globalThis = sandbox;
sandbox.$ = id => byId[id] || null;
vm.createContext(sandbox);
vm.runInContext(scriptSrc, sandbox, {filename: "teach.js"});
const teachImg = () => byId["teachliveimg"] || null;
const liveSt = {live: true, live_ok: true, live_source: "rtsp",
                live_mode: "live", camera_entity: "", has_frame: true,
                frame_at: "t1", detections: []};
const wait = ms => new Promise(r => setTimeout(r, ms));
(async () => {
  // 1. Teach live skeleton, silent 0-width MJPEG (Ingress).
  sandbox.renderTeachLive(liveSt);
  check(teachlive.innerHTML.indexOf("live.mjpg") !== -1,
        "teach: live skeleton uses live.mjpg");
  check(teachImg() && teachImg().naturalWidth === 0,
        "teach: img silent at 0 width (Ingress, no error fired)");
  mockNow += 6000;
  sandbox.renderTeachLive(liveSt);
  await wait(200);
  check(fetchCalls >= 1, "teach: parser started past the 5s proof window");
  check(teachImg().src.indexOf("blob:") === 0,
        "teach: parser delivers live blob frames");
  check(teachlive.innerHTML.indexOf("Live through RTSP") !== -1,
        "teach: hint stays Live, not Snapshots, after parser rescue");
  // 2. A plain <img> error starts the parser, not snapshots.
  const callsBeforeErr = fetchCalls;
  teachImg().onerror();
  await wait(200);
  check(fetchCalls > callsBeforeErr, "teach: onerror starts the parser");
  check(teachlive.innerHTML.indexOf("Snapshots") === -1,
        "teach: onerror does not flip straight to Snapshots");
  check(teachImg().src.indexOf("blob:") === 0,
        "teach: parser frame still showing after onerror");
  // 3. Parser stream ended, frame stale past 10s -> restart.
  mockNow += 11000;
  sandbox.renderTeachLive(liveSt);
  await wait(200);
  check(fetchCalls > callsBeforeErr + 1,
        "teach: stale parser frame restarts the parser");
  // 4. Parser failure -> snapshots, but live kept while still warms.
  fetchMode = "fail";
  teachImg().onerror();
  await wait(200);
  sandbox.renderTeachLive(liveSt);
  check(teachlive.innerHTML.indexOf("live.mjpg") !== -1,
        "teach: live picture kept while snapshots still warms");
  const warmImg = teachlive.children.find(c => c.tagName === "IMG" && c.style.visibility === "hidden");
  check(!!warmImg, "teach: snapshots still warming hidden");
  warmImg.onload();
  sandbox.renderTeachLive(liveSt);
  check(teachlive.innerHTML.indexOf("Snapshots") !== -1,
        "teach: snapshots shown only once the still decoded");
  check(teachImg().src.indexOf("frame.jpg") === 0,
        "teach: snapshots img uses the warmed frame");
  // 5. Hero: decoded-then-stalled plain img, 60s old, no parser
  // frame -> parser starts and promotes only on delivery.
  fetchMode = "frames";
  sandbox.activeTab = "live";
  const heroSt = {live: true, live_source: "rtsp", live_mode: "live",
                  camera_entity: "", has_frame: true, frame_at: "t1"};
  sandbox.setHero(heroSt);
  let himg = hero.querySelector("img");
  check(!!himg && himg.dataset.kind === "live", "hero: live img created");
  himg.naturalWidth = 640;
  mockNow += 61000;
  const callsBeforeHero = fetchCalls;
  sandbox.setHero(heroSt);
  await wait(200);
  check(fetchCalls > callsBeforeHero,
        "hero: stalled decoded img starts the parser after 60s");
  check(hero.querySelector("img").src.indexOf("blob:") === 0,
        "hero: parser promotes live blob over the stalled img");
  // 6. Hero parser-owned surface, frame stale past 10s -> restart.
  const callsBeforeStale = fetchCalls;
  mockNow += 11000;
  sandbox.setHero(heroSt);
  await wait(200);
  check(fetchCalls > callsBeforeStale,
        "hero: stale parser frame restarts the parser");
  check(chipmode.textContent.indexOf("LIVE") !== -1,
        "hero: chip stays LIVE through the parser restart");
  console.log("TEACH-OK");
})().catch(e => { console.error("DRIVER-ERROR", e && e.stack || e); process.exit(1); });
"""


class TeachLiveRescueCase(unittest.TestCase):
    def test_script_wiring(self):
        script = _page_script()
        for marker in (
            "runTeachParser", "maybeStartTeachParser", "teachParserFrameAt",
            "teachSnapWarming", "pinTeachHeight", "mjpegExtractFrames",
            "frames.slice(-1)",
        ):
            self.assertIn(marker, script)
        # Teach draw-the-box is untouched: it still freezes a
        # liveframe.jpg frame with its freeze id for filing.
        self.assertIn('fetch("liveframe.jpg"', script)
        self.assertIn("X-Freeze-Id", script)
        # Teach livewrap cannot collapse to zero.
        style = _PAGE_HTML.split("<style>", 1)[1].split("</style>", 1)[0]
        wrap = style[style.index(".livewrap {"):
                       style.index("}", style.index(".livewrap {"))]
        self.assertIn("min-height: 200px", wrap)
        # No Teach transition may set teachLiveFailed directly
        # from an <img> error any more: only a parser failure
        # may flip the card to snapshots.
        teach = _excerpt(script)
        teach = teach[teach.index("function renderTeachLive"):]
        self.assertNotIn(
            "teachLiveFailed = true; teachLiveFailedAt = Date.now();\n      };",
            teach)

    def test_teach_behaviour_in_node(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        script = _excerpt(_page_script())
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        script_path = os.path.join(tmp, "teach.js")
        with open(script_path, "w") as fh:
            fh.write(script)
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w") as fh:
            fh.write(_DRIVER_JS)
        proc = subprocess.run(
            [node, driver_path, script_path],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         "node teach driver failed:\n%s\n%s"
                         % (proc.stdout, proc.stderr))
        self.assertIn("TEACH-OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
