r"""Panel nits (v1.12.63): label clamp + literal-arrow copy.

Fix 1 — the detection label (.detlabel) is sized by its text
and anchored to its box's left edge (CSS left: -2px), so a
box near the frame's right edge pushed the label past that
edge, where the picture's overflow clipped the name away —
the v1.12.61 section-7 checklist's one open "Needs
adjustment" (the v1.12.57 flip handled only the top edge).
paintDetections now measures after painting and shifts the
label left just enough to end inside the frame, never past
the frame's left edge, and leaves the CSS default untouched
when the label already fits. The box, its colours and the
label wording are unchanged. The node driver below runs the
SHIPPED painter (extracted from _PAGE_HTML, not a copy)
against a DOM stub modelling the real geometry (percentage
box positions, chip default left -2, fixed chip width) at
phone frame widths.

Fix 2 — the page is a Python RAW string (_PAGE_HTML), so a
"\u2192" escape sitting in HTML text reached the browser
literally and displayed as the raw characters (the same
escape inside the page's JavaScript strings is interpreted
by JavaScript, which is why only plain text showed it). Two
pointer lines — under Behaviour history and above the Learn
section — carried it and now show the real arrow. Pinned:
the page's visible text (markup outside <script>/<style>)
contains no literal \uXXXX escape anywhere.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def visible_text():
    text = re.sub(r"<script>.*?</script>", "", _PAGE_HTML, flags=re.S)
    return re.sub(r"<style>.*?</style>", "", text, flags=re.S)


class VisibleCopyTests(unittest.TestCase):
    def test_no_literal_unicode_escapes_in_visible_text(self):
        self.assertIsNone(
            re.search(r"\\u[0-9a-fA-F]{4}", visible_text()),
            "a \\uXXXX escape renders literally in HTML text")

    def test_the_two_pointer_lines_show_a_real_arrow(self):
        text = visible_text()
        self.assertIn(
            "AI switches, including activity tracking, are now in "
            "Settings → AI toggles.", text)
        self.assertIn(
            "The Learning switch is now in "
            "Settings → AI toggles.", text)

    def test_clamp_code_is_on_the_page(self):
        # Static pin (also covers environments without node):
        # the painter measures the painted label against the
        # frame width.
        self.assertIn("overlay.clientWidth", _PAGE_HTML)
        self.assertIn("chip.offsetLeft", _PAGE_HTML)


DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const start = script.indexOf("function detName");
const end = script.indexOf("// Hero chips", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let FRAMEW = 0, CHIPW = 0;
function makeEl(tag) {
  const el = {tag: tag, children: [], style: {}, dataset: {},
    className: "", textContent: "", hidden: false, clientWidth: 0,
    appendChild: function(c) { this.children.push(c); }};
  Object.defineProperty(el, "innerHTML", {
    get: function() { return ""; },
    set: function(v) { if (v === "") this.children = []; }});
  Object.defineProperty(el, "offsetWidth", {
    get: function() {
      return this.className === "detlabel" ? CHIPW : 0; }});
  Object.defineProperty(el, "offsetLeft", {
    get: function() {
      if (this.className === "detlabel")
        return this.style.left ? parseFloat(this.style.left) : -2;
      if (this.className.indexOf("detbox") === 0)
        return Math.round(parseFloat(this.style.left) / 100 * FRAMEW);
      return 0; }});
  return el;
}
global.document = {createElement: function(tag) { return makeEl(tag); }};
eval(code);
function run(frameW, chipW, box) {
  FRAMEW = frameW; CHIPW = chipW;
  const overlay = makeEl("div"); overlay.clientWidth = frameW;
  const caption = {hidden: true, textContent: ""};
  paintDetections(overlay, caption,
    {settings: {pet_name: "Biscuit"},
     detections: [{label: "bearded_dragon", confidence: 0.98,
       box: box}],
     live_candidate: null,
     detection_frame_at: "T", frame_at: "T"}, true);
  const chip = overlay.children[0].children[0];
  const boxEl = overlay.children[0];
  return {left: chip.style.left !== undefined ? chip.style.left : null,
    right: boxEl.offsetLeft +
      (chip.style.left ? parseFloat(chip.style.left) : -2) + chipW};
}
const out = {};
// A: the owner's case shape — basking box on the right of a
// phone-width frame, long chip: overflowed by 16px before.
out.A = run(358, 150, [0.6302, 0.0442, 0.9681, 0.3569]);
// B: a box that already fits keeps the CSS default.
out.B = run(358, 110, [0.10, 0.20, 0.50, 0.60]);
// C: hidden overlay (zero width) — untouched, no crash.
out.C = run(0, 150, [0.6302, 0.0442, 0.9681, 0.3569]);
// D: chip wider than the frame — clamp stops at the left edge.
out.D = run(100, 150, [0.50, 0.20, 0.90, 0.60]);
console.log(JSON.stringify(out));
"""


class LabelClampTests(unittest.TestCase):
    def test_label_clamp_geometry(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        script = _PAGE_HTML.split("<script>", 1)[1].split(
            "</script>", 1)[0]
        import tempfile
        with tempfile.TemporaryDirectory() as td:
            page_js = os.path.join(td, "page.js")
            driver = os.path.join(td, "driver.js")
            with open(page_js, "w", encoding="utf-8") as fh:
                fh.write(script)
            with open(driver, "w", encoding="utf-8") as fh:
                fh.write(DRIVER)
            proc = subprocess.run(
                [node, driver, page_js],
                capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        # A: shifted left by exactly the 16px overflow; the
        # label's right edge lands on the frame edge.
        self.assertEqual(out["A"]["left"], "-18px")
        self.assertEqual(out["A"]["right"], 358)
        # B: fits already — no inline left, CSS default rules.
        self.assertIsNone(out["B"]["left"])
        # C: zero-width overlay — no clamp, no crash.
        self.assertIsNone(out["C"]["left"])
        # D: clamped to the frame's left edge, not past it.
        self.assertEqual(out["D"]["left"], "-50px")


if __name__ == "__main__":
    unittest.main()
