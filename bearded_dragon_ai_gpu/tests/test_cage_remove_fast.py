"""Cage-object Remove feels slow (owner, 2026-10-27 19:30 NDT):
after tapping Remove on a cage object card, "it sits there a
while" before the card goes.

Diagnosis pinned by the code read behind these tests: the old
click handler gave NO in-flight feedback (button never disabled,
no "Removing..." state), made the card's disappearance wait for
the POST to return, and THEN waited for a whole extra full
status fetch + render (cageKey reset + tick()), because the
remove route answered only {ok, message}. PanelState.cage_remove
itself is a list edit + a small JSON persist — instant — though
its POST can wait on PanelState._lock behind PanelState.update()
holding the lock across a scan's cage check_all image work.

The fix pinned here:
- On tap the button disables, shows "Removing...", and the card
  leaves the screen at once (optimistic removal).
- The server's answer is still the word: the remove route now
  also returns the post-removal cage_objects list, and an ok
  settles the list from THAT response — no extra status fetch.
- Not-ok or a failed request restores the card (button live
  again) and shows the server's error text in the existing
  cageobjectsmsg area; a tick then reconciles with fresh status.
- A status render landing mid-flight cannot resurrect the card:
  renderCageObjects renders cageVisibleObjects() only, which
  excludes ids in cageRemovalsInFlight until the POST settles.
- cage_remove state behaviour is unchanged: unknown id is
  honestly not-ok and the object remains in state and on disk.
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
from webui import PanelServer, PanelState, _PAGE_HTML  # noqa: E402

BOX = [0.2, 0.2, 0.4, 0.4]
BOX2 = [0.5, 0.5, 0.7, 0.7]


def _frame():
    return np.full((120, 160, 3), 40, dtype=np.uint8)


def _jpeg(arr):
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="JPEG", quality=95)
    return buf.getvalue()


def _script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


class CageRemoveStateContractTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.cage_path = os.path.join(self._tmp.name, "cage_objects.json")
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=self.cage_path)
        self.state.update(frame=_jpeg(_frame()),
                          frame_at="2026-10-27T19:30:00-02:30",
                          stale=False)

    def _save_two(self):
        ok, msg = self.state.cage_save("Stick", BOX)
        self.assertTrue(ok, msg)
        ok, msg = self.state.cage_save("Rock", BOX2)
        self.assertTrue(ok, msg)
        return {o["name"]: o["id"]
                for o in self.state.status()["cage_objects"]}

    def test_cage_remove_state_contract_unchanged(self):
        ids = self._save_two()
        ok, msg = self.state.cage_remove(ids["Stick"])
        self.assertTrue(ok)
        self.assertEqual(msg, "Object forgotten.")
        remaining = self.state.status()["cage_objects"]
        self.assertEqual([o["name"] for o in remaining], ["Rock"])
        # Persisted: a reload from disk agrees.
        self.assertEqual(
            [o["name"] for o in cage_objects.load(self.cage_path)],
            ["Rock"])

    def test_cage_remove_unknown_id_is_honest_and_keeps_object(self):
        ids = self._save_two()
        ok, msg = self.state.cage_remove("no-such-id")
        self.assertFalse(ok)
        self.assertEqual(msg, "That object is already gone.")
        self.assertEqual(len(self.state.status()["cage_objects"]), 2)
        # Removing the same real id twice: second is honestly not-ok.
        ok, _msg = self.state.cage_remove(ids["Stick"])
        self.assertTrue(ok)
        ok, msg = self.state.cage_remove(ids["Stick"])
        self.assertFalse(ok)
        self.assertEqual(msg, "That object is already gone.")
        self.assertEqual(
            [o["name"] for o in self.state.status()["cage_objects"]],
            ["Rock"])


class CageRemoveHttpContractTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.cage_path = os.path.join(self._tmp.name, "cage_objects.json")
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            cage_objects_path=self.cage_path)
        self.state.update(frame=_jpeg(_frame()),
                          frame_at="2026-10-27T19:30:00-02:30",
                          stale=False)
        self.state.cage_save("Stick", BOX)
        self.state.cage_save("Rock", BOX2)
        self.ids = {o["name"]: o["id"]
                    for o in self.state.status()["cage_objects"]}
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _post_remove(self, obj_id, token=True):
        form = {"id": obj_id}
        if token:
            form["token"] = self.state.form_token
        data = urllib.parse.urlencode(form).encode()
        req = urllib.request.Request(
            self.base + "/api/cage-objects/remove", data=data,
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read())

    def test_remove_response_carries_post_removal_list(self):
        status, payload = self._post_remove(self.ids["Stick"])
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["message"], "Object forgotten.")
        # The page settles from this list alone — no status fetch.
        self.assertIn("cage_objects", payload)
        self.assertEqual(
            [o["name"] for o in payload["cage_objects"]], ["Rock"])
        self.assertEqual(payload["cage_objects"][0]["id"],
                         self.ids["Rock"])
        self.assertEqual(
            [o["name"] for o in self.state.status()["cage_objects"]],
            ["Rock"])

    def test_remove_response_unknown_id_not_ok_and_object_remains(self):
        status, payload = self._post_remove("no-such-id")
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["message"],
                         "That object is already gone.")
        # The carried list agrees with the server: nothing removed.
        self.assertEqual(len(payload["cage_objects"]), 2)
        self.assertEqual(len(self.state.status()["cage_objects"]), 2)

    def test_remove_route_still_token_guarded(self):
        status, _payload = self._post_remove(
            self.ids["Stick"], token=False)
        self.assertEqual(status, 403)
        self.assertEqual(len(self.state.status()["cage_objects"]), 2)


class CageRemovePageStaticTests(unittest.TestCase):
    def test_remove_handler_is_optimistic_with_inflight_tracking(self):
        script = _script()
        self.assertIn("cageRemovalsInFlight", script)
        self.assertIn("function cageVisibleObjects", script)
        self.assertIn('btn.textContent = "Removing\\u2026"', script)
        self.assertIn("btn.disabled = true", script)
        self.assertIn("card.parentNode.removeChild(card)", script)
        self.assertIn("delete cageRemovalsInFlight[id]", script)
        # Restore path: button live again, original label back.
        self.assertIn("btn.disabled = false", script)
        self.assertIn('btn.textContent = "Remove"', script)
        # Settle path uses the POST response's own list.
        self.assertIn("out.cage_objects", script)
        self.assertIn("cageListHtml(settled)", script)

    def test_render_filters_inflight_removals(self):
        script = _script()
        start = script.index("function renderCageObjects")
        end = script.index("function renderObjectMoveProposals", start)
        body = script[start:end]
        self.assertIn("cageVisibleObjects(", body)

    def test_remove_route_source_returns_cage_objects(self):
        with open(os.path.join(
                os.path.dirname(__file__), "..", "app", "webui.py"),
                encoding="utf-8") as fh:
            src = fh.read()
        start = src.index('elif path == "/api/cage-objects/remove":')
        end = src.index("elif path ==", start + 10)
        block = src[start:end]
        self.assertIn("state.cage_remove(", block)
        self.assertIn('"cage_objects"', block)
        self.assertIn("state.cage_objects_view()", block)

    def test_panel_js_node_check_clean(self):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        path = os.path.join(tmp, "panel.js")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(_script())
        out = subprocess.run([node, "--check", path],
                             capture_output=True, text=True, timeout=60)
        self.assertEqual(out.returncode, 0, out.stderr)


_DRIVER = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const scenario = process.argv[3];
const start = script.indexOf("function cageStableKey");
const end = script.indexOf("// Cage POST helper", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
global.esc = (s) => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;")
  .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
// cageStatusText/Class live just before the extracted slice in
// the page; stub them exactly as the cage flash tests do.
global.cageStatusText = (o) => o.status === "in_place" ? "In place"
  : o.status === "moved" ? "Moved"
  : o.status === "not_seen" ? "Not seen" : "No baseline yet";
global.cageStatusClass = (o) => o.status === "in_place" ? "ok"
  : o.status === "moved" ? "warn"
  : o.status === "not_seen" ? "err" : "";
const STICK = {id: "stick", name: "Stick", box: [0.2, 0.2, 0.4, 0.4],
  status: "in_place", moved_to: null, has_baseline: true};
const ROCK = {id: "rock", name: "Rock", box: [0.5, 0.5, 0.7, 0.7],
  status: "in_place", moved_to: null, has_baseline: true};
const BY_ID = {stick: STICK, rock: ROCK};
function makeBtn(id, card) {
  return {disabled: false, textContent: "Remove",
    _attrs: {"data-cage-remove": id}, _card: card, _click: null,
    getAttribute: function(n) { return this._attrs[n] || null; },
    addEventListener: function(t, f) { if (t === "click") this._click = f; },
    closest: function(sel) { return sel === ".card" ? this._card : null; }};
}
function makeCard(obj) {
  const card = {id: obj.id, parentNode: null, btn: null,
    get nextElementSibling() {
      if (!this.parentNode) return null;
      const sibs = this.parentNode._cards;
      const i = sibs.indexOf(this);
      return i >= 0 && i + 1 < sibs.length ? sibs[i + 1] : null;
    }};
  card.btn = makeBtn(obj.id, card);
  return card;
}
const listEl = {_cards: [], _html: "",
  get innerHTML() { return this._html; },
  set innerHTML(v) {
    this._html = v;
    this._cards.forEach(c => { c.parentNode = null; });
    this._cards = [];
    const re = /data-cage-remove="([^"]+)"/g; let m;
    while ((m = re.exec(v)) !== null) {
      const card = makeCard(BY_ID[m[1]]);
      card.parentNode = this;
      this._cards.push(card);
    }
  },
  removeChild: function(card) {
    const i = this._cards.indexOf(card);
    if (i >= 0) this._cards.splice(i, 1);
    card.parentNode = null; return card; },
  appendChild: function(card) {
    card.parentNode = this; this._cards.push(card); return card; },
  insertBefore: function(card, ref) {
    const i = this._cards.indexOf(ref);
    card.parentNode = this;
    if (i < 0) this._cards.push(card); else this._cards.splice(i, 0, card);
    return card; },
  querySelectorAll: function(sel) {
    if (sel === "[data-cage-remove]") return this._cards.map(c => c.btn);
    return []; }};
const msgEl = {className: "", textContent: ""};
global.$ = (id) => id === "cagelist" ? listEl
  : id === "cageobjectsmsg" ? msgEl : null;
global.document = {querySelectorAll: (sel) =>
  sel === "[data-cage-remove]" ? listEl._cards.map(c => c.btn) : []};
let FORM_TOKEN = "t";
let cageKey = "", cageDraft = null;
let tickCalls = 0;
global.tick = () => { tickCalls++; };
let resolveFetch = null, rejectFetch = null;
global.fetch = (path, opts) => new Promise((res, rej) => {
  resolveFetch = res; rejectFetch = rej; });
function resp(body) {
  const text = JSON.stringify(body);
  return {status: body.ok ? 200 : 400, ok: !!body.ok,
    text: async () => text, json: async () => JSON.parse(text)};
}
eval(code);
(async () => {
  listEl.innerHTML = cageListHtml([STICK, ROCK]);
  cageKey = cageStableKey([STICK, ROCK], []);
  bindCageListButtons();
  const stickBtn = listEl._cards[0].btn;
  const clickDone = stickBtn._click();
  const mid = {
    disabled: stickBtn.disabled,
    btnText: stickBtn.textContent,
    cards: listEl._cards.map(c => c.id),
    msg: msgEl.textContent,
    visible: cageVisibleObjects([STICK, ROCK]).map(o => o.id),
  };
  if (scenario === "ok") resolveFetch(resp(
    {ok: true, message: "Object forgotten.", cage_objects: [ROCK]}));
  else if (scenario === "server-fail") resolveFetch(resp(
    {ok: false, message: "That object is already gone."}));
  else if (scenario === "network-fail") rejectFetch(new Error("reset"));
  else { console.log("BAD-SCENARIO"); process.exit(2); }
  await clickDone;
  console.log(JSON.stringify({mid: mid,
    cards: listEl._cards.map(c => c.id),
    html: listEl._html,
    msg: msgEl.textContent, cls: msgEl.className,
    tickCalls: tickCalls, cageKey: cageKey,
    rockKey: cageStableKey([ROCK], []),
    visibleAfter: cageVisibleObjects([STICK, ROCK]).map(o => o.id),
    stickBtnDisabled: stickBtn.disabled,
    stickBtnText: stickBtn.textContent}));
})().catch(e => { console.log("DRIVER-ERROR " + (e && e.stack || e));
  process.exit(3); });
"""


class CageRemovePageBehaviourTests(unittest.TestCase):
    def _run_node(self, scenario):
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        script_path = os.path.join(tmp, "panel.js")
        with open(script_path, "w", encoding="utf-8") as fh:
            fh.write(_script())
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w", encoding="utf-8") as fh:
            fh.write(_DRIVER)
        proc = subprocess.run(
            [node, driver_path, script_path, scenario],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(
            proc.returncode, 0,
            "node driver failed:\n%s\n%s" % (proc.stdout, proc.stderr))
        lines = [ln for ln in proc.stdout.splitlines()
                 if ln.startswith("{")]
        self.assertTrue(lines, proc.stdout)
        return json.loads(lines[-1])

    def test_tap_removes_card_immediately_and_ok_settles_from_response(self):
        out = self._run_node("ok")
        mid = out["mid"]
        # Before the POST answers: working state + card already gone.
        self.assertTrue(mid["disabled"])
        self.assertEqual(mid["btnText"], "Removing\u2026")
        self.assertEqual(mid["cards"], ["rock"])
        self.assertEqual(mid["msg"], "Removing\u2026")
        # A tick landing now renders visible objects only: no stick.
        self.assertEqual(mid["visible"], ["rock"])
        # After ok: settled from the response list, no status tick used.
        self.assertEqual(out["cards"], ["rock"])
        self.assertIn("Rock", out["html"])
        self.assertNotIn("Stick", out["html"])
        self.assertEqual(out["msg"], "Object forgotten.")
        self.assertEqual(out["cls"], "ok")
        self.assertEqual(out["tickCalls"], 0)
        self.assertEqual(out["cageKey"], out["rockKey"])
        self.assertEqual(out["visibleAfter"], ["stick", "rock"])

    def test_server_not_ok_restores_card_with_server_error(self):
        out = self._run_node("server-fail")
        self.assertEqual(out["mid"]["cards"], ["rock"])
        # Card back, in its original place, button live again.
        self.assertEqual(out["cards"], ["stick", "rock"])
        self.assertFalse(out["stickBtnDisabled"])
        self.assertEqual(out["stickBtnText"], "Remove")
        self.assertEqual(out["msg"], "That object is already gone.")
        self.assertEqual(out["cls"], "err")
        self.assertEqual(out["tickCalls"], 1)

    def test_network_failure_restores_card_with_error(self):
        out = self._run_node("network-fail")
        self.assertEqual(out["mid"]["cards"], ["rock"])
        self.assertEqual(out["cards"], ["stick", "rock"])
        self.assertFalse(out["stickBtnDisabled"])
        self.assertEqual(out["stickBtnText"], "Remove")
        self.assertIn("panel connection dropped", out["msg"])
        self.assertEqual(out["cls"], "err")
        self.assertEqual(out["tickCalls"], 1)


if __name__ == "__main__":
    unittest.main()
