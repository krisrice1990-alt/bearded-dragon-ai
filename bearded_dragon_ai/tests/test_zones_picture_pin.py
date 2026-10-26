"""Zones picture pin + AI-reference anchor (2026-10-26 17:56 live case).

Regression: tapping Zones Update picture in 1.12.42 said
"Picture updated — Picture from 2026-10-26, 5:56:14 p.m." while
the drawer still showed the 2026-10-24 17:49 snapshot, because
updateZonesPicture swapped only a client variable and the next
tick rebuilt the drawer from zones_canvas — which in HTTP-JPEG
mode is always the newest snapshot — while zonesmsg (outside
the rebuilt drawer) kept the new message. On reload it was the
Oct 24 snapshot again.

Fix, tested here:
1. Pin-live saves the frozen live frame to disk
   (zones_picture.jpg + zones_picture.json, beside the cage
   file) and status() reports it as zones_canvas "manual"
   until the next Update picture — so a tick AND a reload
   (a fresh PanelState on the same share dir) still show
   the new picture, never the Oct 24 snapshot.
2. The client pins the picture in-page (zonesLivePinned):
   renderZones on a server snapshot canvas must NOT rebuild
   the drawer on that snapshot while pinned.
3. Update picture (live branch) anchors the AI scene
   reference to the new picture AFTER the shift check runs
   against the old reference — so reference_at equals the
   new picture time, while a proposal computed from the old
   view is still on show for Confirm. Anchoring alone
   never moves a zone or cage box.
4. A snapshot update clears the saved manual picture, or
   the next tick would swap the snapshot back to it.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import cage_objects  # noqa: E402
import camera_shift  # noqa: E402
from webui import PanelState  # noqa: E402


def _frame(patch_color=(200, 50, 50)):
    arr = np.full((120, 160, 3), 40, dtype=np.uint8)
    arr[30:60, 40:80] = patch_color
    return arr


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class _LiveOk:
    source_kind = "rtsp"

    def ok(self):
        return True


def _src():
    with open(os.path.join(
            os.path.dirname(__file__), "..", "app", "webui.py"),
            encoding="utf-8") as fh:
        return fh.read()


def _extract(src, start, end):
    a = src.index(start)
    b = src.index(end, a)
    return src[a:b]


DRIVER = """
let zonesKey = "", zonesList = null, zonesActiveId = null;
let cameraShift = null;
let zonesDraft = null, zonesPending = null, zonesDirty = false;
let FORM_TOKEN = "tok";
let zonesDragging = false;
let msg = {className: "", textContent: ""};
const $ = (id) => (id === "zonesmsg" ? msg : null);
let scenario = null;
let buildSrc = null;
const calls = [];
function buildZones(){ buildSrc = zonesCanvasInfo ? zonesCanvasInfo.source : null; }
function tick(){}
global.fetch = async (url, opts) => {
  calls.push(url);
  if (url === "api/status") return {ok: true, json: async () => scenario.status};
  if (url === "liveframe.jpg") return {ok: scenario.liveOk};
  if (url === "api/camera-shift/pin-picture") return {ok: true, json: async () => ({ok: true, frame_at: scenario.frameAt})};
  if (url === "api/camera-shift/clear-picture") return {ok: true, json: async () => ({ok: true})};
  if (url === "api/camera-shift/new-picture") return {ok: true, json: async () => ({ok: true, message: "noted"})};
  if (url === "api/camera-shift/check") return {ok: true, json: async () => ({ok: true, message: scenario.checkMsg || "checked"})};
  if (url === "api/camera-shift/anchor-picture") return {ok: true, json: async () => ({ok: true, message: "AI reference updated to this new picture (" + scenario.frameAt + ")."})};
  if (url.startsWith("snapshots/")) return {ok: true};
  return {ok: false};
};
%s
(async () => {
  const out = {};
  // 1. Update picture on a live frame, server canvas = old snapshot.
  scenario = JSON.parse(process.argv[2]);
  zonesCanvasInfo = scenario.old; zonesLivePinned = false;
  await updateZonesPicture();
  out.afterUpdate = {canvas: zonesCanvasInfo, pinned: zonesLivePinned, msg: msg.textContent, buildSrc: buildSrc, calls: [...calls]};
  // 2. A tick whose server canvas is still the old snapshot.
  calls.length = 0;
  renderZones(scenario.tickStatus);
  out.afterTick = {canvas: zonesCanvasInfo, pinned: zonesLivePinned, buildSrc: buildSrc};
  // 3. A reload: fresh client, server canvas now manual.
  zonesCanvasInfo = null; zonesLivePinned = false; zonesKey = ""; zonesList = null;
  renderZones(scenario.reloadStatus);
  out.afterReload = {canvas: zonesCanvasInfo, pinned: zonesLivePinned, buildSrc: buildSrc};
  console.log(JSON.stringify(out));
})();
"""


def _run_js(scenario):
    src = _src()
    fns = "\n".join([
        _extract(src, "function fmtTime", "function ageText"),
        _extract(src, "function snapCaption", "// Live-stream retry"),
        _extract(src, "function cameraShiftKey", "let zonesMode"),
        _extract(src, "let zonesCanvasInfo", "// Zones manual picture update"),
        _extract(src, "function zonesPinnedKey", "// Zones manual picture update"),
        _extract(src, "function zonesPictureLabel", "async function updateZonesPicture"),
        _extract(src, "async function updateZonesPicture", "function hideZonesCameraWarning"),
        _extract(src, "async function refreshFormToken", "async function cameraShiftPost"),
        _extract(src, "async function noteNewPicture", "async function checkCameraShift"),
        _extract(src, "function renderZones", "function cageStatusText"),
    ])
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "driver.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(DRIVER % fns)
        out = subprocess.run(
            ["node", path, json.dumps(scenario)],
            capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


SNAP_OLD = "20261024_174911_motion.jpg"


class PicturePinServerTests(unittest.TestCase):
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

    def _pin_state(self):
        self.state._source_mode = "http_jpeg"
        self.state.update(frame=_jpeg(_frame()),
                          frame_at="2026-10-26T17:56:14-02:30",
                          stale=False)
        return self.state

    def test_pin_live_then_status_and_reload_show_manual(self):
        st = self._pin_state()
        ok, frame_at = st.zones_picture_save_live()
        self.assertTrue(ok)
        self.assertEqual(frame_at, "2026-10-26T17:56:14-02:30")
        canvas = st.status()["zones_canvas"]
        self.assertEqual(canvas["source"], "manual")
        self.assertIsNone(canvas["snapshot"])
        self.assertEqual(canvas["frame_at"], "2026-10-26T17:56:14-02:30")
        self.assertTrue(canvas["live_available"])
        self.assertEqual(st.zones_picture_bytes()[:2], b"\xff\xd8")
        # Reload: a fresh PanelState on the same share dir.
        st2 = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"))
        self.assertEqual(st2.status()["zones_canvas"], canvas)

    def test_pin_live_no_frame_is_plain_failure(self):
        ok, frame_at = self.state.zones_picture_save_live()
        self.assertFalse(ok)
        self.assertIsNone(frame_at)
        self.assertIsNone(self.state.zones_picture_info())

    def test_clear_removes_manual_canvas(self):
        st = self._pin_state()
        self.assertTrue(st.zones_picture_save_live()[0])
        self.assertTrue(st.zones_picture_clear())
        # With an old snapshot on disk, canvas falls back to it.
        with open(os.path.join(self.snaps, SNAP_OLD), "wb") as fh:
            fh.write(b"x")
        self.assertEqual(st.status()["zones_canvas"]["source"], "snapshot")

    def test_anchor_reference_moves_to_new_picture_not_old(self):
        st = self._pin_state()
        old = _frame(patch_color=(30, 200, 30))
        self.assertTrue(camera_shift.save_reference(
            self._tmp.name, old, "2026-10-26T15:50:20-02:30"))
        self.assertEqual(
            camera_shift.reference_info(self._tmp.name)["reference_at"],
            "2026-10-26T15:50:20-02:30")
        ok, frame_at = st.zones_picture_save_live()
        self.assertTrue(ok)
        ok, message = st.zones_picture_anchor_reference()
        self.assertTrue(ok)
        self.assertIn("AI reference updated", message)
        self.assertEqual(
            camera_shift.reference_info(self._tmp.name)["reference_at"],
            "2026-10-26T17:56:14-02:30")
        # Zones/boxes untouched by anchoring alone.
        self.assertEqual(st.status()["zones"], [])

    def test_anchor_without_frame_fails_plainly(self):
        ok, message = self.state.zones_picture_anchor_reference()
        self.assertFalse(ok)
        self.assertIn("AI reference NOT updated", message)


class PicturePinClientTests(unittest.TestCase):
    def test_tick_and_reload_keep_new_picture_not_oct24(self):
        old = {"source": "snapshot", "snapshot": SNAP_OLD,
               "frame_at": None, "live_available": False}
        scenario = {
            "old": old,
            "liveOk": True,
            "frameAt": "2026-10-26T17:56:14-02:30",
            "checkMsg": "Light changed since the reference (day vs night) — cannot tell if the camera moved yet.",
            "status": {"zones": [], "zones_canvas": old,
                       "frame_at": "2026-10-26T17:56:14-02:30"},
            "tickStatus": {"zones": [], "zones_canvas": old,
                           "camera_shift": None},
            "reloadStatus": {"zones": [],
                             "zones_canvas": {"source": "manual", "snapshot": None,
                                              "frame_at": "2026-10-26T17:56:14-02:30",
                                              "live_available": True},
                             "camera_shift": None},
        }
        res = _run_js(scenario)
        self.assertEqual(res["afterUpdate"]["canvas"]["source"], "manual")
        self.assertEqual(res["afterUpdate"]["canvas"]["frame_at"],
                         "2026-10-26T17:56:14-02:30")
        self.assertTrue(res["afterUpdate"]["pinned"])
        self.assertIn("Picture updated", res["afterUpdate"]["msg"])
        self.assertIn("AI reference updated", res["afterUpdate"]["msg"])
        self.assertIn("api/camera-shift/pin-picture",
                      res["afterUpdate"]["calls"])
        self.assertIn("api/camera-shift/anchor-picture",
                      res["afterUpdate"]["calls"])
        # The tick that used to revert: canvas stays manual.
        self.assertEqual(res["afterTick"]["canvas"]["source"], "manual")
        self.assertEqual(res["afterTick"]["buildSrc"], "manual")
        # Reload from server manual canvas: still manual, not Oct 24.
        self.assertEqual(res["afterReload"]["canvas"]["source"], "manual")
        self.assertEqual(res["afterReload"]["canvas"]["frame_at"],
                         "2026-10-26T17:56:14-02:30")


if __name__ == "__main__":
    unittest.main()
