"""Live cage-object outlines + the Show outlines switch
(v1.12.76).

Owner ask: "Can we have the outline pop up on them too so
we know the AI is knowing what they are too?" — the cage
objects (Stick, Rock) now get named outlines on the Live
hero picture, pale blue, with a dashed red outline and a
"· moved" tag when the last check says the object moved.
The state painted is the same per-cycle status cage_objects
the Zones cards render. A new Settings switch,
"Show outlines on Live" (show_live_overlays, default ON),
gates BOTH the pet's detection box and the object outlines
on the Live hero only; the Teach overlay is not gated.

The JS tests execute the shipped hero-overlay code
extracted from _PAGE_HTML against a DOM stub (the same
extraction style as the other panel JS tests).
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
import config as app_config  # noqa: E402
import selfconfig  # noqa: E402

VARIANT_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), ".."))


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
const start = script.indexOf("function detName");
const end = script.indexOf("// Hero chips", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let registry = {};
function makeEl(id) {
  const el = {id: id || "", className: "", style: {}, children: [],
    textContent: "", hidden: true, dataset: {}, clientWidth: 0,
    offsetWidth: 0, offsetLeft: 0,
    appendChild: function(c) { this.children.push(c); },
    querySelectorAll: function() { return []; }};
  Object.defineProperty(el, "innerHTML", {
    get: function() { return ""; },
    set: function(v) { if (v === "") this.children = []; }});
  return el;
}
registry["herooverlay"] = makeEl("herooverlay");
registry["herocaption"] = makeEl("herocaption");
registry["hero"] = makeEl("hero");
global.$ = (id) => registry[id] || null;
global.document = {createElement: (tag) => makeEl(tag)};
eval(code);
const STICK = {id: "o1", name: "Stick", box: [0.1, 0.5, 0.3, 0.8],
  status: "in_place"};
const ROCK_MOVED = {id: "o2", name: "Rock", box: [0.6, 0.55, 0.75, 0.75],
  status: "moved"};
const DET = {label: "bearded_dragon", confidence: 0.9,
  box: [0.2, 0.2, 0.5, 0.6]};
function kids() {
  return $("herooverlay").children.map(c => ({
    cls: c.className,
    label: c.children.length ? c.children[0].textContent : "",
    left: c.style.left, top: c.style.top}));
}
let out = {};
if (scenario === "objects") {
  renderHeroDetections({live: false, detections: [],
    live_candidate: null, frame_at: "F", detection_frame_at: "F",
    cage_objects: [STICK, ROCK_MOVED], settings: {}});
  out = {kids: kids(), captionHidden: $("herocaption").hidden};
} else if (scenario === "objects-and-pet") {
  renderHeroDetections({live: false, detections: [DET],
    frame_at: "F", detection_frame_at: "F",
    cage_objects: [STICK],
    settings: {show_live_overlays: true}});
  out = {kids: kids()};
} else if (scenario === "off") {
  renderHeroDetections({live: false, detections: [DET],
    frame_at: "F", detection_frame_at: "F",
    cage_objects: [STICK, ROCK_MOVED],
    settings: {show_live_overlays: false}});
  out = {kids: kids(), captionHidden: $("herocaption").hidden};
} else if (scenario === "stream-caption") {
  renderHeroDetections({live: true, detections: [],
    live_candidate: null,
    frame_at: "2026-10-27T22:00:00", detection_frame_at: "2026-10-27T22:00:00",
    cage_objects: [STICK], settings: {}});
  out = {kids: kids(), captionHidden: $("herocaption").hidden,
    caption: $("herocaption").textContent};
} else { throw new Error("unknown scenario " + scenario); }
console.log(JSON.stringify(out));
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


class LiveObjectOverlayTests(unittest.TestCase):
    def test_objects_painted_with_names_and_moved_treatment(self):
        r = _run("objects")
        self.assertEqual(len(r["kids"]), 2)
        self.assertEqual(r["kids"][0]["cls"], "objbox")
        self.assertEqual(r["kids"][0]["label"], "Stick")
        self.assertEqual(r["kids"][0]["left"], "10%")
        self.assertEqual(r["kids"][1]["cls"], "objbox moved")
        self.assertEqual(r["kids"][1]["label"], "Rock · moved")
        # Stills surface: no stream caption for objects alone.
        self.assertTrue(r["captionHidden"])

    def test_default_is_on_and_pet_box_coexists(self):
        # settings {} (no key at all) must behave as ON —
        # and an explicit true paints pet box + object box.
        r = _run("objects-and-pet")
        classes = [k["cls"] for k in r["kids"]]
        self.assertIn("detbox", classes)
        self.assertIn("objbox", classes)

    def test_setting_off_removes_both_overlay_kinds(self):
        r = _run("off")
        self.assertEqual(r["kids"], [])
        self.assertTrue(r["captionHidden"])

    def test_stream_caption_covers_object_outlines(self):
        r = _run("stream-caption")
        self.assertEqual(len(r["kids"]), 1)
        self.assertFalse(r["captionHidden"])
        self.assertIn("check", r["caption"])


class SettingPlumbingTests(unittest.TestCase):
    def test_config_yaml_option_and_schema(self):
        import yaml
        with open(os.path.join(VARIANT_DIR, "config.yaml"),
                  encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        self.assertIs(doc["options"]["show_live_overlays"], True)
        self.assertEqual(doc["schema"]["show_live_overlays"], "bool")

    def test_app_defaults_and_form_field(self):
        self.assertIs(app_config.DEFAULTS["show_live_overlays"], True)
        self.assertEqual(
            selfconfig.OPTION_KINDS["show_live_overlays"], "bool")
        fields = {f["key"]: f["kind"]
                  for f in selfconfig.settings_fields()}
        self.assertEqual(fields.get("show_live_overlays"), "bool")

    def test_page_carries_label_group_and_styles(self):
        self.assertIn("Show outlines on Live", _PAGE_HTML)
        group = [ln for ln in _PAGE_HTML.splitlines()
                 if '"Camera & scanning"' in ln]
        self.assertTrue(group and "show_live_overlays" in group[0])
        for cls in (".objbox", ".objlabel", ".objbox.moved"):
            self.assertIn(cls, _PAGE_HTML)

    def test_same_state_source_and_teach_ungated(self):
        # The hero painter reads the same status field the
        # Zones cards read, through the same filter when it
        # is available.
        self.assertIn("typeof cageVisibleObjects", _PAGE_HTML)
        self.assertIn("paintHeroObjects", _PAGE_HTML)
        # The gate lives only in the hero renderer: the
        # shared paintDetections (also used by Teach) holds
        # no setting reference.
        body = _PAGE_HTML.split("function paintDetections", 1)[1] \
            .split("// Live overlays switch", 1)[0]
        self.assertNotIn("show_live_overlays", body)
        self.assertIn('paintDetections($("teachoverlay")', _PAGE_HTML)


if __name__ == "__main__":
    unittest.main()
