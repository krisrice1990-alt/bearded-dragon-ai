"""Zones drawer Update picture snapshot-fallback fix (unreleased):
on 2026-10-26, live on the legacy test PC at 1.12.36, tapping Zones Update
picture left the drawer on a 2026-10-24 motion snapshot and
labelled it "the newest snapshot", while Live showed the current
view. Root cause: updateZonesPicture trusted zones_canvas.source,
which is "live" only when live_ok (10 s freshness on the attached
live source) is true at status time -- and in HTTP-JPEG mode there
is no live source object at all -- so it fell back to the newest
motion snapshot, however old, and called that an update.
Fix, JS only, mirroring the 1.12.37 cage fix: probe liveframe.jpg
first regardless of the canvas source (freeze_live_frame serves a
current frame, including the HTTP-JPEG _frame fallback); fall back
to a snapshot only when it is a genuinely different file, labelled
honestly with its own date and a "no fresh live frame" note; and
otherwise say plainly the picture has NOT changed, without
rebuilding, without swapping a live picture back to an old
snapshot, and without touching any draft. Still a still: no
live.mjpg, no tick refresh, no auto-move of zones/objects.
The Node driver extracts the SHIPPED updateZonesPicture,
zonesPictureLabel, snapCaption and fmtTime -- not copies.
"""
import json
import os
import subprocess
import tempfile
import unittest

APP = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app"))


def _src():
    with open(os.path.join(APP, "webui.py"), encoding="utf-8") as fh:
        return fh.read()


def _extract(src, start_marker, end_marker):
    a = src.index(start_marker)
    b = src.index(end_marker, a)
    return src[a:b]


DRIVER = """
const calls = [];
let buildZonesCalls = 0;
let zonesCanvasInfo = null;
let zonesKey = "";
let zonesDraft = null, zonesPending = null, zonesDirty = false;
let zonesCameraMoved = false;
let msg = {className: "", textContent: ""};
const $ = (id) => (id === "zonesmsg" ? msg : null);
let scenario = null;
global.fetch = async (url) => {
  calls.push(url);
  if (url === "api/status") return {ok: true, json: async () => scenario.status};
  if (url === "liveframe.jpg") return {ok: scenario.liveOk};
  if (url.startsWith("snapshots/")) return {ok: scenario.snapOk};
  return {ok: false};
};
function buildZones(){ buildZonesCalls++; }
%s
const cases = JSON.parse(process.argv[2]);
(async () => {
  const out = [];
  for (const c of cases){
    scenario = c.scenario;
    zonesCanvasInfo = c.old; zonesDraft = c.draft || null;
    zonesPending = null; zonesDirty = false; zonesCameraMoved = false;
    buildZonesCalls = 0; calls.length = 0; msg = {className: "", textContent: ""};
    await updateZonesPicture();
    out.push({name: c.name, canvas: zonesCanvasInfo, msg: msg.textContent,
      cls: msg.className, builds: buildZonesCalls, calls: [...calls],
      draft: zonesDraft, moved: zonesCameraMoved});
  }
  console.log(JSON.stringify(out));
})();
"""

SNAP_OLD = "20261024_174911_motion.jpg"
SNAP_NEW = "20261026_120000_motion.jpg"


def _run(cases):
    src = _src()
    fns = "\n".join([
        _extract(src, "function fmtTime", "function ageText"),
        _extract(src, "function snapCaption", "// Live-stream retry"),
        _extract(src, "function zonesPictureLabel", "async function updateZonesPicture"),
        _extract(src, "function zonesPinnedKey", "// Zones manual picture update"),
        _extract(src, "async function updateZonesPicture",
                 "function hideZonesCameraWarning"),
    ])
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "driver.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(DRIVER % fns)
        out = subprocess.run(
            ["node", path, json.dumps(cases)],
            capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _status(canvas, frame_at=None):
    return {"zones": [], "zones_canvas": canvas, "frame_at": frame_at}


class DrawerUpdateFixTests(unittest.TestCase):
    def test_live_wins_over_old_snapshot_canvas(self):
        old = {"source": "snapshot", "snapshot": SNAP_OLD,
               "frame_at": None, "live_available": False}
        res = _run([{"name": "live", "old": old, "scenario": {
            "liveOk": True, "snapOk": True,
            "status": _status({"source": "snapshot", "snapshot": SNAP_OLD,
                               "frame_at": None, "live_available": False},
                              "2026-10-26T12:00:00-02:30")}}])[0]
        self.assertEqual(res["canvas"]["source"], "live")
        self.assertIsNone(res["canvas"]["snapshot"])
        self.assertEqual(res["builds"], 1)
        self.assertIn("Picture updated", res["msg"])
        self.assertNotIn("has NOT changed", res["msg"])
        self.assertNotIn(SNAP_OLD, res["msg"])

    def test_same_snapshot_is_not_an_update(self):
        old = {"source": "snapshot", "snapshot": SNAP_OLD,
               "frame_at": None, "live_available": False}
        res = _run([{"name": "same", "old": old, "scenario": {
            "liveOk": False, "snapOk": True,
            "status": _status({"source": "snapshot", "snapshot": SNAP_OLD,
                               "frame_at": None, "live_available": False})}}])[0]
        self.assertEqual(res["canvas"], old)
        self.assertEqual(res["builds"], 0)
        self.assertIn("has NOT changed", res["msg"])
        self.assertIn("no fresh live frame", res["msg"])
        self.assertIn("motion", res["msg"])

    def test_newer_snapshot_falls_back_honestly(self):
        old = {"source": "snapshot", "snapshot": SNAP_OLD,
               "frame_at": None, "live_available": False}
        res = _run([{"name": "newer", "old": old, "scenario": {
            "liveOk": False, "snapOk": True,
            "status": _status({"source": "snapshot", "snapshot": SNAP_NEW,
                               "frame_at": None, "live_available": False})}}])[0]
        self.assertEqual(res["canvas"]["snapshot"], SNAP_NEW)
        self.assertEqual(res["builds"], 1)
        self.assertIn("newest snapshot", res["msg"])
        self.assertIn("no fresh live frame", res["msg"])

    def test_live_picture_never_regresses_to_old_snapshot(self):
        old = {"source": "live", "snapshot": None,
               "frame_at": "2026-10-26T11:00:00-02:30", "live_available": True}
        res = _run([{"name": "regress", "old": old, "scenario": {
            "liveOk": False, "snapOk": True,
            "status": _status({"source": "snapshot", "snapshot": SNAP_OLD,
                               "frame_at": None, "live_available": False})}}])[0]
        self.assertEqual(res["canvas"], old)
        self.assertEqual(res["builds"], 0)
        self.assertIn("has NOT changed", res["msg"])


    def test_newer_snapshot_may_replace_older_live_picture(self):
        old = {"source": "live", "snapshot": None,
               "frame_at": "2026-10-24T11:00:00-02:30", "live_available": True}
        res = _run([{"name": "newerlive", "old": old, "scenario": {
            "liveOk": False, "snapOk": True,
            "status": _status({"source": "snapshot", "snapshot": SNAP_NEW,
                               "frame_at": None, "live_available": False})}}])[0]
        self.assertEqual(res["canvas"]["snapshot"], SNAP_NEW)
        self.assertEqual(res["builds"], 1)
        self.assertIn("no fresh live frame", res["msg"])

    def test_no_picture_is_plain_failure_not_update(self):
        res = _run([{"name": "none", "old": None, "scenario": {
            "liveOk": False, "snapOk": False,
            "status": _status({"source": None, "snapshot": None,
                               "frame_at": None, "live_available": False})}}])[0]
        self.assertIsNone(res["canvas"])
        self.assertEqual(res["builds"], 0)
        self.assertIn("has NOT changed", res["msg"])

    def test_draft_preserved_and_warning_set_on_live_update(self):
        old = {"source": "snapshot", "snapshot": SNAP_OLD,
               "frame_at": None, "live_available": False}
        res = _run([{"name": "draft", "old": old, "draft": {"points": [[0.1, 0.1]]},
                     "scenario": {
                         "liveOk": True, "snapOk": True,
                         "status": _status(
                             {"source": "snapshot", "snapshot": SNAP_OLD,
                              "frame_at": None, "live_available": False},
                             "2026-10-26T12:00:00-02:30")}}])[0]
        self.assertEqual(res["draft"], {"points": [[0.1, 0.1]]})
        self.assertTrue(res["moved"])
        self.assertIn("still there", res["msg"])

    def test_static_guards(self):
        src = _src()
        fn = _extract(src, "async function updateZonesPicture",
                      "function hideZonesCameraWarning")
        self.assertIn("liveframe.jpg", fn)
        self.assertNotIn("live.mjpg", fn)
        self.assertNotIn("zonesDraft = null", fn)
        self.assertNotIn("zonesPending = null", fn)
        self.assertNotIn("tick(", fn)


if __name__ == "__main__":
    unittest.main()
