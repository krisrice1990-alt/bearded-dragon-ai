"""Teach both-ways (owner 2026-10-26 21:00-21:01 NDT, v1.12.49):
Teach the AI must work BOTH ways, in the Teach section only:
1. AI asks you (unchanged): uncertain frames, "Is this your pet?",
   yes/no/draw — renderAsk untouched in behaviour.
2. You tell it (new): when no question is waiting, the owner
   draws a box around the pet on the latest live frame in Teach
   and saves it as a boxed dragon lesson.

Filing reuses the existing live-boxed path (/answer source=live
verdict=boxed -> feedback.record_boxed_bytes, frozen frame):
class 0 from the frozen Teach registry, NOT from the panel
labelmap display, so a panel showing "class names unavailable"
does not block filing. No auto-train, no Learn cycle start,
model unchanged — a lesson is training data only, as always.
Stale-message rule (cage-drag pattern, 1.12.40): a successful
drag must clear any old too-small error and say the rectangle
is ready; the message must follow the CURRENT box, never an
old verdict.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 100 + b"\xff\xd9"


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const start = script.indexOf("function renderTeachManual");
if (start < 0) { console.log("NO-MANUAL-FN"); process.exit(2); }
let depth = 0, end = -1, inStr = null, esc = false;
for (let i = script.indexOf("{", start); i < script.length; i++) {
  const c = script[i];
  if (inStr) {
    if (esc) esc = false;
    else if (c === "\\") esc = true;
    else if (c === inStr) inStr = null;
    continue;
  }
  if (c === "'" || c === '"' || c === "`") { inStr = c; continue; }
  if (c === "{") depth++;
  else if (c === "}") { depth--; if (depth === 0) { end = i; break; } }
}
if (end < 0) { console.log("BRACE-FAIL"); process.exit(2); }
const fn = script.slice(start, end + 1);
let el = {innerHTML: ""};
let btnListener = null, bindCount = 0;
let btn = {addEventListener: (t, f) => { btnListener = f; bindCount++; }};
let imgEl = {style: {}, src: ""};
let capEl = {textContent: ""};
global.$ = (id) => id === "teachmanual" ? el
  : id === "teachmanualdraw" ? btn
  : id === "teachmanualmsg" ? {className: "", textContent: ""} 
  : id === "teachmanualimg" ? imgEl
  : id === "teachmanualcap" ? capEl : null;
global.askTarget = () => null;
let drawState = null;
let objectDrawState = undefined;
let started = null;
global.startDraw = async (t) => { started = t; drawState = {target: t, box: null}; };
let teachManualKey = "";
let teachManualFrameAt = "";
let fakeNow = 1000;
Date.now = () => (fakeNow += 1000);
eval(fn);
// Queue-empty persistence: no ask field at all, waiting 0.
renderTeachManual({});
const htmlFirst = el.innerHTML;
// Frame refreshes + block survives repeat ticks (and a save).
renderTeachManual({has_frame: true, frame_at: "2026-10-26T21:00:00"});
const src1 = imgEl.src, cap1 = capEl.textContent;
renderTeachManual({has_frame: true, frame_at: "2026-10-26T21:01:00"});
const src2 = imgEl.src, cap2 = capEl.textContent;
renderTeachManual({has_frame: true, frame_at: "2026-10-26T21:01:00"});
const htmlStill = el.innerHTML;
const html = el.innerHTML;
const hasBtn = typeof btnListener === "function";
(async () => {
  if (hasBtn) await btnListener();
  console.log(JSON.stringify({html: htmlStill, htmlFirst, hasBtn, started, drawStateSet: !!drawState, bindCount, src1, src2, cap1, cap2}));
})();
"""


class TeachManualPanelTests(unittest.TestCase):
    def test_manual_section_in_teach_only(self):
        # One placeholder, in the Teach tab, after the ask spot,
        # before the teach list — never in Live or Zones markup.
        self.assertEqual(_PAGE_HTML.count('id="teachmanual"'), 1)
        teach = _PAGE_HTML.index('id="tab-teach"')
        manual = _PAGE_HTML.index('id="teachmanual"')
        self.assertGreater(manual, teach)
        self.assertLess(manual, _PAGE_HTML.index('id="teachlist"'))
        self.assertIn("renderTeachManual(s)", _PAGE_HTML)

    def test_manual_is_persistent_not_queue_dependent(self):
        # Owner correction 21:49: the uncertain pop-up appeared
        # once (lesson 44) and never again because waiting was 0.
        # The manual block must not be gated on an ask, and must
        # say it is always here, day or night, repeatable.
        manual = _PAGE_HTML[_PAGE_HTML.index("function renderTeachManual"):]
        manual = manual[:manual.index("// Teach list")]
        self.assertIn("always here", manual)
        self.assertIn("as often as you like", manual)
        self.assertIn("day or", manual)
        self.assertIn("night.", manual)
        self.assertIn("teachmanualimg", manual)
        self.assertNotIn("s.ask", manual)
        self.assertNotIn("awaiting", manual)

    def test_checknow_moved_to_teach_under_is_this_spike(self):
        # Owner correction 21:51: check-now was in the WRONG
        # spot (Live). It belongs in Teach, under "Is this
        # the pet?" (the ask spot), with the persistent manual
        # draw and the AI asks -- one Teach section, no
        # duplicate, same function (same ids, same endpoint).
        self.assertEqual(_PAGE_HTML.count('id="checknow"'), 1)
        self.assertEqual(_PAGE_HTML.count('id="checknowmsg"'), 1)
        live = _PAGE_HTML[_PAGE_HTML.index('id="tab-live"'):_PAGE_HTML.index('id="tab-presence"')]
        self.assertNotIn('id="checknow"', live)
        teach = _PAGE_HTML[_PAGE_HTML.index('id="tab-teach"'):_PAGE_HTML.index('id="tab-zones"')]
        self.assertIn('id="checknow"', teach)
        self.assertIn('id="checknowmsg"', teach)
        self.assertLess(teach.index('id="askspot"'), teach.index('id="checknow"'))
        self.assertLess(teach.index('id="checknow"'), teach.index('id="teachmanual"'))
        self.assertIn('api/check-now', _PAGE_HTML)
        with open(__file__.replace("tests/test_teach_both_ways.py", "app/webui.py")) as fh:
            webui_src = fh.read()
        self.assertIn('"/api/check-now"', webui_src)
        self.assertIn("state.check_now()", webui_src)

    def test_manual_copy_names_dragon_not_lamp_and_labelmap_independent(self):
        self.assertIn("You tell the AI", _PAGE_HTML)
        self.assertIn("bearded_dragon", _PAGE_HTML)
        self.assertIn("class names unavailable", _PAGE_HTML)
        self.assertIn("frozen Teach registry (class 0)", _PAGE_HTML)
        # No lamp class offered by the manual path.
        manual = _PAGE_HTML[_PAGE_HTML.index("function renderTeachManual"):]
        manual = manual[:manual.index("// Teach list")]
        self.assertNotIn("heating_lamp", manual)

    def test_ask_mode_still_present_unchanged(self):
        self.assertIn("Is this __PET_NAME__?", _PAGE_HTML)
        # A positive answer now always starts from a detected or drawn box;
        # an unboxed Yes lesson was a dead end for detector training.
        self.assertIn('id="askaccept"', _PAGE_HTML)
        self.assertIn('id="askno"', _PAGE_HTML)
        self.assertIn('id="askdraw"', _PAGE_HTML)

    def test_draw_message_follows_current_box(self):
        # paint() sets askmsg from the current box size on every
        # paint, so a later valid drag overwrites an old error.
        self.assertIn('dm.textContent = "Rectangle ready — tap Save the box."', _PAGE_HTML)
        self.assertIn('dm.textContent = "That rectangle is too small — drag a bigger one."', _PAGE_HTML)

    def test_freeze_failure_reports_to_manual_msg(self):
        self.assertIn('id="teachmanualmsg"', _PAGE_HTML)
        self.assertIn('mm.textContent = "Could not freeze the live view — try again."', _PAGE_HTML)

    def test_manual_button_starts_live_draw(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        with tempfile.TemporaryDirectory() as td:
            script_path = os.path.join(td, "panel.js")
            with open(script_path, "w") as fh:
                fh.write(_script())
            driver_path = os.path.join(td, "driver.js")
            with open(driver_path, "w") as fh:
                fh.write(_DRIVER)
            out = subprocess.run([node, driver_path, script_path],
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)
        res = json.loads(out.stdout.strip().splitlines()[-1])
        self.assertIn("You tell the AI", res["html"])
        self.assertIn("always here", res["htmlFirst"])
        self.assertIn("day or night", res["htmlFirst"])
        self.assertEqual(res["bindCount"], 1,
                         "manual button must be bound once, not re-bound every tick")
        self.assertTrue(res["src1"].startswith("frame.jpg?t="))
        self.assertTrue(res["src2"].startswith("frame.jpg?t="))
        self.assertNotEqual(res["src1"], res["src2"],
                            "preview must refresh when frame_at changes")
        self.assertIn("2026-10-26T21:01:00", res["cap2"])
        self.assertEqual(res["html"], res["htmlFirst"],
                         "manual block must survive repeat ticks, not vanish")
        self.assertIn("bearded_dragon", res["html"])
        self.assertTrue(res["hasBtn"])
        self.assertEqual(res["started"], {"kind": "live", "filename": "live"})
        self.assertTrue(res["drawStateSet"])


class TeachManualFilingTests(unittest.TestCase):
    def test_boxed_live_lesson_is_class_0_dragon_regardless_of_labelmap(self):
        from feedback import TEACH_CLASSES, record_boxed_bytes, summary
        self.assertEqual(TEACH_CLASSES[0], "bearded_dragon")
        self.assertNotIn("heating_lamp", TEACH_CLASSES)
        with tempfile.TemporaryDirectory() as root:
            stored = record_boxed_bytes(JPEG, "live_20261026-210000.jpg",
                                        [0.10, 0.20, 0.50, 0.60], root)
            label = os.path.splitext(stored)[0] + ".txt"
            with open(label) as fh:
                line = fh.read().strip()
            self.assertTrue(line.startswith("0 "), line)
            counts = summary(root)
            # summary reports boxed count; a new boxed lesson
            # must be counted, like every other boxed lesson.
            self.assertGreaterEqual(counts.get("boxed", 0), 1)
