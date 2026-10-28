"""Zones manual picture update (v1.12.36): the Zones picture is a
STILL, never auto-refreshed by the tick and never a live stream.
The owner taps Update picture and the drawer re-renders on the
newest picture at that moment — newest snapshot, or the current
live frame frozen at tap time — with its time shown, so a daytime
picture at night is visibly replaced, not silently relabelled.
Camera-move recovery is one tap per step: redraw zones, then
re-baseline all cage objects (boxes never move by themselves).
Nothing here deletes, moves, or renames a zone or cage object,
and detection / toggles / Learn / Live / Teach / MQTT /
suggester behaviour is untouched (zones + objects lists are
identical before and after every operation below).
"""
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import cage_objects  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

BOX = [0.2, 0.2, 0.4, 0.4]
BOX2 = [0.6, 0.1, 0.8, 0.3]
SNAP_DAY = "20261025_120000_bearded_dragon.jpg"
SNAP_NIGHT = "20261026_043700_bearded_dragon.jpg"


class _LiveOk:
    source_kind = "rtsp"

    def ok(self):
        return True


def _frame(patch_box=None, patch_color=(200, 50, 50)):
    arr = np.full((120, 160, 3), 40, dtype=np.uint8)
    if patch_box is not None:
        h, w = arr.shape[:2]
        x1, y1, x2, y2 = patch_box
        arr[int(y1 * h):int(y2 * h), int(x1 * w):int(x2 * w)] = patch_color
    return arr


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _src():
    with open(os.path.join(
            os.path.dirname(__file__), "..", "app", "webui.py"),
            encoding="utf-8") as fh:
        return fh.read()


def _fn(src, name, end_marker):
    start = src.index("function %s" % name)
    end = src.index(end_marker, start)
    return src[start:end]


class ZonesCanvasTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"))

    def _write_snap(self, name):
        with open(os.path.join(self.snaps, name), "wb") as fh:
            fh.write(b"not-a-jpeg-but-a-file")

    def test_live_canvas_carries_current_frame_time(self):
        # Night frame time, not the daytime snapshot: the panel
        # must be able to show the owner the picture changed.
        self.state.attach_live(_LiveOk())
        self.state.update(frame=_jpeg(_frame(BOX)),
                          frame_at="2026-10-26T04:37:00-02:30",
                          stale=False)
        canvas = self.state.status()["zones_canvas"]
        self.assertEqual(canvas["source"], "live")
        self.assertIsNone(canvas["snapshot"])
        self.assertEqual(canvas["frame_at"], "2026-10-26T04:37:00-02:30")
        self.assertTrue(canvas["live_available"])

    def test_snapshot_canvas_picks_newest_not_daytime(self):
        # Daytime snapshot on disk, then a night one: a manual
        # refresh must offer the night one, never fall back to
        # the old daytime picture while a newer one exists.
        self._write_snap(SNAP_DAY)
        self._write_snap(SNAP_NIGHT)
        canvas = self.state.status()["zones_canvas"]
        self.assertEqual(canvas["source"], "snapshot")
        self.assertEqual(canvas["snapshot"], SNAP_NIGHT)
        self.assertFalse(canvas["live_available"])
        # Honest time: the snapshot time lives in its name, so
        # frame_at is NOT dressed up with a newer frame time.
        self.assertIsNone(canvas["frame_at"])

    def test_no_picture_canvas_is_plain_none(self):
        canvas = self.state.status()["zones_canvas"]
        self.assertEqual(canvas["source"], None)
        self.assertIsNone(canvas["snapshot"])
        self.assertFalse(canvas["live_available"])


class RebaselineAllTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        snaps = os.path.join(self._tmp.name, "snapshots")
        uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(snaps)
        os.makedirs(uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", snaps, uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"))

    def _two_objects(self):
        self.state.update(frame=_jpeg(_frame(BOX)),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        self.assertTrue(self.state.cage_save("Water bowl", BOX)[0])
        self.assertTrue(self.state.cage_save("Branch", BOX2)[0])

    def test_rebaseline_all_uses_latest_frame_boxes_unchanged(self):
        self._two_objects()
        zones_before = self.state.status()["zones"]
        before = self.state.status()["cage_objects"]
        # Camera moved / new view: a different frame entirely.
        # 2026-10-26 19:05 missed-move rule: the new frame is
        # solid green with no patch in it at all, so the AI
        # cannot confirm either object — it must NOT
        # re-baseline the old boxes from it and claim
        # "boxes did not move". Baselines are preserved.
        self.state.update(frame=_jpeg(_frame(None, (20, 180, 90))),
                          frame_at="2026-10-26T04:37:00-02:30",
                          stale=False)
        ok, message = self.state.cage_rebaseline_all()
        self.assertTrue(ok, message)
        self.assertIn("Could not tell", message)
        self.assertNotIn("Re-remembered", message)
        after = self.state.status()["cage_objects"]
        self.assertEqual(len(after), 2)
        # Same ids, names, boxes — and the SAME baselines:
        # nothing was re-learned from the object-free frame.
        for b, a in zip(before, after):
            self.assertEqual(a["id"], b["id"])
            self.assertEqual(a["name"], b["name"])
            self.assertEqual(a["box"], b["box"])
            self.assertTrue(a["has_baseline"])
        self.assertEqual(self.state.status()["zones"], zones_before)

    def test_rebaseline_all_no_frame_changes_nothing(self):
        self._two_objects()
        fresh = PanelState(
            "camera.terrarium", "model",
            os.path.join(self._tmp.name, "snapshots"),
            os.path.join(self._tmp.name, "uncertain"),
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"))
        # No frame ever fed to the fresh state, no objects either.
        ok, _m = fresh.cage_rebaseline_all()
        self.assertFalse(ok)

    def test_rebaseline_all_no_objects_is_plain_refusal(self):
        self.state.update(frame=_jpeg(_frame(BOX)),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        ok, message = self.state.cage_rebaseline_all()
        self.assertFalse(ok)
        self.assertIn("No cage objects", message)

    def test_rebaseline_all_endpoint_token_guarded(self):
        self._two_objects()
        server = PanelServer(self.state, 0)
        server.start()
        self.addCleanup(server.stop)
        base = f"http://127.0.0.1:{server.port}"
        # No token -> refused, objects untouched.
        data = urllib.parse.urlencode({}).encode()
        req = urllib.request.Request(
            base + "/api/cage-objects/rebaseline-all", data=data,
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertNotEqual(code, 200)
        data = urllib.parse.urlencode(
            {"token": self.state.form_token}).encode()
        req = urllib.request.Request(
            base + "/api/cage-objects/rebaseline-all", data=data,
            method="POST")
        with urllib.request.urlopen(req, timeout=5) as resp:
            payload = json.loads(resp.read())
        self.assertTrue(payload["ok"], payload)
        # Flat red test patches cannot be template-confirmed
        # (uniform patch, NCC 0), so the honest outcome is
        # "could not tell", baseline preserved — not a
        # "boxes did not move" claim.
        self.assertIn("Could not tell", payload["message"])


class PanelJsTests(unittest.TestCase):
    def test_update_picture_button_warning_and_time(self):
        src = _src()
        self.assertIn('id="zoneupdatepic"', src)
        self.assertIn("Update picture", src)
        self.assertIn("function updateZonesPicture", src)
        self.assertIn("function zonesPictureLabel", src)
        self.assertIn("Camera moved?", src)
        self.assertIn("Re-baseline all cage objects", src)
        self.assertIn('"api/cage-objects/rebaseline-all"', src)
        self.assertIn('id="cageupdatepic"', src)
        self.assertIn("function cageRebaselineAll", src)
        # The update is manual only: tick/renderZones never call it.
        self.assertEqual(src.count("updateZonesPicture"), 2,
                         "updateZonesPicture must appear only as its "
                         "definition and its button binding")

    def test_zones_is_still_a_still_not_a_stream_no_auto_refresh(self):
        src = _src()
        zones_fn = _fn(src, "buildZones()", "function renderZones")
        self.assertNotIn("live.mjpg", zones_fn,
                         "Zones drawer must never become a live stream")
        render_fn = _fn(src, "renderZones(s)", "function cageStatusText")
        self.assertIn("if (zonesDirty || zonesDraft || zonesPending"
                      " || zonesNameDraft)",
                      render_fn,
                      "tick must still leave an in-progress Zones "
                      "drawing alone")
        self.assertIn("if (key === zonesKey) return;", render_fn,
                       "tick must still skip a rebuild when nothing changed")

    def test_panel_js_node_check_clean(self):
        if not shutil.which("node"):
            self.skipTest("node not available")
        src = _src()
        start = src.index("<script>")
        end = src.index("</script>", start)
        with tempfile.TemporaryDirectory() as td:
            path = os.path.join(td, "panel.js")
            with open(path, "w", encoding="utf-8") as fh:
                fh.write(src[start + len("<script>"):end])
            out = subprocess.run(["node", "--check", path],
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)


if __name__ == "__main__":
    unittest.main()
