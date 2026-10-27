r"""Enlarged drawing view geometry (v1.12.64).

The Zones and Cage objects drawing windows can be
enlarged to a fixed full-screen view. There the wrap is
the whole screen and the picture is letterboxed inside
it (CSS: width/height 100%, object-fit: contain), but
every overlay on those views — the zones SVG (viewBox
0 0 100 100, preserveAspectRatio="none", inset: 0), the
zone label layer, the cage draft box and proposal layer,
and the pointer-to-fraction conversion (wrapFrac) — was
mapped against the whole wrap. On the owner's phone
(portrait screen, 4:3 frame) the Basking outline
therefore rendered up in the black letterbox band at
about three times its true height (screenshot
2026-10-27), and drawing in the enlarged view mapped
taps against the screen instead of the picture.

The fix computes the picture's real rectangle inside
the wrap (imgContentBox: the object-fit: contain
content box from the <img>'s layout box and natural
size) and maps through it: paintZones pins its two
layers onto it, paintCageProposal pins its layer,
#cagebox percentages are converted through it
(cageBoxCss), and wrapFrac converts pointer positions
through it. imgContentBox returns null whenever the
picture fills its wrap — every non-enlarged surface,
including the Teach draw wraps and this drawer's normal
state — so those keep the exact pre-fix mapping.

The node driver below runs the SHIPPED functions
(extracted from _PAGE_HTML, not copies) against a DOM
stub modelling the real geometry: a 390x844 portrait
screen, the <img> laid out at 100%x100%, a 640x480
natural frame (contain -> a 390x292.5 picture band
centred at top 275.75). The owner's own Basking rect
[0.6302, 0.0442] -> [0.9681, 0.3569] is the fixture.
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


def page_slice(start, end):
    i = _PAGE_HTML.index(start)
    return _PAGE_HTML[i:_PAGE_HTML.index(end, i)]


class StaticPinTests(unittest.TestCase):
    def test_content_box_helpers_are_on_the_page(self):
        self.assertIn("function imgContentBox", _PAGE_HTML)
        self.assertIn("function fitOverlayToPicture", _PAGE_HTML)
        self.assertIn("function cageBoxCss", _PAGE_HTML)

    def test_painters_and_wrapfrac_use_the_content_box(self):
        self.assertIn("fitOverlayToPicture",
                      page_slice("function paintZones(){",
                                 "function validateZoneName"))
        self.assertIn("fitOverlayToPicture",
                      page_slice("function paintCageProposal(){",
                                 "function renderCageObjects"))
        self.assertIn("imgContentBox",
                      page_slice("function wrapFrac",
                                 "// Ask spot"))

    def test_enlarged_layout_itself_unchanged(self):
        # The fix is geometry, not layout: the enlarged
        # view still letterboxes the picture with
        # object-fit: contain.
        self.assertIn(".zonewrap.drawing-enlarged img { width: 100%; "
                      "height: 100%; object-fit: contain;",
                      _PAGE_HTML)

    def test_detection_painter_untouched(self):
        # paintDetections (hero + Teach live card) does
        # not paint on the drawing views and must not
        # gain the content-box mapping: its overlays sit
        # on pictures that fill their frame.
        body = page_slice("function paintDetections",
                          "function renderHeroDetections")
        self.assertNotIn("imgContentBox", body)
        self.assertNotIn("fitOverlayToPicture", body)


DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
function slice(a, b) {
  const i = script.indexOf(a);
  const j = script.indexOf(b, i);
  if (i < 0 || j < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
  return script.slice(i, j);
}
// Page globals the extracted functions read.
var zonesList = null, zonesActiveId = null, zonesPending = null,
    zonesDraft = null, zonesRectDraft = null, zonesMode = "rect",
    cameraShift = null, cageDraft = null;
var ZONE_CLASSICS = [{classic: "basking", color: "#f2b23e"}];
var ZONE_PALETTE = ["#f2b23e"];
var ELS = {};
function $(id) { return ELS[id] || null; }
function esc(s) { return String(s); }
eval(slice("function normRect", "// Ask spot"));
eval(slice("function zoneColor", "function validateZoneName"));
eval(slice("// #cagebox geometry", "function paintCageProposal(){"));

function makeWrap(w, h, iw, ih, natW, natH) {
  const img = {naturalWidth: natW, naturalHeight: natH,
    clientWidth: iw, clientHeight: ih, offsetLeft: 0, offsetTop: 0};
  return {clientWidth: w, clientHeight: h,
    querySelector: function(sel) { return sel === "img" ? img : null; },
    getBoundingClientRect: function() {
      return {left: 0, top: 0, width: w, height: h}; }};
}
// Enlarged portrait phone: wrap = screen, img box =
// screen, 4:3 frame contained -> 390x292.5 band at 275.75.
const wrapL = makeWrap(390, 844, 390, 844, 640, 480);
// Enlarged landscape: pillarbox -> 520x390 band at left 162.
const wrapP = makeWrap(844, 390, 844, 390, 640, 480);
// Normal drawer: picture fills the wrap exactly.
const wrapN = makeWrap(800, 600, 800, 600, 640, 480);
// Picture not loaded yet.
const wrapU = makeWrap(390, 844, 390, 844, 0, 0);
const out = {};
out.cbL = imgContentBox(wrapL);
out.cbP = imgContentBox(wrapP);
out.cbN = imgContentBox(wrapN);
out.cbU = imgContentBox(wrapU);
// The Basking rect's corners ON the letterboxed picture.
out.fracTL = wrapFrac(wrapL, {clientX: 245.778, clientY: 288.6785});
out.fracBR = wrapFrac(wrapL, {clientX: 377.559, clientY: 380.14325});
// A tap in the black band above the picture clamps to
// the picture's top edge (legacy mapping said 0.1185,
// inside the frame).
out.fracBand = wrapFrac(wrapL, {clientX: 195, clientY: 100});
// Pillarbox centre of the picture.
out.fracPillar = wrapFrac(wrapP, {clientX: 422, clientY: 195});
// Normal wrap: the exact legacy mapping.
out.fracN = wrapFrac(wrapN, {clientX: 200, clientY: 450});
// fitOverlayToPicture: px geometry when letterboxed,
// cleared styles when the picture fills the wrap.
const el = {style: {}};
fitOverlayToPicture(wrapL, el);
out.fitL = {left: el.style.left, top: el.style.top,
  width: el.style.width, height: el.style.height};
fitOverlayToPicture(wrapN, el);
out.fitN = {left: el.style.left, top: el.style.top,
  width: el.style.width, height: el.style.height};
// paintZones on the enlarged view: both layers pinned
// onto the picture band; the polygon keeps its 0-100
// fraction points, so it lands on the picture.
function layer() { return {style: {}, innerHTML: ""}; }
zonesList = [{id: "basking", name: "Basking", classic: "basking",
  shape: "rect", points: [[0.6302, 0.0442], [0.9681, 0.3569]]}];
zonesActiveId = "basking";
const svgL = layer(), labL = layer();
ELS = {zonesvg: svgL, zonelabels: labL, zonewrap: wrapL,
  zonefinish: null, zonedraftbar: null};
paintZones();
out.pzL = {svg: svgL.style, labels: labL.style,
  html: svgL.innerHTML,
  zoneTopPx: parseFloat(svgL.style.top) +
    0.0442 * parseFloat(svgL.style.height),
  zoneBottomPx: parseFloat(svgL.style.top) +
    0.3569 * parseFloat(svgL.style.height)};
// paintZones in the normal drawer: layers untouched.
const svgN = layer(), labN = layer();
ELS = {zonesvg: svgN, zonelabels: labN, zonewrap: wrapN,
  zonefinish: null, zonedraftbar: null};
paintZones();
out.pzN = {svg: svgN.style, html: svgN.innerHTML};
// Cage draft box percentages through the content box.
out.cageL = cageBoxCss(wrapL, [0.6302, 0.0442, 0.9681, 0.3569]);
out.cageN = cageBoxCss(wrapN, [0.6302, 0.0442, 0.9681, 0.3569]);
console.log(JSON.stringify(out));
"""


class GeometryDriverTests(unittest.TestCase):
    def run_driver(self):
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
        return json.loads(proc.stdout.strip().splitlines()[-1])

    def test_content_box_geometry(self):
        out = self.run_driver()
        # Letterbox: the 4:3 picture is a 390x292.5 band
        # centred in the 390x844 screen.
        self.assertAlmostEqual(out["cbL"]["left"], 0, places=6)
        self.assertAlmostEqual(out["cbL"]["top"], 275.75, places=6)
        self.assertAlmostEqual(out["cbL"]["width"], 390, places=6)
        self.assertAlmostEqual(out["cbL"]["height"], 292.5, places=6)
        # Pillarbox: a 520x390 band centred horizontally.
        self.assertAlmostEqual(out["cbP"]["left"], 162, places=6)
        self.assertAlmostEqual(out["cbP"]["top"], 0, places=6)
        self.assertAlmostEqual(out["cbP"]["width"], 520, places=6)
        self.assertAlmostEqual(out["cbP"]["height"], 390, places=6)
        # Picture fills the wrap / not loaded: no box,
        # callers keep the pre-fix mapping.
        self.assertIsNone(out["cbN"])
        self.assertIsNone(out["cbU"])

    def test_wrapfrac_maps_through_the_picture(self):
        out = self.run_driver()
        for got, want in zip(out["fracTL"], [0.6302, 0.0442]):
            self.assertAlmostEqual(got, want, places=3)
        for got, want in zip(out["fracBR"], [0.9681, 0.3569]):
            self.assertAlmostEqual(got, want, places=3)
        # Black-band tap clamps to the picture's edge.
        self.assertEqual(out["fracBand"], [0.5, 0])
        for got in out["fracPillar"]:
            self.assertAlmostEqual(got, 0.5, places=6)
        # Untouched surface: the legacy formula exactly.
        self.assertEqual(out["fracN"], [0.25, 0.75])

    def test_fit_overlay_to_picture(self):
        out = self.run_driver()
        self.assertEqual(out["fitL"], {
            "left": "0px", "top": "275.75px",
            "width": "390px", "height": "292.5px"})
        self.assertEqual(out["fitN"], {
            "left": "", "top": "", "width": "", "height": ""})

    def test_paint_zones_lands_on_the_picture(self):
        out = self.run_driver()
        # Both layers pinned onto the picture band.
        for layer_style in (out["pzL"]["svg"], out["pzL"]["labels"]):
            self.assertEqual(layer_style["top"], "275.75px")
            self.assertEqual(layer_style["height"], "292.5px")
            self.assertEqual(layer_style["width"], "390px")
        # The polygon itself keeps fraction points...
        self.assertIn("<polygon", out["pzL"]["html"])
        nums = [float(x) for x in re.findall(
            r'points="([^"]+)"', out["pzL"]["html"])[0]
            .replace(",", " ").split()]
        self.assertAlmostEqual(nums[0], 63.02, places=2)
        self.assertAlmostEqual(nums[1], 4.42, places=2)
        # ...so on screen the outline's top edge sits at
        # 288.68px — on the photo (band 275.75..568.25),
        # not at the pre-fix 37.3px up in the black bar.
        self.assertAlmostEqual(out["pzL"]["zoneTopPx"], 288.6785, places=3)
        self.assertAlmostEqual(out["pzL"]["zoneBottomPx"], 380.14325,
                               places=3)
        self.assertGreater(out["pzL"]["zoneTopPx"], 275.75)
        self.assertLess(out["pzL"]["zoneBottomPx"], 568.25)
        # Normal drawer: layers keep the stylesheet box.
        self.assertEqual(out["pzN"]["svg"].get("left", ""), "")
        self.assertEqual(out["pzN"]["svg"].get("width", ""), "")
        self.assertIn("<polygon", out["pzN"]["html"])

    def test_cage_box_percentages(self):
        out = self.run_driver()
        # Letterboxed: the % are of the wrap, converted
        # through the picture band — top lands at
        # 288.68px of the 844px screen (34.21%).
        self.assertAlmostEqual(float(out["cageL"]["left"][:-1]),
                                 63.02, places=2)
        self.assertAlmostEqual(float(out["cageL"]["top"][:-1]),
                                 34.206, places=2)
        self.assertAlmostEqual(float(out["cageL"]["width"][:-1]),
                                 33.79, places=2)
        self.assertAlmostEqual(float(out["cageL"]["height"][:-1]),
                                 10.837, places=2)
        # Normal drawer: the plain fraction % of before.
        for key, want in (("left", 63.02), ("top", 4.42),
                          ("width", 33.79), ("height", 31.27)):
            self.assertAlmostEqual(float(out["cageN"][key][:-1]),
                                   want, places=2)


if __name__ == "__main__":
    unittest.main()
