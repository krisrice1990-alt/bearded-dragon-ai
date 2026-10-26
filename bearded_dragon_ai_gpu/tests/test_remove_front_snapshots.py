"""v1.12.19: Snapshots gallery removed from the Live tab only.

The gallery already lives in a training spot (Teach, teachsnaps,
with Teach buttons), so the owner asked for it off the front
page (Live tab). Teach snapshots and snapshot saving are
untouched: this test proves Live has no Snapshots section,
Teach still does, the JS renders only teachsnaps, and the
event-snapshot saver is still present in main.py.
"""
import os
import re
import sys
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _panes(text):
    found = {}
    for m in re.finditer(
            r'<section class="tabpane" id="tab-([a-z]+)"[^>]*>(.*?)'
            r'</section>', text, re.DOTALL):
        found[m.group(1)] = m.group(2)
    return found


class TestRemoveFrontSnapshots(unittest.TestCase):
    def test_live_pane_has_no_snapshots_section(self):
        panes = _panes(_PAGE_HTML)
        self.assertIn("live", panes)
        self.assertNotIn('id="snaps"', panes["live"])
        self.assertNotIn("<h2>Snapshots</h2>", panes["live"])

    def test_teach_pane_still_has_snapshots_gallery(self):
        panes = _panes(_PAGE_HTML)
        self.assertIn("teach", panes)
        self.assertIn('id="teachsnaps"', panes["teach"])
        self.assertIn("<h2>Snapshots</h2>", panes["teach"])

    def test_js_renders_only_teachsnaps(self):
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn('teachsnaps', script)
        self.assertNotIn('$("snaps")', script)

    def test_snapshot_saving_untouched(self):
        main_path = os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "app", "main.py"))
        with open(main_path, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("def _save_snapshot", src)
        self.assertIn("snapshots/", _PAGE_HTML)


if __name__ == "__main__":
    unittest.main()

import json as _json
import tempfile as _tempfile

import feedback as _feedback
from webui import PanelState as _PanelState


class TestTaughtSnapshotsLeaveQueue(unittest.TestCase):
    """v1.12.19: the Teach gallery is a to-teach queue.

    A snapshot taught (yes/no/boxed, filed through /answer)
    leaves the gallery list — immediately on the next status
    tick, and persistently on reload — while its file stays
    on disk and new motion snapshots keep arriving into the
    list. Untaught snapshots stay until taught.
    """

    SNAP_OLD = "20261024_174913_bearded_dragon.jpg"
    SNAP_MID = "20261024_174854_bearded_dragon.jpg"
    SNAP_NEW = "20261024_175943_bearded_dragon.jpg"

    def setUp(self):
        self._tmp = _tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        self.feedback_root = os.path.join(self._tmp.name, "feedback")
        for d in (self.snaps, self.uncertain, self.feedback_root):
            os.makedirs(d)
        self.state = _PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=self.feedback_root)
        for name in (self.SNAP_OLD, self.SNAP_MID):
            with open(os.path.join(self.snaps, name), "wb") as fh:
                fh.write(b"\xff\xd8snap")

    def _write_verdict(self, source_frame, verdict="boxed"):
        path = os.path.join(self.feedback_root, "verdicts.jsonl")
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(_json.dumps({
                "ts": "2026-10-24T18:00:00-02:30",
                "source_frame": source_frame,
                "verdict": verdict,
                "stored_as": "/tmp/lesson.jpg"}) + "\n")

    def test_taught_snapshot_disappears_and_untaught_stays(self):
        self._write_verdict(
            os.path.join(self.snaps, self.SNAP_OLD), "boxed")
        status = self.state.status()
        self.assertEqual(status["snapshots"], [self.SNAP_MID])
        self.assertEqual(status["snapshot_count"], 1)
        self.assertEqual(status["snapshot_total"], 2)
        self.assertEqual(status["taught_snapshot_count"], 1)
        # File kept on disk, still servable — only the queue
        # list excludes it.
        self.assertTrue(os.path.isfile(
            os.path.join(self.snaps, self.SNAP_OLD)))
        self.assertIsNotNone(self.state.snapshot_bytes(self.SNAP_OLD))

    def test_prefixed_taught_snapshot_also_disappears_on_reload(self):
        # Pre-fix taught: lesson filed before v1.12.19, snapshot
        # still on disk. A fresh PanelState (reload) must also
        # exclude it, because exclusion is derived from the
        # verdicts index, not from any new per-save flag.
        self._write_verdict(
            os.path.join(self.snaps, self.SNAP_OLD), "yes")
        fresh = _PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=self.feedback_root)
        self.assertEqual(fresh.status()["snapshots"], [self.SNAP_MID])

    def test_teaching_via_real_filing_path_removes_from_queue(self):
        path = os.path.join(self.snaps, self.SNAP_MID)
        _feedback.record_verdict(
            path, "yes", self.feedback_root, remove_source=False)
        self.assertTrue(os.path.isfile(path))
        self.assertEqual(
            self.state.status()["snapshots"], [self.SNAP_OLD])

    def test_new_snapshot_after_teaching_still_appears(self):
        # Queue, not archive: taught leaves, new motion
        # snapshots keep filling the list.
        self._write_verdict(
            os.path.join(self.snaps, self.SNAP_OLD), "boxed")
        with open(os.path.join(self.snaps, self.SNAP_NEW), "wb") as fh:
            fh.write(b"\xff\xd8snap")
        self.assertEqual(
            self.state.status()["snapshots"],
            [self.SNAP_NEW, self.SNAP_MID])

    def test_unmatched_lesson_does_not_hide_anything(self):
        # Corrupt index line, missing source, and a live/uncertain
        # lesson must never hide a snapshot on a guess.
        self._write_verdict("not-json{", "boxed")
        self._write_verdict("/tmp/uncertain_20261024-113000_0.30.jpg", "no")
        self._write_verdict("", "yes")
        status = self.state.status()
        self.assertEqual(
            status["snapshots"], [self.SNAP_OLD, self.SNAP_MID])
        self.assertEqual(status["taught_snapshot_count"], 0)

    def test_snapshot_timestamp_caption_still_present(self):
        # Same fixed camera: pictures look alike, so the
        # timestamp under each picture is what proves which
        # is new. The caption function must still render it.
        from webui import _PAGE_HTML as _HTML
        script = _HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertIn("snapCaption", script)
        self.assertIn("toLocaleString", script)
