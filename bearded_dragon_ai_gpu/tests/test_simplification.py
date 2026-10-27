"""Simplification pass (v1.12.38, main-chat scope: Teach + Learn only):
front path is one tap, everything else is hidden, nothing is removed.

Front, by default: "Send to Kaggle to teach" + Advanced toggle +
signed-in status + status text + message. Everything else that was
in Teach/Learn — Kaggle sign-in form, Test login, Log out, the
separate Prepare / Start buttons, Approve / Reject / Roll back,
the explanatory paragraphs, the Diagnostics hub link — lives inside
#learn-advanced, collapsed by default (hidden attribute). Server
ids and endpoints are unchanged, so every old action still works
when Advanced is opened. learnSend is only a wrapper around the
existing Prepare then Start endpoints, in that order: it installs
nothing, approves nothing, and never calls Approve. A Prepare
failure stops before anything is sent; a Start failure is reported
plainly. Zones drawer and Diagnostics hub are NOT touched by this
pass — those belong to other chats.

Tests run on the shipped _PAGE_HTML / shipped JS, not on a copy.
No network, no HA, no Kaggle.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML  # noqa: E402


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
const start = script.indexOf("async function learnPost");
const end = script.indexOf('const learnForm', start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
let msgEl = {className: "", textContent: ""};
let advEl = {hidden: true};
let advBtn = {textContent: "Advanced", _cb: null, addEventListener: function(e, cb){ this._cb = cb; }};
let sendBtn = {addEventListener: function(e, cb){ this._cb = cb; }};
global.$ = (id) => {
  if (id === "learnmsg") return msgEl;
  if (id === "learn-advanced") return advEl;
  if (id === "learn-advanced-toggle") return advBtn;
  if (id === "learn-send") return sendBtn;
  return null;
};
global.FORM_TOKEN = "tok";
let posts = [];
let loadLearnCalls = 0;
global.loadLearn = () => { loadLearnCalls++; };
function resp(body) { return {ok: true, json: async () => JSON.parse(body)}; }
function failResp(body) { return {ok: false, json: async () => JSON.parse(body)}; }
global.fetch = async (path, opts) => {
  posts.push(path);
  if (path === "api/learn/status") {
    if (scenario === "not-signed-in") return resp(JSON.stringify({token_set: false, username: ""}));
    return resp(JSON.stringify({token_set: true, username: "exampleuser"}));
  }
  if (path === "api/learn/prepare") {
    if (scenario === "prepare-fails") return failResp(JSON.stringify({ok: false, message: "no lessons"}));
    return resp(JSON.stringify({ok: true, message: "prepared"}));
  }
  if (path === "api/learn/start") {
    if (scenario === "start-fails") return failResp(JSON.stringify({ok: false, message: "kaggle down"}));
    return resp(JSON.stringify({ok: true, message: "started"}));
  }
  throw new Error("unexpected " + path);
};
eval(code + "\n(async () => { await learnSend(); let out = {msg: msgEl.textContent, cls: msgEl.className, posts: posts, loadLearnCalls: loadLearnCalls}; if (advBtn._cb) { advBtn._cb(); out.afterFirstToggle = {hidden: advEl.hidden, text: advBtn.textContent}; advBtn._cb(); out.afterSecondToggle = {hidden: advEl.hidden, text: advBtn.textContent}; } console.log(JSON.stringify(out)); })();");
"""


class SimplificationTests(unittest.TestCase):
    def test_front_and_advanced_structure(self):
        html = _PAGE_HTML
        self.assertIn('id="learn-send"', html)
        self.assertIn("Send to Kaggle to teach", html)
        self.assertIn('id="learn-advanced-toggle"', html)
        self.assertIn('<div id="learn-advanced" hidden>', html)
        adv = html.index('<div id="learn-advanced" hidden>')
        # Front items come before Advanced; advanced items live after it.
        for fid in ("learn-send", "learn-login-status", "learn-status-text", "learnmsg"):
            self.assertLess(html.index(f'id="{fid}"'), adv, fid)
        for aid in ("learn-signin-form", "learn-test", "learn-logout",
                    "learn-prepare", "learn-start", "learn-approve",
                    "learn-reject", "learn-rollback"):
            self.assertGreater(html.index(f'id="{aid}"'), adv, aid)
        # Nothing removed: every old id is still present exactly once.
        for eid in ("learn-signin-form", "learn-prepare", "learn-start",
                    "learn-approve", "learn-reject", "learn-rollback",
                    "learn-test", "learn-logout"):
            self.assertEqual(html.count(f'id="{eid}"'), 1, eid)
        # Teach front path intact.
        self.assertIn("Teach a cage object", _script())

    def test_send_wrapper_never_approves(self):
        script = _script()
        start = script.index("async function learnSend")
        end = script.index("const learnSendBtn", start)
        fn = script[start:end]
        self.assertIn('api/learn/prepare', fn)
        self.assertIn('api/learn/start', fn)
        self.assertNotIn('api/learn/approve', fn)
        self.assertNotIn('api/learn/reject', fn)
        self.assertNotIn('api/learn/rollback', fn)
        self.assertLess(fn.index('api/learn/prepare'), fn.index('api/learn/start'))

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
        proc = subprocess.run([node, driver_path, script_path, scenario],
                              capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0, "node driver failed:\n%s\n%s" % (proc.stdout, proc.stderr))
        lines = [ln for ln in proc.stdout.splitlines() if ln.startswith("{")]
        self.assertTrue(lines, proc.stdout)
        return json.loads(lines[-1])

    def test_send_signed_in_calls_prepare_then_start(self):
        out = self._run_node("signed-in-ok")
        self.assertEqual(out["posts"], ["api/learn/status", "api/learn/prepare", "api/learn/start"])
        self.assertNotIn("api/learn/approve", out["posts"])
        self.assertEqual(out["msg"], "started")
        self.assertEqual(out["loadLearnCalls"], 1)

    def test_send_not_signed_in_stops_before_prepare(self):
        out = self._run_node("not-signed-in")
        self.assertEqual(out["posts"], ["api/learn/status"])
        self.assertIn("Sign in to Kaggle first", out["msg"])

    def test_send_prepare_failure_sends_nothing(self):
        out = self._run_node("prepare-fails")
        self.assertEqual(out["posts"], ["api/learn/status", "api/learn/prepare"])
        self.assertNotIn("api/learn/start", out["posts"])
        self.assertIn("Could not prepare your lessons", out["msg"])

    def test_send_start_failure_reports_plainly(self):
        out = self._run_node("start-fails")
        self.assertEqual(out["posts"], ["api/learn/status", "api/learn/prepare", "api/learn/start"])
        self.assertIn("Prepared, but sending failed", out["msg"])

    def test_advanced_toggle_flips_only_visibility(self):
        out = self._run_node("signed-in-ok")
        self.assertEqual(out["afterFirstToggle"], {"hidden": False, "text": "Hide advanced"})
        self.assertEqual(out["afterSecondToggle"], {"hidden": True, "text": "Advanced"})
