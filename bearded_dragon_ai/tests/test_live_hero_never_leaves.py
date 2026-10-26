"""Live hero never leaves the page (v1.12.16 live fix).

The 1.12.13 owner video: hero on "Latest frame" stills at 5.0s,
hero GONE (collapsed, page jumps up) at 5.5s, hero back on stills
at 6.0s. Root cause in code, not inference: every transition
removed the current picture BEFORE the next picture decoded, and
.hero had no reserved height — its height was only its img's
height. A swap therefore collapsed the hero for exactly the new
picture's load time. This test drives the SHIPPED setHero (extracted
verbatim from _PAGE_HTML, not a copy) in node with a stub DOM and
asserts, for every transition:

- stills -> live: the still stays visible while the MJPEG img warms
  hidden; it is promoted only once naturalWidth > 0.
- live ended -> warm replacement: the old live img stays visible
  until the replacement decodes, and the promoted stream is NOT
  born ended (no immediate second warm-up — the 1.12.13 bug).
- live -> stills: the live img stays visible while the still warms;
  the still is promoted only on load.
- failed still: the old picture stays; no broken img is promoted.
- MJPEG parser: mjpegExtractFrames recovers JPEGs from a raw
  multipart body (the body Ingress still passes, even though it
  strips the boundary header), and a failed <img> MJPEG attempt
  is rescued by the parser with chip still LIVE — live video,
  not scan-rate stills, and not the snaps gallery.
- hero CSS reserves height (.hero min-height), so even a
  0-height img cannot collapse the page to zero.

Static half pins the wiring in the shipped script; the node half
proves the behaviour. If node is absent the node cases skip, the
static cases still run.
"""

import json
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


def _hero_excerpt(script):
    start = script.index("const LIVE_RETRY_MS")
    end = script.index("// Show the detection")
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
    this.tagName = "DIV"; this._handlers = {};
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
}
const hero = new FakeEl("hero");
const chipcam = new FakeEl("chipcam"); chipcam.textContent = "";
const chipmode = new FakeEl("chipmode"); chipmode.textContent = "";
const noframe = new FakeEl("noframe"); noframe.style.display = "";
const byId = {hero, chipcam, chipmode, noframe};
let mockNow = 1000000;
const RealDate = Date;
RealDate.now = () => mockNow;
let fetchCalls = 0;
let blobN = 0;
// Synthetic multipart body: two JPEGs (SOI..EOI), then an incomplete tail.
const jpg1 = new Uint8Array([0xFF,0xD8,1,2,3,0xFF,0xD9]);
const jpg2 = new Uint8Array([0xFF,0xD8,4,5,0xFF,0xD9]);
const hdr = new TextEncoder().encode("--frame\r\nContent-Type: image/jpeg\r\n\r\n");
const tail = new Uint8Array([0xFF,0xD8,9,9]);
function concatParts(parts){
  let n = 0; parts.forEach(p => n += p.length);
  const out = new Uint8Array(n); let o = 0;
  parts.forEach(p => { out.set(p, o); o += p.length; });
  return out;
}
const bodyBytes = concatParts([hdr, jpg1, hdr, jpg2, tail]);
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
};
sandbox.globalThis = sandbox;
sandbox.$ = id => byId[id] || null;
vm.createContext(sandbox);
vm.runInContext(scriptSrc, sandbox, {filename: "hero.js"});
const setHero = sandbox.setHero;
const imgs = () => hero.querySelectorAll("img");
const visible = () => imgs().filter(i => i.style.visibility !== "hidden");
function status(live, frameAt){
  return {live, live_source: "rtsp", live_mode: live ? "live" : "none",
          camera_entity: "", has_frame: true, frame_at: frameAt};
}
(async () => {
  // 1. Stills first: no picture at all, so the still is created
  // directly (there is nothing to collapse from); later stills
  // are warmed (see step 4/5).
  setHero(status(false, "t1"));
  check(imgs().length === 1, "stills: one img, hero never empty");
  check(visible().length === 1 && visible()[0].dataset.kind === "frame",
        "stills: direct frame img when no picture exists");
  let pend = imgs()[0];
  check(chipmode.textContent === "Latest frame", "stills: chip is Latest frame");
  const still = visible()[0];
  // 2. Stills -> live: still stays while MJPEG warms hidden.
  setHero(status(true, "t1"));
  check(chipmode.textContent.indexOf("LIVE") !== -1, "live: chip is LIVE");
  check(imgs().length === 2, "live warm: still + pending, nothing removed");
  check(visible()[0] === still, "live warm: old still still visible");
  setHero(status(true, "t1"));
  check(visible()[0] === still, "live warm: still survives a second tick undecoded");
  pend = imgs().find(i => i !== still);
  pend.naturalWidth = 640;
  setHero(status(true, "t1"));
  check(imgs().length === 1 && visible()[0] === pend && pend.dataset.kind === "live",
        "live: promoted only once decoded");
  const live = pend;
  // 3. Ended stream -> warm replacement, old stays, promoted stream not born ended.
  mockNow += 5000; // stream lived >2s, so its end is actionable
  live.onload();
  setHero(status(true, "t1"));
  check(imgs().length === 2 && visible()[0] === live,
        "ended: old live stays while replacement warms");
  pend = imgs().find(i => i !== live);
  pend.naturalWidth = 640;
  setHero(status(true, "t1"));
  check(imgs().length === 1 && visible()[0] === pend,
        "ended: replacement promoted on decode");
  setHero(status(true, "t1"));
  check(imgs().length === 1,
        "ended: promoted stream is not born ended (no immediate re-warm)");
  const live2 = visible()[0];
  // 4. Live -> stills: a first non-live tick is a transient gap
  // and must keep the live img; only once the source has stayed
  // dead past LIVE_DEAD_MS does the still warm — and even then
  // the live img stays until the still decodes.
  setHero(status(false, "t2"));
  check(chipmode.textContent === "Latest frame", "fallback: chip is Latest frame");
  check(imgs().length === 1 && visible()[0] === live2,
        "fallback: transient gap keeps the live img");
  mockNow += 91000;
  setHero(status(false, "t2"));
  check(imgs().length === 2 && visible()[0] === live2,
        "fallback: live stays while still warms");
  pend = imgs().find(i => i !== live2);
  pend.naturalWidth = 640; pend.onload();
  check(imgs().length === 1 && visible()[0].dataset.kind === "frame",
        "fallback: still promoted on load, live removed only then");
  const still2 = visible()[0];
  // 5. Failed still: old picture stays, no broken img promoted.
  setHero(status(false, "t3"));
  check(imgs().length === 2 && visible()[0] === still2,
        "failed still: old still stays while new still warms");
  pend = imgs().find(i => i !== still2);
  pend.onerror();
  check(imgs().length === 1 && visible()[0] === still2,
        "failed still: dead pending removed, old picture kept");
  // 6. Parser: raw multipart body -> frames, incomplete tail kept.
  const frames = sandbox.mjpegExtractFrames(bodyBytes, {buf: []});
  check(frames.length === 2, "parser: two complete JPEGs extracted");
  const st = {buf: []};
  const f1 = sandbox.mjpegExtractFrames(bodyBytes, st);
  check(f1.length === 2 && st.buf.length === 4,
        "parser: incomplete tail retained, not lost");
  // 7. Parser rescue: a failed <img> MJPEG attempt becomes live parser video.
  setHero(status(true, "t3"));
  pend = imgs().find(i => i !== still2);
  check(!!pend, "parser rescue: live pending warmed");
  pend.onerror();
  await new Promise(r => setTimeout(r, 200));
  check(fetchCalls >= 1, "parser rescue: live.mjpg fetched and parsed");
  check(imgs().length === 1 && visible()[0].dataset.kind === "live" &&
        visible()[0].src.indexOf("blob:") === 0,
        "parser rescue: parser img promoted as LIVE, not stills");
  check(chipmode.textContent.indexOf("LIVE") !== -1,
        "parser rescue: chip stays LIVE");
  console.log("HERO-OK");
})();
"""


class LiveHeroNeverLeavesCase(unittest.TestCase):
    def test_script_wiring(self):
        script = _page_script()
        self.assertIn("min-height: 200px", _PAGE_HTML)
        for marker in (
            "pinHeroHeight", "promoteHeroImg", "warmHeroImg",
            "mjpegExtractFrames", "runLiveParser", "maybeStartLiveParser",
            "LIVE_MJPEG_PROOF_MS", "liveParserImg",
        ):
            self.assertIn(marker, script)
        # No transition may remove the current picture before a
        # decode check: every remove-all in setHero must go
        # through promoteHeroImg (which is only called on decode).
        hero = _hero_excerpt(script)
        self.assertNotIn('hero.querySelectorAll("img").forEach(i => i.remove());',
                         hero)
        self.assertIn("promoteHeroImg", hero)

    def test_hero_behaviour_in_node(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        script = _hero_excerpt(_page_script())
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        script_path = os.path.join(tmp, "hero.js")
        with open(script_path, "w") as fh:
            fh.write(script)
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w") as fh:
            fh.write(_DRIVER_JS)
        proc = subprocess.run(
            [node, driver_path, script_path],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         "node hero driver failed:\n%s\n%s"
                         % (proc.stdout, proc.stderr))
        self.assertIn("HERO-OK", proc.stdout)
