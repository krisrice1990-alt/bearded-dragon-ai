"""Cage drag stale-message bug (owner screenshot, 2026-10-26 13:52 NDT):
a large Rock rectangle IS drawn (about 15% wide, 40% tall, well
above the 1% threshold), the name "Rock" IS typed, yet the message
below Cancel STILL says "That rectangle is too small — drag a
bigger one."

Root cause, webui.py renderCageObjects cagewrap handlers: the
pointerup too-small branch sets cageobjectsmsg to the error and
hides the box, but the success branch only did `cageDraft = r`
and NEVER touched cageobjectsmsg. So a first tap / short drag
left its error on show, and a second, large, valid drag drew the
box and set a valid draft while the old error stayed up. The
owner therefore read a valid draft as still failing. The message
element is never recreated (built-once cage section, 1.12.33),
and renderCageObjects returns early while cageDraft is set, so
nothing ever cleared it until Save / another message-setting
action ran.

Save itself was NOT blocked by the stale text: saveCageObject
overwrites the message with "Saving…" and server validate_box
(app/cage_objects.py) uses the same 0.01 threshold, which a
large drag passes — but the owner had no way to know that, and
had not tapped Save in the screenshot.

Fix pinned here, JS only, both builds: pointerdown clears any
old cage message (a new drag invalidates a previous verdict),
pointerup success sets "Rectangle ready — name it and tap Save
object." (class ok), and Cancel clears the message too. The 0.01
threshold is unchanged, Zones code is untouched, and nothing
here rebuilds the cage section, name input, or draft (1.12.33
flash rule) or clears a draft on tick.
"""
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
// Real shipped helpers, not copies: normRect + wrapFrac.
const hwStart = script.indexOf("function normRect");
const hwEnd = script.indexOf("// Ask spot", hwStart);
if (hwStart < 0 || hwEnd < 0) { console.log("EXTRACT-HELPERS-FAIL"); process.exit(2); }
// Real shipped cagewrap binding block, brace-matched.
const anchor = script.indexOf('const wrap = $("cagewrap");');
if (anchor < 0) { console.log("EXTRACT-ANCHOR-FAIL"); process.exit(2); }
const ifStart = script.indexOf("if (wrap)", anchor);
const braceStart = script.indexOf("{", ifStart);
let depth = 0, braceEnd = -1;
for (let i = braceStart; i < script.length; i++) {
  if (script[i] === "{") depth++;
  else if (script[i] === "}") { depth--; if (depth === 0) { braceEnd = i; break; } }
}
if (braceEnd < 0) { console.log("EXTRACT-BLOCK-FAIL"); process.exit(2); }
const block = script.slice(ifStart, braceEnd + 1);
let msgEl = {className: "", textContent: ""};
let boxEl = {style: {}};
let listeners = {};
let wrap = {
  getBoundingClientRect: () => ({left: 0, top: 0, width: 1000, height: 500}),
  setPointerCapture: () => {},
  addEventListener: (t, fn) => { listeners[t] = fn; },
};
global.$ = (id) => id === "cagewrap" ? wrap
  : id === "cagebox" ? boxEl
  : id === "cageobjectsmsg" ? msgEl : null;
let cageDragging = false, cageDraft = null, cageKey = "";
eval(script.slice(hwStart, hwEnd));
eval(block);
const ev = (x, y) => ({preventDefault: () => {}, pointerId: 1, clientX: x, clientY: y});
const scenario = process.argv[3];
if (scenario === "stale-then-success") {
  listeners.pointerdown(ev(100, 100));
  listeners.pointerup(ev(105, 102));  // 0.5% wide: too small
  const afterSmall = {msg: msgEl.textContent, cls: msgEl.className, draft: cageDraft, box: boxEl.style.display};
  listeners.pointerdown(ev(100, 100));  // new drag must clear the old verdict
  const afterDown = {msg: msgEl.textContent, cls: msgEl.className};
  listeners.pointermove(ev(250, 300));
  listeners.pointerup(ev(250, 300));  // 15% wide, 40% tall: the owner's Rock drag
  console.log(JSON.stringify({afterSmall, afterDown, msg: msgEl.textContent,
    cls: msgEl.className, draft: cageDraft, box: boxEl.style.display,
    boxWidth: boxEl.style.width, boxHeight: boxEl.style.height}));
} else if (scenario === "too-small-only") {
  listeners.pointerdown(ev(100, 100));
  listeners.pointerup(ev(105, 102));
  console.log(JSON.stringify({msg: msgEl.textContent, cls: msgEl.className,
    draft: cageDraft, box: boxEl.style.display}));
} else { console.log("BAD-SCENARIO"); process.exit(2); }
"""


class CageDragStaleMessageTests(unittest.TestCase):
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
        import json
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_static_success_clears_message_and_threshold_unchanged(self):
        script = _script()
        # Success branch must now touch the message.
        self.assertIn("Rectangle ready — name it and tap Save object.", script)
        # Too-small branch and threshold must be intact, not loosened.
        self.assertIn("That rectangle is too small — drag a bigger one.", script)
        self.assertIn("r[2] - r[0] < 0.01 || r[3] - r[1] < 0.01", script)
        # No rebuild / tick in the cage drag handlers (the
        # renderCageObjects cagewrap, not updateCagePicture's).
        rc = script.index("function renderCageObjects")
        start = script.index('const wrap = $("cagewrap");', rc)
        block = script[start:script.index("// Zones-pending hint", start)]
        self.assertNotIn("innerHTML", block)
        self.assertNotIn("tick()", block)
        # Cancel must clear the message too.
        cancel = script.index('const cancelBtn = $("cagecancel");')
        self.assertIn('cm.className = ""; cm.textContent = "";',
                      script[cancel:cancel + 800])

    def test_stale_then_success_message_is_ready_not_too_small(self):
        out = self._run_node("stale-then-success")
        # First, too-small tap: error, no draft, box hidden — as before.
        self.assertEqual(out["afterSmall"]["cls"], "err")
        self.assertIn("too small", out["afterSmall"]["msg"])
        self.assertIsNone(out["afterSmall"]["draft"])
        # Second, large drag: draft valid, box shown, message is ready.
        self.assertIsNotNone(out["draft"])
        self.assertAlmostEqual(out["draft"][2] - out["draft"][0], 0.15)
        self.assertAlmostEqual(out["draft"][3] - out["draft"][1], 0.40)
        self.assertNotEqual(out["box"], "none")
        self.assertEqual(out["cls"], "ok")
        self.assertIn("Rectangle ready", out["msg"])
        self.assertNotIn("too small", out["msg"])

    def test_too_small_only_still_errors(self):
        out = self._run_node("too-small-only")
        self.assertEqual(out["cls"], "err")
        self.assertIn("too small", out["msg"])
        self.assertIsNone(out["draft"])
        self.assertEqual(out["box"], "none")
