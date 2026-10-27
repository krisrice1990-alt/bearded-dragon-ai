"""Cage Update picture bug (owner report, live on the legacy test PC, 1.12.36):
owner hit Cage "Update picture", message said "Cage picture
updated", but the picture still did NOT change to the moved-
camera view. Live tab DOES work, so the camera + live stream
are fine — isolated to the cage picture path.

Root cause, 1.12.36 webui.py: the cage tap checked only
api/status has_frame (a scan frame exists, not a new one),
then set img.src = "frame.jpg?t=" + Date.now() and always
printed success. frame.jpg is PanelState._frame, updated only
on a worker scan cycle; liveframe.jpg is the live view's
newest frame at tap time (Live tab uses it). A moved camera
+ a scan frame that has not caught up = old view, success
message. The Zones drawer, by contrast, proves its fresh
picture serves before swapping.

Fix pinned here: cage Update picture tries a fresh live grab
first (probe liveframe.jpg, no-store; only if it serves, swap
to liveframe.jpg and claim success). If no live frame serves,
it falls back to the scan frame ONLY if api/status frame_at
actually changed since the picture on show; otherwise it
says plainly the picture has not changed. It never regresses
a live still back to the scan frame, and it never rebuilds
the cage section, name input, or draft (1.12.33 flash fix):
only the cage <img> src and the message change.
"""
import json
import os
import shutil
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
const start = script.indexOf("let cagePicFrameAt");
const end = script.indexOf("function renderCageObjects", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let msgEl = {className: "", textContent: ""};
let imgEl = {src: "frame.jpg?t=old"};
let fetched = [];
global.$ = (id) => {
  if (id === "cageobjectsmsg") return msgEl;
  if (id === "cagewrap") return {querySelector: () => imgEl};
  return null;
};
function resp(status, body) {
  return {status: status, ok: status >= 200 && status < 300,
          text: async () => body, json: async () => JSON.parse(body)};
}
let liveCalls = 0;
global.fetch = async (path, opts) => {
  fetched.push(path);
  if (path === "liveframe.jpg") {
    liveCalls++;
    if (scenario === "live-ok") return resp(200, "jpeg");
    if (scenario === "live-then-nolive") return liveCalls === 1 ? resp(200, "jpeg") : resp(404, "no live frame");
    return resp(404, "no live frame");
  }
  if (path === "api/status") {
    if (scenario === "live-fail-no-frame") return resp(200, JSON.stringify({has_frame: false}));
    if (scenario === "live-fail-scan-unchanged") return resp(200, JSON.stringify({has_frame: true, frame_at: "2026-10-26T01:00:00-02:30"}));
    return resp(200, JSON.stringify({has_frame: true, frame_at: "2026-10-26T04:37:00-02:30"}));
  }
  throw new Error("unexpected " + path);
};
eval(code + "\n(async () => { cagePicFrameAt = \"2026-10-26T01:00:00-02:30\"; cagePicSource = \"frame\"; await updateCagePicture(); let first = {msg: msgEl.textContent, cls: msgEl.className, src: imgEl.src, frameAt: cagePicFrameAt, source: cagePicSource}; if (scenario === \"live-then-nolive\") { await updateCagePicture(); console.log(JSON.stringify({msg: msgEl.textContent, cls: msgEl.className, src: imgEl.src, frameAt: cagePicFrameAt, source: cagePicSource, first: first, fetched: fetched})); } else { console.log(JSON.stringify(Object.assign(first, {fetched: fetched}))); } })();");
"""


class CageUpdatePictureFixTests(unittest.TestCase):
    def test_static_live_first_and_no_false_success(self):
        script = _script()
        self.assertIn("async function updateCagePicture", script)
        self.assertIn('fetch("liveframe.jpg"', script)
        self.assertIn("Cage picture has not changed", script)
        self.assertIn("cagePicSource", script)
        # Extracted function must not rebuild anything or tick.
        start = script.index("async function updateCagePicture")
        end = script.index("function renderCageObjects", start)
        fn = script[start:end]
        self.assertNotIn("innerHTML", fn)
        self.assertNotIn("tick()", fn)
        self.assertNotIn("renderCageObjects", fn)
        self.assertNotIn("buildZones", fn)
        # Old unconditional frame.jpg success must be gone.
        self.assertNotIn("Cage picture updated — a new still. Your cage objects",
                         script)

    def _run_node(self, scenario):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        script_path = os.path.join(tmp, "panel.js")
        with open(script_path, "w") as fh:
            fh.write(_script())
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w") as fh:
            fh.write(_DRIVER)
        proc = subprocess.run(
            [node, driver_path, script_path, scenario],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         "node driver failed:\n%s\n%s" % (proc.stdout, proc.stderr))
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
        self.assertTrue(lines, proc.stdout)
        return json.loads(lines[-1])

    def test_live_ok_swaps_to_liveframe(self):
        out = self._run_node("live-ok")
        self.assertEqual(out["fetched"][0], "liveframe.jpg")
        self.assertTrue(out["src"].startswith("liveframe.jpg?t="))
        self.assertIn("live view just now", out["msg"])
        self.assertEqual(out["cls"], "ok")
        self.assertIn("have NOT moved", out["msg"])

    def test_live_fail_scan_changed_swaps_to_frame(self):
        out = self._run_node("live-fail-scan-changed")
        self.assertTrue(out["src"].startswith("frame.jpg?t="))
        self.assertNotEqual(out["src"], "frame.jpg?t=old")
        self.assertIn("2026-10-26T04:37:00-02:30", out["msg"])
        self.assertEqual(out["cls"], "ok")

    def test_live_fail_scan_unchanged_says_not_changed(self):
        out = self._run_node("live-fail-scan-unchanged")
        self.assertEqual(out["src"], "frame.jpg?t=old")
        self.assertIn("has not changed", out["msg"])
        self.assertIn("2026-10-26T01:00:00-02:30", out["msg"])
        self.assertEqual(out["cls"], "err")

    def test_live_fail_no_frame_says_not_changed(self):
        out = self._run_node("live-fail-no-frame")
        self.assertEqual(out["src"], "frame.jpg?t=old")
        self.assertIn("has not changed", out["msg"])
        self.assertEqual(out["cls"], "err")

    def test_live_then_nolive_does_not_regress_to_scan(self):
        out = self._run_node("live-then-nolive")
        self.assertTrue(out["first"]["src"].startswith("liveframe.jpg?t="))
        self.assertTrue(out["src"].startswith("liveframe.jpg?t="))
        self.assertIn("has not changed", out["msg"])
        self.assertEqual(out["cls"], "err")

    def test_panel_js_node_check_clean(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "panel.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(_script())
            out = subprocess.run([node, "--check", path],
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
