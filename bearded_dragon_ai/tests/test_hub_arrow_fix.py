"""Support paragraph fix (owner, 2026-10-26): the Diagnostics &
downloads paragraph on Live showed literal "u2192" text, because
_PAGE_HTML is a raw string (r\"\"\"), so \\u2192 in the source was
never decoded to an arrow glyph — it printed as-is. Owner
clarification 13:36 NDT overrode the plain-words rewrite: do
not keep the long paragraph written out — shorten it drastically.

The fix was pinned here against the hub paragraph. The logging
consolidation (2026-10-27) removed the hub; the paragraph's
successor is the Help & support card's intro line in Settings,
so the pins moved with it — same discipline: short, plain, no
arrow, no literal escape, no step-by-step Home Assistant path
written out. (The whole visible-text class is also guarded by
test_panel_nits_fix.) Other arrows elsewhere in webui.py are
deliberately untouched.
"""
import os
import re
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _support_paragraph():
    m = re.search(r"<h2>Help &amp; support</h2>' \+\s*"
                  r"'<p class=\"sub\">(.*?)</p>'",
                  _PAGE_HTML, re.S)
    assert m, "support card paragraph missing from _PAGE_HTML"
    return m.group(1)


class TestHubArrowFix(unittest.TestCase):
    def test_support_paragraph_is_short_plain_version(self):
        self.assertEqual(
            "One tap copies a full report of how the app is "
            "running — settings, camera, checks and recent "
            "problems, with no passwords — ready to paste to "
            "your AI or attach to a bug report.",
            _support_paragraph())

    def test_support_paragraph_has_no_arrow_or_ha_path(self):
        line = _support_paragraph()
        self.assertNotIn(r"\u2192", line)
        self.assertNotIn("→", line)
        self.assertNotIn("Home Assistant", line)
        self.assertNotIn("Log tab", line)

    def test_support_card_still_intact(self):
        self.assertIn('id="support-copy"', _PAGE_HTML)
        self.assertIn('id="support-download"', _PAGE_HTML)
        self.assertIn('id="support-testconn"', _PAGE_HTML)


if __name__ == "__main__":
    unittest.main()
