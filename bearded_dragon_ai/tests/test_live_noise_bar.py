"""Live noise bar — Audio & handling only, under the Listening line.

Placement, pinned by the owner 2026-10-26: the bar + small graph
live RIGHT THERE in the Audio & handling card, immediately under
"Listening — measuring how loud the room is.", before the
explanatory paragraph about no recording. They live inside
#audio only: no bar on the Live hero, no bar on any snapshot /
JPEG picture, no bar in Zones / Teach / Cage sections.

The bar is only a loudness display: it fills from the existing
status audio last_rms (0..~1, RMS per 0.5s, samples already
discarded by audio_listener). The graph is the last 20 tick
values (~60s at the 3s tick), drawn as plain div bars, no
library, no canvas. Nothing is played, recorded, stored, or
sent anywhere. No source-mode, video, detection, RTSP/JPEG, or
audio-capture change is made here.

Tests run on the shipped _PAGE_HTML / shipped JS, not on a copy.
No network, no HA, no camera, no audio device.
"""
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const start = script.indexOf("// Audio & handling");
const end = script.indexOf("function render(s)", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let box = {innerHTML: ""};
global.$ = (id) => id === "audio" ? box : null;
global.esc = (v) => String(v).replace(/&/g, "&amp;").replace(/</g, "&lt;");
global.fmtTime = (v) => String(v);
eval(code);
const calls = JSON.parse(process.argv[3]);
for (const c of calls) { renderAudio({audio: c}); }
console.log(JSON.stringify({html: box.innerHTML}));
"""


def _render(calls):
    """Run shipped renderAudio in node over the given status list."""
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(_DRIVER)
        driver = f.name
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(_script())
        script_path = f.name
    try:
        import json
        out = subprocess.run(
            ["node", driver, script_path, json.dumps(calls)],
            capture_output=True, text=True, timeout=30)
        self_check = out.stdout.strip()
        if out.returncode != 0 or not self_check.startswith("{"):
            raise AssertionError("node driver failed: %s %s" % (out.returncode, out.stderr))
        return json.loads(self_check)["html"]
    finally:
        os.unlink(driver)
        os.unlink(script_path)


class TestLiveNoiseBarPlacement(unittest.TestCase):
    def test_bar_lives_inside_audio_only(self):
        # Static HTML (before <script>) must contain no bar/graph:
        # the bar is injected by renderAudio into #audio only.
        static = _PAGE_HTML.split("<script>", 1)[0]
        # No bar/graph ELEMENT in static markup (the .noise-bar /
        # .noise-graph CSS rules in <style> are expected — they
        # only style the element renderAudio injects into #audio).
        self.assertIn(".noise-bar {", static)
        self.assertNotIn('id="noise-bar"', static)
        self.assertNotIn('id="noise-graph"', static)
        self.assertNotIn('class="noise-bar"', static)
        self.assertNotIn('class="noise-graph"', static)
        # Shipped JS contains exactly one bar element and one
        # graph element, both in renderAudio.
        script = _script()
        self.assertEqual(script.count('id="noise-bar"'), 1)
        self.assertEqual(script.count('id="noise-graph"'), 1)
        bar_at = script.index('id="noise-bar"')
        self.assertGreater(bar_at, script.index("function renderAudio"))
        self.assertLess(bar_at, script.index("function render(s)"))

    def test_audio_card_precedes_no_recording_paragraph(self):
        # #audio sits in the Audio & handling card, before the
        # static explanatory paragraph — so a bar inside #audio
        # is under the Listening line and before that paragraph.
        html = _PAGE_HTML
        self.assertLess(html.index("Audio & handling"), html.index('id="audio"'))
        self.assertLess(
            html.index('id="audio"'),
            html.index("no audio is recorded or stored"))

    def test_no_bar_in_hero_or_snapshot_markup(self):
        # Hero and snapshot pictures are static HTML / other
        # renderers; neither contains the noise ids.
        static = _PAGE_HTML.split("<script>", 1)[0]
        hero = static[static.index('id="hero"'):static.index("Audio & handling")]
        self.assertNotIn("noise-bar", hero)
        self.assertNotIn("noise-graph", hero)


class TestLiveNoiseBarBehaviour(unittest.TestCase):
    def _listening(self, rms):
        return {"enabled": True, "status": "listening", "last_rms": rms,
                "last_spike_at": None, "last_handling": None, "error": None}

    def test_listening_bar_under_listening_line(self):
        html = _render([self._listening(0.5)])
        self.assertIn("Listening — measuring how loud the room is.", html)
        self.assertIn('id="noise-bar"', html)
        self.assertIn('width:71%', html)  # sqrt scale: 0.5 -> 71%
        self.assertIn('id="noise-graph"', html)
        self.assertLess(html.index("Listening —"), html.index('id="noise-bar"'))
        self.assertLess(html.index("Last noise level:"), html.index('id="noise-bar"'))
        self.assertIn("Last noise level: RMS 0.50", html)

    def test_bar_scales_and_clamps(self):
        self.assertIn("width:0%", _render([self._listening(0.0)]))
        self.assertIn("width:50%", _render([self._listening(0.25)]))  # sqrt: 0.25 -> 50%
        # RMS above 1 clamps to a full bar, never wider than it.
        self.assertIn("width:100%", _render([self._listening(1.5)]))
        self.assertNotIn("width:150%", _render([self._listening(1.5)]))

    def test_graph_collects_last_twenty_ticks(self):
        calls = [self._listening(v / 20.0) for v in range(25)]
        html = _render(calls)
        graph = html[html.index('id="noise-graph"'):]
        # Count bar heights inside the graph div only: after the
        # graph opening tag, before its closing tag.
        open_end = graph.index(">") + 1
        close = graph.index("</div>", open_end)
        bars = graph[open_end:close]
        self.assertEqual(bars.count("<i "), 20)
        self.assertIn("height:100%", bars)  # last tick, clamped sqrt scale
        self.assertNotIn("height:0%", bars)  # oldest ticks dropped

    def test_graph_two_ticks(self):
        html = _render([self._listening(0.25), self._listening(0.75)])
        graph = html[html.index('id="noise-graph"'):]
        self.assertIn("height:50%", graph)  # sqrt: 0.25 -> 50%
        self.assertIn("height:87%", graph)  # sqrt: 0.75 -> 87%

    def test_spike_time_still_shown(self):
        status = self._listening(0.1)
        status["last_spike_at"] = "2026-10-26T14:20:00+00:00"
        html = _render([status])
        self.assertIn("Last loud noise:", html)
        self.assertIn('id="noise-bar"', html)

    def test_off_shows_plain_message_no_bar(self):
        html = _render([{"enabled": False, "status": "off"}])
        self.assertIn("Audio listening is off — bar shows nothing until audio is on.", html)
        self.assertNotIn("noise-bar", html)
        self.assertNotIn("noise-graph", html)

    def test_no_audio_shows_plain_message_no_bar(self):
        html = _render([{"enabled": True, "status": "no_audio"}])
        self.assertIn("The stream has no audio track, so no live noise can be heard.", html)
        self.assertNotIn("noise-bar", html)
        self.assertNotIn("noise-graph", html)

    def test_error_shows_plain_message_no_bar(self):
        html = _render([{"enabled": True, "status": "error", "error": "boom"}])
        self.assertIn("Audio is not working: boom", html)
        self.assertNotIn("noise-bar", html)
        self.assertNotIn("noise-graph", html)

    def test_listening_without_level_shows_flat_bar(self):
        # v1.12.51: listening/silent always render the bar, even with
        # no level yet — a flat 0% bar, not a missing bar.
        html = _render([{"enabled": True, "status": "listening", "last_rms": None}])
        self.assertIn("No noise level yet.", html)
        self.assertIn('id="noise-bar"', html)
        self.assertIn("width:0%", html)
        self.assertIn('id="noise-graph"', html)


if __name__ == "__main__":
    unittest.main()
