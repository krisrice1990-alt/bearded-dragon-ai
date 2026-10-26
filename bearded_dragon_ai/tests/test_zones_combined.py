"""Combined Zones update: simplification (Zones only), full-size
drawing pictures (Zones drawer + Cage only, NOT Teach), Zones lamp
cleanup. Pins all previous markers intact, so a combined push
cannot silently drop auto-move, hub wording, drag, or update-picture
fixes. Panel strings only + cage_objects.py text; no camera, HA, or Kaggle.
"""
import os
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _cage_objects_text():
    here = os.path.dirname(__file__)
    with open(os.path.join(here, "..", "app", "cage_objects.py")) as f:
        return f.read()


class CombinedZonesTests(unittest.TestCase):
    # 1. Simplification, Zones part only: simple first, advanced tucked away
    def test_zones_simple_first_and_advanced_toggle(self):
        self.assertIn("Simple: tap a zone name, drag a rectangle on the picture, then Save zones.", _PAGE_HTML)
        self.assertIn("zonesadvancedtoggle", _PAGE_HTML)
        self.assertIn("Show advanced", _PAGE_HTML)
        self.assertIn("Hide advanced", _PAGE_HTML)
        self.assertIn('id="zonesadvanced"', _PAGE_HTML)
        # Advanced hidden by default (display:none branch in the code)
        self.assertIn('style="display:none"', _PAGE_HTML)
        # Core function still present, not removed by simplification
        self.assertIn("Save zones", _PAGE_HTML)
        self.assertIn("Update picture", _PAGE_HTML)

    def test_cage_simple_first_and_advanced_toggle(self):
        self.assertIn("Simple: drag a box on the picture, name it, then Save object.", _PAGE_HTML)
        self.assertIn("cageadvancedtoggle", _PAGE_HTML)
        self.assertIn('id="cageadvanced"', _PAGE_HTML)
        self.assertIn("Save object", _PAGE_HTML)
        self.assertIn("Check objects", _PAGE_HTML)
        self.assertIn("Re-baseline all cage objects", _PAGE_HTML)

    # 2. Full-size drawing picture, Zones + Cage only
    def test_full_size_drawing_pictures(self):
        self.assertIn("drawing-full", _PAGE_HTML)
        self.assertIn(".zonewrap img.drawing-full", _PAGE_HTML)
        self.assertIn("object-fit: contain", _PAGE_HTML)
        # Both drawing pictures carry the full-size class
        self.assertIn('id="zonewrap"><img class="drawing-full"', _PAGE_HTML)
        self.assertIn('id="cagewrap"><img class="drawing-full"', _PAGE_HTML)
        # Tap-to-enlarge: button + enlarged state, both pictures
        self.assertIn("Enlarge picture", _PAGE_HTML)
        self.assertIn("Close enlarged picture", _PAGE_HTML)
        self.assertIn("drawing-enlarged", _PAGE_HTML)
        self.assertIn(".zonewrap.drawing-enlarged", _PAGE_HTML)

    # 3. Lamp, Zones part only
    def test_zones_lamp_mentions_removed(self):
        text = _cage_objects_text()
        self.assertNotIn("lamp", text.lower())
        # Owner names for real cage things are still there as examples
        self.assertIn("Water bowl", text)

    # Previous markers intact
    def test_previous_markers_intact(self):
        for needle in [
            "Debugging and logs for this app",
            "Rectangle ready",
            "has not changed",
            "Confirm moved view",
            "Undo last auto-move",
            "Check if camera moved",
            "api/camera-shift/confirm",
            "api/camera-shift/restore",
        ]:
            self.assertIn(needle, _PAGE_HTML, needle)


if __name__ == "__main__":
    unittest.main()
