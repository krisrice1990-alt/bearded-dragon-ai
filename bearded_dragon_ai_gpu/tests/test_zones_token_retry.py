"""Save-zones "invalid form token" fix + new-picture knowing (Zones only).

Owner screenshot 2026-10-26 15:51 NDT, Zones drawer, below Save
zones, red text "invalid form token". The owner tapped Save zones
to create the camera-shift scene reference and it failed, so
zones did not save, no reference was created, and auto-move
could not propose.

Root cause: FORM_TOKEN is per-process and rotates on every app
restart, and every settings save restarts the app. saveZones()
posted to "settings" with the page's FORM_TOKEN and, on a 403
JSON {"ok": false, "message": "invalid form token"}, simply
displayed that message and stopped — no retry. cagePost (v1.12.31)
already did the right thing: refresh FORM_TOKEN from api/status
once and retry once. recoverSave() only ran on a fetch exception,
not on a 403 JSON reply, so it could not rescue this either.
The 3-second tick DOES update FORM_TOKEN in render() before
renderZones() — the early return in renderZones while a draft is
in progress does NOT stop the token update — so a stale token
here is a race / panel-unreachable-during-restart case (owner
taps Save before a successful tick after a restart/update, or
the token rotated between the last tick and the click), not a
"tick stops while drawing" bug. The fix therefore retries
instead of relying on the next tick.

Fix pinned here, both builds, JS + server:
- refreshFormToken(): api/status no-store, no render, so
  zonesList/zonesDraft/zonesPending are untouched.
- postWithTokenRetry(path, makeParams): POST, on 403 or
  "invalid form token" refresh once and retry once with a
  rebuilt body (so the retry carries the new token).
- saveZones(): refresh immediately before saving, then use
  postWithTokenRetry("settings", ...). On success zonesDirty
  is cleared and tick() runs; on failure zonesList/draft are
  NOT cleared, so the owner can retry without redrawing.
- cameraShiftPost(): same retry (check/confirm/dismiss/
  restore all go through it, so Confirm's zones_json save
  path no longer dies on a stale token either).

New-picture knowing (owner 2026-10-26 15:55 NDT, "We want new
pic there ai got know it new pic"): Update picture previously
never touched scene_reference at all — it only changed the
displayed picture and triggered a shift check against the old
scan frame. So the AI kept comparing against the Oct 24 old
view while the panel showed a new picture.
- POST /api/camera-shift/new-picture (token-guarded, via
  postWithTokenRetry): records new_picture_at server-side and
  reports whether the reference still matches it. It NEVER
  overwrites scene_reference, never moves zones/boxes, never
  clears a proposal/Undo — overwriting on Update picture would
  make old boxes look current and destroy the shift estimate.
- Zones/Cage Update picture, on a genuinely new picture only,
  calls it and appends its message to the update message.
- Save zones / re-baseline / Confirm capture a fresh reference
  and clear the pending flag; Undo clears it (old view back).
  So: Update picture = AI knows a new picture is on show;
  Save zones = AI anchors to that new picture; Check = AI
  proposes a shift against the OLD reference.
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

import numpy as np
from PIL import Image

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import PanelState, _PAGE_HTML  # noqa: E402
from config import zones_json_dumps  # noqa: E402


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


def _extract(script, start, end):
    a = script.index(start)
    b = script.index(end, a)
    return script[a:b]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const start = script.indexOf("async function refreshFormToken");
const end = script.indexOf("async function cameraShiftPost", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let FORM_TOKEN = "old-token";
let calls = [];
let statusToken = "new-token";
let statusOk = true;
global.fetch = async (url, opts) => {
  calls.push(url);
  if (url === "api/status") {
    if (!statusOk) return {ok: false};
    return {ok: true, json: async () => ({form_token: statusToken})};
  }
  if (url === "settings") {
    const body = String(opts.body);
    const tok = new URLSearchParams(body).get("token");
    if (tok === "old-token") return {status: 403, json: async () => ({ok: false, message: "invalid form token"})};
    if (tok === "new-token") return {status: 200, json: async () => ({ok: true, message: "Saved."})};
    return {status: 403, json: async () => ({ok: false, message: "invalid form token"})};
  }
  if (url === "settings-ok") {
    return {status: 200, json: async () => ({ok: true, message: "Saved."})};
  }
  throw new Error("unexpected " + url);
};
eval(code + `
(async () => {
  // Case 1: stale token, then retry with fresh token succeeds.
  let r1 = await postWithTokenRetry("settings", () => new URLSearchParams({token: FORM_TOKEN, _form: "zones", zones_json: "[]"}));
  let out1 = {status: r1.status, ok: r1.out.ok, token: FORM_TOKEN, calls: [...calls]};
  // Case 2: fresh token first time — no status fetch at all.
  calls.length = 0; FORM_TOKEN = "new-token";
  let r2 = await postWithTokenRetry("settings-ok", () => new URLSearchParams({token: FORM_TOKEN}));
  let out2 = {status: r2.status, ok: r2.out.ok, calls: [...calls]};
  // Case 3: status fetch fails — retry still happens with old token, returns the 403.
  calls.length = 0; FORM_TOKEN = "old-token"; statusOk = false;
  let r3 = await postWithTokenRetry("settings", () => new URLSearchParams({token: FORM_TOKEN}));
  let out3 = {status: r3.status, ok: r3.out.ok, token: FORM_TOKEN};
  console.log(JSON.stringify([out1, out2, out3]));
})();`);
"""


def _run_node():
    script_path = None
    with tempfile.TemporaryDirectory() as td:
        script_path = os.path.join(td, "panel.js")
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(_script())
        driver_path = os.path.join(td, "driver.js")
        with open(driver_path, "w", encoding="utf-8") as fh:
            fh.write(_DRIVER)
        proc = subprocess.run(
            ["node", driver_path, script_path],
            capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    import json
    return json.loads(proc.stdout)


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


class TokenRetryTests(unittest.TestCase):
    def test_js_retry_refreshes_token_and_retries_once(self):
        out1, out2, out3 = _run_node()
        # Stale -> status refresh -> retry with new token -> Saved.
        self.assertEqual(out1["status"], 200)
        self.assertTrue(out1["ok"])
        self.assertEqual(out1["token"], "new-token")
        self.assertEqual(out1["calls"], ["settings", "api/status", "settings"])
        # Fresh first time: no status fetch, one call only.
        self.assertEqual(out2["calls"], ["settings-ok"])
        self.assertTrue(out2["ok"])
        # Status unreachable: retry still happens, 403 is returned honestly.
        self.assertEqual(out3["status"], 403)
        self.assertFalse(out3["ok"])
        self.assertEqual(out3["token"], "old-token")

    def test_save_zones_uses_retry_and_preserves_draft_on_failure(self):
        script = _script()
        fn_start = script.index("async function saveZones()")
        fn_end = script.index("async function tick()", fn_start)
        fn = script[fn_start:fn_end]
        self.assertIn("refreshFormToken()", fn)
        self.assertIn('postWithTokenRetry("settings"', fn)
        # No draft loss on the retry path: saveZones only clears
        # zonesDirty on ok, never assigns zonesList/zonesDraft null.
        self.assertNotIn("zonesList = null", fn)
        self.assertNotIn("zonesDraft = null", fn)
        self.assertNotIn("zonesPending = null", fn)

    def test_camera_shift_post_uses_retry(self):
        script = _script()
        fn_start = script.index("async function cameraShiftPost")
        fn_end = script.index("async function checkCameraShift", fn_start)
        fn = script[fn_start:fn_end]
        self.assertIn("postWithTokenRetry", fn)
        self.assertNotIn('fetch(path, {method: "POST"', fn)

    def test_update_picture_notes_new_picture(self):
        script = _script()
        self.assertIn("api/camera-shift/new-picture", script)
        self.assertIn("noteNewPicture", script)
        fn = script[script.index("async function updateZonesPicture"):
                    script.index("function hideZonesCameraWarning")]
        self.assertIn("noteNewPictureAndCheck", fn)
        self.assertNotIn("tick(", fn)
        cage_fn = script[script.index("async function updateCagePicture"):
                         script.index("function renderCageObjects", script.index("async function updateCagePicture"))]
        self.assertIn("noteNewPicture", cage_fn)


class NewPictureServerTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        snaps = os.path.join(self._tmp.name, "snapshots")
        uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(snaps)
        os.makedirs(uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", snaps, uncertain,
            cage_objects_path=os.path.join(self._tmp.name, "cage.json"),
            on_save=lambda s: (True, "Settings saved (test)."))
        rng = np.random.default_rng(3)
        self.frame = (rng.random((180, 320, 3)) * 255).astype(np.uint8)

    def _anchor(self):
        self.state.update(frame=_jpeg(self.frame),
                          frame_at="2026-10-26T01:00:00-02:30",
                          stale=False)
        ok, msg = self.state.save_settings(
            {"zones_json": zones_json_dumps(
                [{"id": "basking", "name": "Basking", "classic": "basking",
                  "shape": "rect", "points": [[0.55, 0.05], [0.95, 0.45]]}])})
        self.assertTrue(ok, msg)

    def test_new_picture_without_reference_does_not_create_one(self):
        ok, msg = self.state.camera_shift_new_picture("2026-10-26T12:00:00-02:30")
        self.assertTrue(ok)
        self.assertIn("no reference yet", msg)
        self.assertIn("Save zones once", msg)
        view = self.state.camera_shift_view()
        self.assertFalse(view["has_reference"])
        self.assertEqual(view["new_picture_at"], "2026-10-26T12:00:00-02:30")
        self.assertTrue(view["reference_stale"])

    def test_new_picture_with_old_reference_reports_stale_not_overwrite(self):
        self._anchor()
        ok, msg = self.state.camera_shift_new_picture("2026-10-26T12:00:00-02:30")
        self.assertTrue(ok)
        self.assertIn("reference is still from", msg)
        self.assertIn("2026-10-26T01:00:00-02:30", msg)
        view = self.state.camera_shift_view()
        # Reference itself is untouched — only the pending flag moved.
        self.assertEqual(view["reference_at"], "2026-10-26T01:00:00-02:30")
        self.assertTrue(view["reference_stale"])
        self.assertEqual(view["new_picture_at"], "2026-10-26T12:00:00-02:30")

    def test_save_zones_anchors_and_clears_pending(self):
        self._anchor()
        self.state.camera_shift_new_picture("2026-10-26T12:00:00-02:30")
        self.assertTrue(self.state.camera_shift_view()["reference_stale"])
        self.state.update(frame=_jpeg(self.frame),
                          frame_at="2026-10-26T12:00:00-02:30",
                          stale=False)
        ok, msg = self.state.save_settings(
            {"zones_json": zones_json_dumps(
                [{"id": "basking", "name": "Basking", "classic": "basking",
                  "shape": "rect", "points": [[0.55, 0.05], [0.95, 0.45]]}])})
        self.assertTrue(ok, msg)
        view = self.state.camera_shift_view()
        self.assertEqual(view["reference_at"], "2026-10-26T12:00:00-02:30")
        self.assertIsNone(view["new_picture_at"])
        self.assertFalse(view["reference_stale"])


if __name__ == "__main__":
    unittest.main()
