"""Panel System tile: Add-on CPU (1.12.43 logger, made visible).

Owner complaint 2026-10-26: the CPU/RAM bars on the HA Info page
are Supervisor's built-in add-on metrics, present for every
add-on, NOT code from this app. The 1.12.43 logger only wrote
to the add-on log and put process_cpu_percent in
status()["system"], but the panel's System tiles rendered
PC CPU, PC CPU temp, PC memory, PC load, PC GPU only — no
Add-on CPU tile, so the logger was invisible in the panel.

Fix: ONE tile "Add-on CPU" in the existing System tiles,
from sys.process_cpu_percent, rounded %, warn (>=90, "bad")
like PC CPU, "not available" when null/undefined. No new
panel section, no new buttons, no bar/graph, and NO change
to the HA Info page — Supervisor owns that, this app cannot
put code there.

Tests run on the shipped _PAGE_HTML / shipped JS, not a copy.
No network, no HA, no camera.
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
const start = script.indexOf("const sys = s.system");
const end = script.indexOf("const sysEl", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
const systems = JSON.parse(process.argv[3]);
const out = [];
for (const sys of systems) {
  const s = {system: sys};
  let tiles = [];
  eval(code);
  out.push(tiles);
}
console.log(JSON.stringify(out));
"""


def _tiles(systems):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
        f.write(_DRIVER)
        driver = f.name
    with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False) as f:
        f.write(_script())
        script = f.name
    try:
        r = subprocess.run(["node", driver, script, json.dumps(systems)],
                           capture_output=True, text=True, timeout=30)
    finally:
        os.unlink(driver)
        os.unlink(script)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _tile(tiles, label):
    matches = [t for t in tiles if t[0] == label]
    assert len(matches) == 1, (label, tiles)
    return matches[0]


class AddonCpuTileCase(unittest.TestCase):
    def test_tile_present_once_in_shipped_js(self):
        script = _script()
        self.assertEqual(script.count('pcTile("Add-on CPU"'), 1)
        self.assertIn("sys.process_cpu_percent", script)

    def test_renders_rounded_percent(self):
        tiles = _tiles([{"cpu_percent": 12.0, "cpu_temp_c": 55.0,
                         "mem_percent": 40.0, "load1": 0.5,
                         "gpu_percent": None, "process_cpu_percent": 68.9}])[0]
        self.assertEqual(_tile(tiles, "Add-on CPU"), ["Add-on CPU", "69%", ""])

    def test_not_available_when_null_or_missing(self):
        for sys in ({"process_cpu_percent": None},
                    {}):
            tiles = _tiles([sys])[0]
            self.assertEqual(_tile(tiles, "Add-on CPU"),
                             ["Add-on CPU", "not available", "plain"])

    def test_warn_at_90_like_pc_cpu(self):
        tiles = _tiles([{"process_cpu_percent": 90.0}])[0]
        self.assertEqual(_tile(tiles, "Add-on CPU"), ["Add-on CPU", "90%", "bad"])
        tiles = _tiles([{"process_cpu_percent": 89.4}])[0]
        self.assertEqual(_tile(tiles, "Add-on CPU"), ["Add-on CPU", "89%", ""])

    def test_other_tiles_unchanged(self):
        tiles = _tiles([{"cpu_percent": 12.0, "cpu_temp_c": 55.0,
                         "mem_percent": 40.0, "load1": 0.5,
                         "gpu_percent": None, "process_cpu_percent": 50.0}])[0]
        self.assertEqual(_tile(tiles, "PC CPU"), ["PC CPU", "12%", ""])
        self.assertEqual(_tile(tiles, "PC memory"), ["PC memory", "40%", ""])
        self.assertEqual(_tile(tiles, "PC GPU"), ["PC GPU", "not used", "plain"])

    def test_node_check_clean(self):
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
            f.write(_script())
            name = f.name
        try:
            r = subprocess.run(["node", "--check", name],
                               capture_output=True, text=True, timeout=30)
        finally:
            os.unlink(name)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
