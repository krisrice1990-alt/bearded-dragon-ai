"""Cage save failure (owner screenshot 2026-10-26 02:43 NDT): Zones ->
Cage objects, drew "Rock", tapped Save object, panel showed
"Save failed - check the panel and try again."

That message was ONLY the catch(e) path in saveCageObject: fetch threw
or r.json() threw, so the real reason was hidden and a save that had
succeeded server-side stayed hidden (tick() never ran on catch).

Root cause pinned here: the cage/object-suggest POSTs were the ONLY
absolute "/api/..." fetches in the panel. Every other panel fetch is
relative ("api/status", "settings", "answer"). Under HA Ingress the
panel lives at /api/hassio_ingress/<token>/, so an absolute "/api/..."
resolves to HA core, not the add-on - the reply is not the add-on's
JSON, r.json() throws, and the generic catch fires. A stale token
cannot be the generic catch on its own: the server answers 403 with
JSON {"message": "invalid form token"}, which r.json() would show.
A frame=None save also cannot be it: cage_save returns 400 JSON
"No picture yet", which would show as that message.

These tests pin the fix: relative paths, JSON-safe parsing with the
real HTTP status, one token-stale retry, and a list refresh after a
lost reply so a saved object is not hidden.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
// Extract only cagePost + refreshCageList + saveCageObject.
const start = script.indexOf("async function cagePost");
const end = script.indexOf("async function saveZones", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
// Stub DOM / globals.
let msgEl = {className: "", textContent: ""};
let cageDraft = [0.2, 0.2, 0.4, 0.4];
let cageNameDraft = "Rock";
let cageKey = "old";
let FORM_TOKEN = "old-token";
let fetched = [];
let rendered = null;
global.$ = (id) => {
  if (id === "cageobjectsmsg") return msgEl;
  if (id === "cagename") return {value: "Rock"};
  return null;
};
global.render = (s) => { rendered = s; };
global.sleepMs = (ms) => new Promise(r => setTimeout(r, ms));
let statusCalls = 0;
function resp(status, body) {
  return {status: status, ok: status >= 200 && status < 300,
          text: async () => body,
          json: async () => JSON.parse(body)};
}
global.fetch = async (path, opts) => {
  fetched.push(path);
  if (scenario === "nonjson") {
    if (path === "api/status") return resp(200, JSON.stringify(
      {cage_objects: [], form_token: "old-token"}));
    return resp(404, "<html>Not Found</html>");
  }
  if (scenario === "saved-but-lost") {
    if (path === "api/cage-objects/save") throw new Error("reset");
    if (path === "api/status") return resp(200, JSON.stringify(
      {cage_objects: [{name: "Rock", status: "in_place"}],
       form_token: "old-token"}));
    throw new Error("unexpected " + path);
  }
  if (scenario === "token-stale") {
    if (path === "api/status") return resp(200, JSON.stringify(
      {cage_objects: [], form_token: "new-token"}));
    if (path === "api/cage-objects/save") {
      // First call uses the old token, second the refreshed one.
      const calls = fetched.filter(p => p === "api/cage-objects/save").length;
      if (calls === 1) return resp(403, JSON.stringify(
        {ok: false, message: "invalid form token"}));
      return resp(200, JSON.stringify({ok: true, message: "Remembered."}));
    }
    throw new Error("unexpected " + path);
  }
  if (scenario === "restart-then-saved") {
    if (path === "api/cage-objects/save") throw new Error("reset");
    if (path === "api/status") {
      statusCalls++;
      if (statusCalls <= 2) throw new Error("panel restarting");
      return resp(200, JSON.stringify(
        {cage_objects: [{name: "Rock", status: "in_place"}],
         form_token: "old-token"}));
    }
    throw new Error("unexpected " + path);
  }
  throw new Error("unknown scenario");
};
// Expose the extracted functions' globals to eval scope.
eval(code + "\n(async () => { await saveCageObject(); " +
  "console.log(JSON.stringify({msg: msgEl.textContent, cls: msgEl.className, " +
  "fetched: fetched, token: FORM_TOKEN, draft: cageDraft, " +
  "rendered: rendered})); })();");
"""


class CageSaveFixTests(unittest.TestCase):
    def test_no_absolute_cage_fetches(self):
        script = _script()
        for path in ("api/cage-objects/save", "api/cage-objects/rebaseline",
                     "api/cage-objects/remove", "api/object-suggest/check"):
            self.assertIn('"%s"' % path, script)
            self.assertNotIn('"/%s"' % path, script)
        self.assertIn("async function cagePost", script)
        self.assertIn("refreshCageList", script)
        self.assertIn("recoverCageSave", script)
        self.assertIn("checking if it landed", script)
        self.assertIn("did not return JSON", script)
        self.assertIn("panel connection dropped", script)
        self.assertIn("is in the list now", script)
        self.assertIn("zonesPendingName", script)

    def _run_node(self, scenario):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        script_path = os.path.join(tmp, "panel.js")
        with open(script_path, "w") as fh:
            fh.write(_script())
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w") as fh:
            fh.write(_DRIVER)
        proc = subprocess.run(
            [node, driver_path, script_path, scenario],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         "node driver failed:\n%s\n%s" % (proc.stdout, proc.stderr))
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
        self.assertTrue(lines, proc.stdout)
        return json.loads(lines[-1])

    def test_nonjson_reply_shows_http_status_and_keeps_draft(self):
        out = self._run_node("nonjson")
        self.assertIn("did not return JSON", out["msg"])
        self.assertIn("404", out["msg"])
        self.assertEqual(out["fetched"][0], "api/cage-objects/save")
        # Draft retained so the owner does not have to re-draw.
        self.assertIsNotNone(out["draft"])

    def test_saved_but_lost_reply_is_found_in_list(self):
        out = self._run_node("saved-but-lost")
        self.assertIn("is in the list now", out["msg"])
        self.assertEqual(out["cls"], "ok")
        self.assertIsNone(out["draft"])

    def test_token_stale_retries_once_with_refreshed_token(self):
        out = self._run_node("token-stale")
        self.assertEqual(out["token"], "new-token")
        self.assertEqual(
            out["fetched"].count("api/cage-objects/save"), 2)
        self.assertIn("Remembered", out["msg"])

    def test_restart_poll_finds_saved_object(self):
        out = self._run_node("restart-then-saved")
        self.assertIn("is in the list now", out["msg"])
        self.assertEqual(out["cls"], "ok")
        self.assertIsNone(out["draft"])


if __name__ == "__main__":
    unittest.main()
