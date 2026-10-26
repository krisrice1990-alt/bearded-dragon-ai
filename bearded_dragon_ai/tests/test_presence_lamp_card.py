"""v1.12.26: heating_lamp presence card removed from the panel only.

Owner request (2026-10-26, clarified): "heating lamp / Not seen /
Last seen — can you get rid of that", then "you have no way to
put the settings in there so get rid of it" — i.e. NO settings
toggle for tracked classes, just hard-remove the card.

Scope, verified in the 1.12.25 code:
- Presence cards are rendered in webui.py from s.classes (model
  classes bearded_dragon + heating_lamp), one card per class with
  Present/Not seen + "Last seen <time>".
- There is NO user-facing tracked-classes setting to use instead:
  "No classes tracked" in reports is just the status classes list
  being empty, not a setting. config.yaml has no tracked-classes
  option, and none was added here.
- Panel-only: heating_lamp stays a model class (learn.py CLASSES),
  detection, MQTT, presence logic, lamp-alone-never-asks, lessons
  and Learn are untouched. Only the Presence-tab card list filters
  it out. Presence-change events history is untouched (history,
  not a card).
"""

import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
APP = os.path.join(HERE, "..", "app")
WEBUI = os.path.join(APP, "webui.py")


def _webui():
    with open(WEBUI, encoding="utf-8") as fh:
        return fh.read()


class LampCardTests(unittest.TestCase):
    def test_cards_filter_out_heating_lamp(self):
        src = _webui()
        self.assertIn(
            's.classes.filter(c => c.name !== "heating_lamp").map',
            src,
            "Presence cards must filter heating_lamp out before mapping",
        )

    def test_filter_expression_behaviour(self):
        """Run the exact filter expression shipped in webui.py in node."""
        src = _webui()
        m = re.search(
            r's\.classes\.filter\((c => c\.name !== "heating_lamp")\)',
            src,
        )
        self.assertIsNotNone(m, "filter expression not found in webui.py")
        expr = m.group(1)
        driver = (
            "const s = {classes: ["
            "{name: 'bearded_dragon', present: true, confidence: 0.9, last_seen: 'x'},"
            "{name: 'heating_lamp', present: false, confidence: null, last_seen: null}"
            "]};\n"
            "const kept = s.classes.filter(%s).map(c => c.name);\n"
            "if (JSON.stringify(kept) !== JSON.stringify(['bearded_dragon'])) {"
            "  console.error('kept=' + JSON.stringify(kept)); process.exit(1);"
            "}\nconsole.log('ok: only bearded_dragon card remains');\n" % expr
        )
        with tempfile.NamedTemporaryFile(
            "w", suffix=".js", delete=False
        ) as fh:
            fh.write(driver)
            path = fh.name
        try:
            r = subprocess.run(
                ["node", path], capture_output=True, text=True, timeout=30
            )
        finally:
            os.unlink(path)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_model_still_has_heating_lamp(self):
        # v1.12.34: the MERGED registry in learn.py drops
        # heating_lamp (dragon + cage objects); the RUNNING
        # model labelmap in model_download.py still lists it,
        # because the running v1/v3 model still outputs lamp.
        with open(os.path.join(APP, "learn.py"), encoding="utf-8") as fh:
            learn = fh.read()
        self.assertNotIn('"heating_lamp"',
                         learn.split("CLASSES =")[1].split("]")[0])
        self.assertIn('"bearded_dragon"', learn)
        with open(os.path.join(APP, "model_download.py"),
                  encoding="utf-8") as fh:
            download = fh.read()
        self.assertIn("1 heating_lamp", download)

    def test_no_tracked_classes_setting_added(self):
        with open(
            os.path.join(HERE, "..", "config.yaml"),
            encoding="utf-8",
        ) as fh:
            cfg = fh.read()
        self.assertNotIn("tracked_classes", cfg)
        self.assertNotIn("display_classes", cfg)
        src = _webui()
        self.assertNotIn("tracked_classes", src)

    def test_status_still_emits_both_classes(self):
        # PanelState.status builds classes from self._present unchanged;
        # the filter lives only in the JS card renderer, not in status().
        src = _webui()
        status_block = src[src.index("def status(self) -> dict:"):]
        status_block = status_block[: status_block.index("events = list(")]
        self.assertIn("for name in self._present", status_block)
        self.assertNotIn("heating_lamp", status_block)


if __name__ == "__main__":
    unittest.main()
