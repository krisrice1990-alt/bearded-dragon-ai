"""Audio bar fix (v1.12.51) — bar/graph must actually move.

Owner 2026-10-26 22:29 NDT, Live 1.12.50 on the legacy test PC: silent state
showed only text + "RMS 0.0002", NO bar, NO graph. Root causes, both
fixed here:
1. renderAudio built the bar ONLY in the listening branch and
   cleared the history in silent/no_audio/error — silent therefore
   showed no bar at all, exactly when sound went quiet.
2. The old linear scale round(rms*100) was flat for near-silence:
   0.004 -> 0%, 0.0002 -> 0%, so even a present bar never moved.
Fix: bar+graph render in listening AND silent (silent keeps its
history, flat near-zero bar, graph still ticking), sqrt display
scale audioNoisePct (0.0002->1%, 0.0030->5%, 0.005->7%, 0.08->28%,
0.5->71%, 1.0->100%), spike-threshold marker at 28% (RMS 0.08),
RMS shown to 4 decimals. Off / no-track / error stay plain text,
no bar, saying why. No recording change: samples discarded as before.
Tests run on shipped _PAGE_HTML / shipped JS, no network/HA/camera.
"""
import json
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
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(_DRIVER); driver = f.name
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(_script()); script_path = f.name
    try:
        out = subprocess.run(["node", driver, script_path, json.dumps(calls)],
                             capture_output=True, text=True, timeout=30)
        if out.returncode != 0 or not out.stdout.strip().startswith("{"):
            raise AssertionError("node driver failed: %s %s" % (out.returncode, out.stderr))
        return json.loads(out.stdout.strip())["html"]
    finally:
        os.unlink(driver); os.unlink(script_path)


def _st(status, rms):
    return {"enabled": True, "status": status, "last_rms": rms,
            "last_spike_at": None, "last_handling": None, "error": None}


class TestAudioBarFix(unittest.TestCase):
    def test_silent_shows_bar_and_graph_not_text_only(self):
        # The exact 1.12.50 owner case: silent, RMS 0.0002.
        html = _render([_st("silent", 0.0002)])
        self.assertIn("Audio is silent", html)
        self.assertIn("RMS 0.0002", html)
        self.assertIn('id="noise-bar"', html)
        self.assertIn('id="noise-graph"', html)
        self.assertIn("width:1%", html)

    def test_bar_moves_with_real_rms(self):
        self.assertIn("width:1%", _render([_st("listening", 0.0002)]))
        self.assertIn("width:5%", _render([_st("listening", 0.0030)]))
        self.assertIn("width:7%", _render([_st("listening", 0.005)]))
        self.assertIn("width:28%", _render([_st("listening", 0.08)]))
        self.assertIn("width:30%", _render([_st("listening", 0.09)]))
        self.assertIn("width:71%", _render([_st("listening", 0.5)]))

    def test_threshold_marker_and_rms_4_decimals(self):
        html = _render([_st("listening", 0.08)])
        self.assertIn("noise-threshold", html)
        self.assertIn("left:28%", html)
        self.assertIn("RMS 0.0800", html)
        self.assertIn("Noise-spike threshold RMS 0.0800", html)

    def test_silent_graph_updates_tick_by_tick(self):
        calls = [_st("silent", 0.0002)] * 3 + [_st("listening", 0.09)]
        html = _render(calls)
        graph = html[html.index('id="noise-graph"'):]
        open_end = graph.index(">") + 1
        bars = graph[open_end:graph.index("</div>", open_end)]
        self.assertEqual(bars.count("<i "), 4)
        self.assertEqual(bars.count("height:1%"), 3)
        self.assertIn("height:30%", bars)

    def test_plain_states_still_no_bar(self):
        self.assertNotIn("noise-bar", _render([{"enabled": False, "status": "off"}]))
        html = _render([{"enabled": True, "status": "no_audio"}])
        self.assertIn("no audio track", html)
        self.assertNotIn("noise-bar", html)
        html = _render([{"enabled": True, "status": "error", "error": "boom"}])
        self.assertIn("Audio is not working: boom", html)
        self.assertNotIn("noise-bar", html)


if __name__ == "__main__":
    unittest.main()
