"""Small "Latest frame" badge tests.

Owner request (corrected by tap after an earlier misread
shrunk the PICTURE — that build is superseded): it is the
"Latest frame" TAG — the dark pill at the top-right of
the Live tab's hero picture — that should be small so it
does not block the view. The picture itself stays exactly
the size it is.

The pill is the .chip component. It renders ONLY on the
hero (the Teach live card and snapshot views do not use
it), as two pills sharing one style: left = status dot +
camera name (#chipcam), right = the mode pill
(#chipmode). #chipmode's texts, all set in setHero:
"Latest frame", "Snapshots", and in live mode "● LIVE",
"● LIVE · RTSP stream", "● LIVE · Home Assistant
camera". (Staleness honesty lives in the hero-meta line
and the camera row, not on this pill.)

The change is CSS-only, on the shared component so both
pills match: padding 6px 12px → 2px 8px, gap 7px → 5px,
line-height 1.25, font-size 12.5px → 12px — roughly
half the old footprint (about 30px tall → about 19px).
The text deliberately stays AT the panel's 12px
legibility floor (a shipped redesign test pins the page
minimum at 12.0px): the shrink comes from the padding,
not the letters, so every state stays readable. The
status dot keeps its own 8px size,
the corner anchoring (top/left/right 12px) is unchanged,
and NOTHING else moves: picture, detection boxes and
labels keep their shipped sizes (pinned below — the
label and hero pins also guard against the superseded
picture-shrink leaking into this build).
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
WEBUI = ROOT / "app" / "webui.py"


def _page():
    text = WEBUI.read_text(encoding="utf-8")
    start = text.index('_PAGE_HTML = r"""') + len('_PAGE_HTML = r"""')
    end = text.index('"""', start)
    return text[start:end]


def _rule(page, selector):
    m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", page)
    assert m, selector
    return m.group(1)


class SmallBadgeTest(unittest.TestCase):
    def test_chip_is_small(self):
        rule = _rule(_page(), ".chip")
        self.assertIn("font-size: 12px", rule)
        self.assertIn("padding: 2px 8px", rule)
        self.assertIn("gap: 5px", rule)
        self.assertIn("line-height: 1.25", rule)
        self.assertNotIn("12.5px", rule)
        self.assertNotIn("6px 12px", rule)

    def test_dot_and_anchoring_unchanged(self):
        page = _page()
        dot = _rule(page, ".chip .dot")
        self.assertIn("width: 8px", dot)
        self.assertIn("height: 8px", dot)
        self.assertIn(".chip.left { left: 12px; }", page)
        self.assertIn(".chip.right { right: 12px; }", page)
        self.assertIn("top: 12px", _rule(page, ".chip"))

    def test_picture_and_detection_overlays_unchanged(self):
        page = _page()
        # The picture keeps its shipped sizing...
        self.assertIn(".hero img { width: 100%; display: block; }",
                      page)
        self.assertIn("min-height: 200px", _rule(page, ".hero"))
        # ...and the superseded picture-shrink is NOT here.
        self.assertNotIn("max-width: 256px", page)
        # Detection labels keep their shipped size.
        label = _rule(page, ".detlabel")
        self.assertIn("font-size: 12px", label)
        self.assertIn("padding: 3px 10px", label)

    def test_badge_sits_at_the_top_of_the_picture(self):
        # Owner addition: "Put on top feed" — the tag
        # belongs at the TOP of the feed picture. Audit of
        # the shipped panel: the badge renders ONLY on the
        # hero, and both pills are already top-anchored
        # (top:12px in the shared rule, corners at 12px);
        # the mode pill shown in the report is the top-right
        # one. Nothing needed moving — these pins keep it
        # at the top and keep the badge off surfaces that
        # never had it.
        page = _page()
        rule = _rule(page, ".chip")
        self.assertIn("top: 12px", rule)
        self.assertNotIn("bottom", rule)
        # Exactly two badge pills exist in the page — the
        # hero's pair. The Teach live card and every other
        # surface render no badge (and gain none).
        self.assertEqual(page.count('class="chip'), 2)

    def test_badge_markup_and_states_still_render(self):
        page = _page()
        self.assertIn(
            '<span class="chip left"><span class="dot"></span>'
            '<span id="chipcam">camera</span></span>', page)
        self.assertIn(
            '<span class="chip right" id="chipmode">'
            'Latest frame</span>', page)
        # Every text the mode pill can show.
        for text in ("Latest frame", "Snapshots", "● LIVE",
                     "● LIVE · RTSP stream",
                     "● LIVE · Home Assistant camera"):
            self.assertIn(text, page)


if __name__ == "__main__":
    unittest.main()
