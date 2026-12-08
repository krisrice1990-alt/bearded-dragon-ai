"""v1.12.24: Teach live card in HTTP-JPEG mode.

Owner evidence, 2026-10-26 12:51 NDT, Teach tab: "Live view
isn't available right now" while Camera OK was green and
detection was reading HTTP-JPEG frames fine.

Root cause: in HTTP-JPEG mode there is no live source object
(live_source None, live=False, live_mode="none") because
http_jpeg polls single frames and holds no stream. The main
Live hero was adapted in 1.12.18 to show the latest polled
frame.jpg labelled by frame time, but the Teach card was not:
renderTeachLive mapped live_mode="none" to "nolive", which
renders exactly that message. liveTarget also required
s.live, so the 1.12.21 live AI ask never fired in HTTP-JPEG
mode either, and freeze_live_frame returned None (no live
source), so even a live draw would have failed.

Fix, scoped to HTTP-JPEG mode only:
- Teach card shows the latest polled frame.jpg, refreshed on
  the tick, labelled "Latest frame — HTTP-JPEG, <time>",
  with frame-paired boxes (stream=false). Never "LIVE",
  never live.mjpg, never "Live through RTSP stream".
- No frame yet in HTTP-JPEG mode: "No frame yet — HTTP-JPEG
  polling", no broken image, and it rebuilds to the frame
  automatically on the first good frame.
- Live AI ask fires on a frame-paired threshold-passing
  bearded_dragon detection on the latest HTTP-JPEG frame,
  same one-ask-per-moment suppression, lamp alone never
  asks, unsure path unchanged, ask meta says "In the latest
  HTTP-JPEG frame" (not "live view right now").
- freeze_live_frame falls back to the latest polled frame
  in HTTP-JPEG mode, so the draw freezes exactly the frame
  the ask was about. RTSP/HA modes unchanged.
"""

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from webui import PanelState, _PAGE_HTML  # noqa: E402


def _page_script():
    m = re.search(r"<script>(.*?)</script>", _PAGE_HTML, re.DOTALL)
    assert m, "panel script not found in _PAGE_HTML"
    # v1.12.56: the server substitutes the pet-name tokens at
    # serve time (webui do_GET); model that here with the
    # blank-pet_name generic phrases.
    script = m.group(1).replace("__PET_NAME_CAP__", "Your pet")
    return script.replace("__PET_NAME__", "your pet")


def _excerpt(script):
    helpers = script[script.index("function esc(s)"):script.index("const LIVE_RETRY_MS")]
    body = script[script.index("const LIVE_RETRY_MS"):script.index("// Teach list")]
    return helpers + "\n" + body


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
    this._listeners = {};
  }
  addEventListener(t, fn){ (this._listeners[t] = this._listeners[t] || []).push(fn); }
  click(){ (this._listeners["click"] || []).forEach(fn => fn({preventDefault: () => {}})); }
  appendChild(c){ this.children.push(c); c.parentElement = this; return c; }
  remove(){
    if (this.parentElement){
      const i = this.parentElement.children.indexOf(this);
      if (i !== -1) this.parentElement.children.splice(i, 1);
    }
    this.parentElement = null;
  }
  getBoundingClientRect(){ return {left: 0, top: 0, width: 640, height: 480}; }
  querySelector(sel){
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
  }
  get textContent(){ return this._text; }
  set textContent(v){ this._text = String(v); this._html = String(v); }
}
const hero = new FakeEl("hero");
const chipcam = new FakeEl("chipcam");
const chipmode = new FakeEl("chipmode");
const noframe = new FakeEl("noframe");
const teachlive = new FakeEl("teachlive");
const askspot = new FakeEl("askspot");
const byId = {hero, chipcam, chipmode, noframe, teachlive, askspot};
const sandbox = {
  console,
  document: {
    getElementById: id => byId[id] || null,
    createElement: tag => { const e = new FakeEl(""); e.tagName = String(tag).toUpperCase(); return e; },
    querySelector: () => null,
    querySelectorAll: () => [],
  },
  fetch: async () => ({ ok: true, json: async () => ({}) }),
  URL: { createObjectURL: () => "blob:x", revokeObjectURL: () => {} },
  Blob: class { constructor(parts){ this.parts = parts; } },
  URLSearchParams,
  setTimeout, clearTimeout,
  activeTab: "teach",
};
sandbox.globalThis = sandbox;
sandbox.$ = id => byId[id] || null;
sandbox.askKey = "";
vm.createContext(sandbox);
vm.runInContext(scriptSrc, sandbox, {filename: "teachhttpjpeg.js"});
const base = (over) => Object.assign({
  live: false, live_ok: false, live_source: null, live_mode: "none",
  source_mode: "http_jpeg", camera_entity: "",
  has_frame: true, frame_at: "2026-10-26T00:16:52.182304-02:30",
  detection_frame_at: "2026-10-26T00:16:52.182304-02:30",
  detections: [], live_candidate: null,
  ask: {awaiting: 0, yes: 0, no: 0, boxed: 0, frames: [], next: null},
  ai_status: {ai_on: true},
}, over);
const dragon = {label: "bearded_dragon", confidence: 0.9, box: [0.1, 0.1, 0.5, 0.5]};
// 1. HTTP-JPEG Teach card: frame.jpg, not nolive, not live.mjpg, honest label.
let s = base({});
sandbox.renderTeachLive(s);
check(teachlive.innerHTML.indexOf("teachliveimg") !== -1, "httpjpeg: teach card builds an img");
check(byId["teachliveimg"] && byId["teachliveimg"].src.indexOf("frame.jpg") === 0, "httpjpeg: teach img uses frame.jpg");
check(teachlive.innerHTML.indexOf("live.mjpg") === -1, "httpjpeg: teach card never uses live.mjpg");
check(teachlive.innerHTML.indexOf("Live view isn't available right now") === -1, "httpjpeg: no nolive message with a frame");
check(teachlive.innerHTML.indexOf("Latest frame — HTTP-JPEG") !== -1, "httpjpeg: hint labels latest frame HTTP-JPEG");
check(teachlive.innerHTML.indexOf("Live through RTSP") === -1, "httpjpeg: never claims RTSP live");
// 2. No frame yet: honest polling state, no broken image; recovery on first frame.
sandbox.renderTeachLive(base({has_frame: false, frame_at: null, detection_frame_at: null}));
check(teachlive.innerHTML.indexOf("No frame yet — HTTP-JPEG polling") !== -1, "httpjpeg: no-frame state is honest polling text");
check(teachlive.innerHTML.indexOf("teachliveimg") === -1, "httpjpeg: no-frame state has no broken img");
sandbox.renderTeachLive(s);
check(byId["teachliveimg"] && byId["teachliveimg"].src.indexOf("frame.jpg") === 0, "httpjpeg: card recovers to frame on first good frame");
// 3. Live ask fires on HTTP-JPEG dragon detection; meta is honest; lamp alone never asks.
sandbox.renderAsk(base({detections: [dragon]}));
check(askspot.innerHTML.indexOf("Is this your pet?") !== -1, "httpjpeg: live ask fires on polled dragon detection");
check(askspot.innerHTML.indexOf("Still picture from the latest HTTP-JPEG check") !== -1, "httpjpeg: ask is a still review picture, not live view");
check(askspot.innerHTML.indexOf("is that right?") !== -1, "httpjpeg: sure ask caption preserved");
// Ending the review unlocks the next detector result.  While it is active,
// a lamp-only pass must not erase the owner's still picture.
sandbox.pinnedLiveReview = null;
sandbox.askKey = "";
sandbox.renderAsk(base({detections: [{label: "heating_lamp", confidence: 0.95, box: [0, 0, 1, 1]}]}));
check(askspot.innerHTML.indexOf("Nothing to ask right now") !== -1, "httpjpeg: lamp alone never asks");
// 4. Stale detection frame (detection not from shown frame) does not ask.
sandbox.renderAsk(base({detections: [dragon], detection_frame_at: "2026-10-26T00:16:50.000000-02:30"}));
check(askspot.innerHTML.indexOf("Nothing to ask right now") !== -1, "httpjpeg: stale-frame detection does not ask");
// 5. RTSP Teach unchanged: live.mjpg, RTSP hint, ask still fires.
const rtsp = base({live: true, live_ok: true, live_source: "rtsp", live_mode: "live", source_mode: "direct_rtsp", detections: [dragon]});
sandbox.renderTeachLive(rtsp);
check(teachlive.innerHTML.indexOf("live.mjpg") !== -1, "rtsp: teach card still uses live.mjpg");
check(teachlive.innerHTML.indexOf("Live through RTSP") !== -1, "rtsp: teach hint still Live through RTSP");
sandbox.renderAsk(rtsp);
check(askspot.innerHTML.indexOf("Is this your pet?") !== -1, "rtsp: live ask still fires");
check(askspot.innerHTML.indexOf("Still picture from the latest camera check") !== -1, "rtsp: ask is a still review picture");
// 6. HA Teach unchanged in mode terms: live.mjpg, HA hint.
const ha = base({live: true, live_ok: true, live_source: "ha", live_mode: "live", source_mode: "home_assistant_camera"});
sandbox.renderTeachLive(ha);
check(teachlive.innerHTML.indexOf("live.mjpg") !== -1, "ha: teach card still uses live.mjpg");
check(teachlive.innerHTML.indexOf("Live through Home Assistant camera") !== -1, "ha: teach hint still HA camera");
console.log("TEACHHTTPJPEG-OK");
"""


class TeachHttpJpegCase(unittest.TestCase):
    def test_script_markers(self):
        script = _page_script()
        self.assertIn("Latest frame — HTTP-JPEG", script)
        self.assertIn("No frame yet — HTTP-JPEG polling", script)
        self.assertIn("Still picture from the latest HTTP-JPEG check", script)
        self.assertIn("hasLiveMoment", script)
        # No live.mjpg in the httpjpeg branch: the only live.mjpg
        # in renderTeachLive is the live-mode skeleton.
        teach = script[script.index("function renderTeachLive"):]
        teach = teach[:teach.index("function liveTarget")]
        self.assertEqual(teach.count('src="live.mjpg"'), 1)

    def test_freeze_falls_back_to_polled_frame(self):
        st = PanelState("camera.terrarium", "model", "/tmp", "", settings={"source_mode": "http_jpeg"})
        # No live source attached: freeze must use the polled frame.
        st.update(frame=b"\xff\xd8fake-jpeg\xff\xd9",
                  frame_at="2026-10-26T00:16:52")
        data, freeze_id = st.freeze_live_frame()
        self.assertEqual(data, b"\xff\xd8fake-jpeg\xff\xd9")
        self.assertGreater(freeze_id, 0)
        # No frame at all: still no faked picture.
        st2 = PanelState("camera.terrarium", "model", "/tmp", "", settings={"source_mode": "http_jpeg"})
        data2, fid2 = st2.freeze_live_frame()
        self.assertIsNone(data2)
        self.assertEqual(fid2, 0)

    def test_teach_http_jpeg_in_node(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        script = _excerpt(_page_script())
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        script_path = os.path.join(tmp, "teachhttpjpeg.js")
        with open(script_path, "w") as fh:
            fh.write(script)
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w") as fh:
            fh.write(_DRIVER_JS)
        proc = subprocess.run(
            [node, driver_path, script_path],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         "node teach-http-jpeg driver failed:\n%s\n%s"
                         % (proc.stdout, proc.stderr))
        self.assertIn("TEACHHTTPJPEG-OK", proc.stdout)


if __name__ == "__main__":
    unittest.main()
