"""Hub paragraph fix (owner, 2026-10-26): the Diagnostics &
downloads paragraph on Live showed literal "u2192" text, because
_PAGE_HTML is a raw string (r\"\"\"), so \\u2192 in the source was
never decoded to an arrow glyph — it printed as-is. Owner
clarification 13:36 NDT overrode the plain-words rewrite: do
not keep the long paragraph written out — shorten it drastically.

Fix pinned here, paragraph only: two short sentences — it is
the debugging/logs spot, download or copy all here, tap Run all
checks first so the bundle is current. No arrow chain, no
step-by-step Home Assistant path written out. Other arrows
elsewhere in webui.py are deliberately untouched in this job
and are listed in NOTES.md for a later owner call.
"""
import os
import re
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _hub_paragraph():
    m = re.search(r'<div class="panelbox" id="hub">\s*<p class="sub">(.*?)</p>',
                  _PAGE_HTML, re.S)
    assert m, "hub paragraph missing from _PAGE_HTML"
    return m.group(1)


class TestHubArrowFix(unittest.TestCase):
    def test_hub_paragraph_is_short_plain_version(self):
        self.assertEqual(
            "Debugging and logs for this app — download or copy "
            "them all here. Tap Run all checks first, so the bundle "
            "is current.", _hub_paragraph())

    def test_hub_paragraph_has_no_arrow_or_ha_path(self):
        hub = _hub_paragraph()
        self.assertNotIn(r"\u2192", hub)
        self.assertNotIn("→", hub)
        self.assertNotIn("Home Assistant", hub)
        self.assertNotIn("Log tab", hub)

    def test_hub_still_intact(self):
        self.assertIn('id="rundiag"', _PAGE_HTML)
        self.assertIn('id="bundle-download"', _PAGE_HTML)
        self.assertIn('id="bundle-copy"', _PAGE_HTML)


if __name__ == "__main__":
    unittest.main()
