"""Progress section (v1.12.77): the phone app's Progress
block, mirrored in the panel from THIS app's own records.

The phone's figures are its own queue states (waiting to
send / sent / answers on their way) — this app cannot see
the phone's queues, so those figures are OMITTED, never
invented, and the section's caption says so. What the panel
shows instead is what the add-on genuinely tracks: lessons
filed in the feedback store (total, the phone-app share by
their phone_ stored names, the verdict split), questions
still waiting for answers, snapshots waiting to teach, the
running model, and the learn state. Empty installs say so
plainly.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import feedback  # noqa: E402
from webui import PanelState, _PAGE_HTML  # noqa: E402


def _jpg(path):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (32, 24), (100, 120, 90)).save(buf, format="JPEG")
    with open(path, "wb") as fh:
        fh.write(buf.getvalue())
    return path


class ProgressCase(unittest.TestCase):
    def make_state(self, tmp, settings=None):
        return PanelState(
            "camera.terrarium", "model",
            os.path.join(tmp, "snaps"), os.path.join(tmp, "unc"),
            settings=settings or {},
            feedback_root=os.path.join(tmp, "fb"))

    def file_lessons(self, tmp, state):
        src_dir = os.path.join(tmp, "src")
        os.makedirs(src_dir, exist_ok=True)
        root = state.feedback_root
        feedback.record_verdict(
            _jpg(os.path.join(src_dir, "frame_a.jpg")), "yes", root)
        feedback.record_verdict(
            _jpg(os.path.join(src_dir, "frame_b.jpg")), "no", root)
        feedback.record_boxed(
            _jpg(os.path.join(src_dir, "frame_c.jpg")),
            [0.25, 0.25, 0.75, 0.75], root)
        # A phone lesson: the handler files it under a
        # phone_<event_id>.jpg name (feedback keeps the
        # source's filename).
        feedback.record_verdict(
            _jpg(os.path.join(src_dir, "phone_ev42.jpg")), "yes", root)


class TestProgressStatus(ProgressCase):
    def test_empty_install_is_all_zeros_and_honest(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = self.make_state(tmp).status()["progress"]
            self.assertEqual(p["lessons"],
                             {"total": 0, "phone": 0, "yes": 0,
                              "no": 0, "boxed": 0})
            self.assertEqual(p["teach"]["awaiting"], 0)
            self.assertEqual(p["teach"]["snapshots_waiting"], 0)
            self.assertIn(p["learn"]["status"],
                          ("off", "signed_out", "signed_in_ready"))

    def test_figures_come_from_the_feedback_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = self.make_state(tmp)
            self.file_lessons(tmp, state)
            p = state.status()["progress"]
            self.assertEqual(p["lessons"]["total"], 4)
            self.assertEqual(p["lessons"]["phone"], 1)
            self.assertEqual(p["lessons"]["yes"], 2)
            self.assertEqual(p["lessons"]["no"], 1)
            self.assertEqual(p["lessons"]["boxed"], 1)

    def test_no_phone_queue_figures_exist(self):
        # The phone-only figures must not exist server-side
        # either: nothing named like a phone queue state may
        # ride the progress payload.
        with tempfile.TemporaryDirectory() as tmp:
            state = self.make_state(tmp)
            self.file_lessons(tmp, state)
            blob = json.dumps(state.status()["progress"]).lower()
            for banned in ("waiting_to_send", "awaiting_confirmation",
                           "on_their_way", "answers_failed"):
                self.assertNotIn(banned, blob)


class TestProgressPage(unittest.TestCase):
    def test_section_and_renderer_present(self):
        self.assertIn('<h2>Progress</h2>', _PAGE_HTML)
        self.assertIn('id="progress"', _PAGE_HTML)
        self.assertIn("function renderProgress", _PAGE_HTML)
        self.assertIn("counted there, not here", _PAGE_HTML)

    def test_exactly_one_progress_section(self):
        # The amendment (Kris, v1.12.77): the phone design
        # REPLACES the panel's old progress content — the
        # v1.9.7 "Learning progress" readout (dead: its
        # element no longer exists on the page) is gone,
        # and exactly one Progress section remains.
        self.assertNotIn("renderLearning", _PAGE_HTML)
        self.assertNotIn("Lessons given", _PAGE_HTML)
        self.assertNotIn("Learning progress", _PAGE_HTML)
        self.assertEqual(_PAGE_HTML.count("<h2>Progress</h2>"), 1)


# ---------------------------------------------------------------------------
# Panel JS: renderProgress scenarios
# ---------------------------------------------------------------------------

def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
const start = script.indexOf("// Progress (v1.12.77)");
const end = script.indexOf("function renderLessons", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let registry = {};
function makeEl(id) {
  const el = {id: id || "", className: "", style: {}, children: [],
    textContent: "", hidden: true, dataset: {}, _html: "",
    appendChild: function(c) { this.children.push(c); },
    querySelectorAll: function() { return []; }};
  Object.defineProperty(el, "innerHTML", {
    get: function() { return this._html; },
    set: function(v) { this._html = v; }});
  return el;
}
registry["progress"] = makeEl("progress");
global.$ = (id) => registry[id] || null;
global.document = {createElement: (tag) => makeEl(tag)};
global.esc = (s) => String(s).replace(/&/g, "&amp;")
  .replace(/</g, "&lt;").replace(/>/g, "&gt;");
eval(code);
let out = {};
if (scenario === "populated") {
  renderProgress({progress: {
      lessons: {total: 108, phone: 10, yes: 60, no: 20, boxed: 28},
      teach: {awaiting: 3, snapshots_waiting: 5},
      learn: {status: "training", enabled: true, nightly_text: ""}},
    ai_status: {ai_on: true, mode: "model",
      model_version: "dragon_v3", sha_verified: true},
    settings: {}});
  out = {html: $("progress").innerHTML};
} else if (scenario === "empty") {
  renderProgress({progress: {
      lessons: {total: 0, phone: 0, yes: 0, no: 0, boxed: 0},
      teach: {awaiting: 0, snapshots_waiting: 0},
      learn: {status: "signed_out", enabled: false, nightly_text: ""}},
    ai_status: {ai_on: false, mode: "motion"}, settings: {}});
  out = {html: $("progress").innerHTML};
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


class TestProgressJs(unittest.TestCase):
    def test_populated_tiles_and_lines(self):
        html = _run("populated")["html"]
        for needle in ("Lessons filed", ">108<", "From the phone app",
                       ">10<", "In the picture", ">60<", "Not there",
                       "With an outline", ">28<",
                       "Questions waiting for answers", ">3<",
                       "Snapshots waiting to teach", ">5<",
                       "Current model: version dragon_v3",
                       "fingerprint verified",
                       "training on Kaggle now",
                       "counted there, not here"):
            self.assertIn(needle, html)

    def test_phone_queue_figures_omitted(self):
        html = _run("populated")["html"]
        for banned in ("Waiting to send", "awaiting confirmation",
                       "Answers on their way", "Answers failed"):
            self.assertNotIn(banned, html)

    def test_empty_state_says_so_plainly(self):
        html = _run("empty")["html"]
        self.assertIn("No lessons filed yet", html)
        self.assertNotIn("Lessons filed", html)
        self.assertIn("not running", html)
        self.assertIn("not signed in to Kaggle", html)


if __name__ == "__main__":
    unittest.main()
