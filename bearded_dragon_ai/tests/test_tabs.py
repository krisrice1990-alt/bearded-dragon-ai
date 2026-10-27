"""Panel tab bar (v1.12.2): the top bar is a real tab bar.

The owner's complaint, from his phone screenshot of v1.12.0:
the panel was one long scrolling page and the Settings content
sat further down it — you had to scroll to find it. Now each
tab shows ONLY its own section, right under the bar, and the
camera status pill stays visible above the bar on every tab.
And the owner's correction to the first version of this build
("I don't want it to be on front page"): Settings is NOT on
the front page at all — the served page has no settings
section, and the Settings view is built only when the Settings
tab is tapped. The front page is the viewing stuff only (Live,
Presence, Teach, Zones).

Covered here, on top of the adapted tests in test_panel.py /
test_audio_handling.py:

- the bar has exactly the five tab buttons, in order, each
  wired to its pane; Live is the default visible pane;
- the served page contains NO settings markup at all (no
  settings pane, heading, form host or save message);
- the status pill lives in the header, outside every pane;
- every section id belongs to exactly one pane (nothing is
  orphaned, nothing shows on two tabs);
- the tab JavaScript actually runs (node + stub DOM, fed the
  real PanelState.status() payload): before any tap there is
  no settings pane; tapping Settings builds it, shows only
  Settings with the menus in it, and a real status refresh
  tick afterwards does NOT reset the tab — same for Teach;
  ticks before the first Settings tap do not build the pane
  and do not throw;
- the tick/render code never touches the tabs (static
  invariant: showTab is called only from the tab block and
  the button wiring).

This runs the shipped script, not a copy of it: the script
is extracted from webui._PAGE_HTML, the status payload comes
from a real PanelState. What it cannot prove — no test here
can — is a tap in a real browser on the owner's phone; that
stays a live-HA check.
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from webui import _PAGE_HTML, PanelServer, PanelState  # noqa: E402
from selfconfig import settings_fields  # noqa: E402

TABS = ["live", "presence", "teach", "zones", "settings"]

# Every content id the old scrolling page had, and the tab it
# must live under now. Live keeps the live/status sections
# (they have no tab of their own): the hero, camera status,
# Audio & handling. Snapshots was
# removed from Live in v1.12.19 — it lives in Teach only.
# Diagnostics & downloads sat in a hub on Live (v1.12.32–34);
# the logging consolidation moved every logging/report
# control into the Help & support card in Settings (built on
# demand with that pane, so its ids are not in this map).
# Presence
# holds the presence cards PLUS the sections that already
# had a matching tab (v1.12.3, owner's "main page ain't so
# congested"): Today at a glance, Events, Behaviour history,
# Feeding. Teach keeps Learning progress with it; Zones is
# its own tab. Settings is deliberately NOT here: its ids are
# not in the served page at all (see
# test_settings_not_on_the_front_page) — its pane is built on
# demand, and the node test proves it.
PANE_CONTENT = {
    "live": ["hero", "audio"],  # hub + diagnostics moved to Settings (Help & support card, logging consolidation)
    "presence": ["cards", "today", "events", "behaviour", "feeding"],
    "teach": ["teachlive", "askspot", "teachlist", "lessons",
              "teach", "teachsnaps"],
    "zones": ["zones"],
}


def _page_script():
    return _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]


class TabPageCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _page(self):
        with urllib.request.urlopen(self.base + "/", timeout=5) as resp:
            self.assertEqual(resp.status, 200)
            return resp.read().decode("utf-8")

    def _panes(self, text):
        """id -> inner HTML for each <section class="tabpane">."""
        found = {}
        for match in re.finditer(
                r'<section class="tabpane" id="tab-([a-z]+)"[^>]*>(.*?)'
                r'</section>', text, re.DOTALL):
            self.assertNotIn(match.group(1), found)
            found[match.group(1)] = match.group(2)
        return found


class TestTabBarStructure(TabPageCase):
    def test_five_tab_buttons_in_order_wired_to_panes(self):
        text = self._page()
        nav = re.search(
            r'<nav class="tabbar" id="tabbar"[^>]*>(.*?)</nav>',
            text, re.DOTALL)
        self.assertIsNotNone(nav, "tab bar nav missing")
        buttons = re.findall(
            r'<button[^>]*data-tab="([a-z]+)"[^>]*>([^<]+)</button>',
            nav.group(1))
        self.assertEqual(
            buttons,
            [("live", "Live"), ("presence", "Presence"),
             ("teach", "Teach"), ("zones", "Zones"),
             ("settings", "Settings")])
        for name, _label in buttons:
            self.assertIn(f'aria-controls="tab-{name}"', text)
        # The viewing tabs have panes in the served page.
        # Settings does not: its pane is built on demand when
        # its tab is tapped (owner's "not on the front page").
        for name in ("live", "presence", "teach", "zones"):
            self.assertIn(f'id="tab-{name}"', text)
        self.assertNotIn('id="tab-settings"', text)

    def test_live_is_default_visible_pane_only(self):
        text = self._page()
        panes = self._panes(text)
        self.assertEqual(sorted(panes),
                         ["live", "presence", "teach", "zones"])
        live_open = re.search(
            r'<section class="tabpane" id="tab-live"[^>]*>', text)
        self.assertIsNotNone(live_open)
        self.assertNotIn("hidden", live_open.group(0))
        for name in ("presence", "teach", "zones"):
            opening = re.search(
                r'<section class="tabpane" id="tab-%s"[^>]*>' % name,
                text)
            self.assertIsNotNone(opening)
            self.assertIn("hidden", opening.group(0),
                          "%s pane must start hidden" % name)
        # The Live button is the only active one on load.
        self.assertIn(
            'class="tabbtn active" id="tabbtn-live" role="tab" '
            'aria-selected="true"', text)
        for name in TABS:
            if name == "live":
                continue
            self.assertIn(
                f'id="tabbtn-{name}" role="tab" aria-selected="false"',
                text)

    def test_settings_not_on_the_front_page(self):
        # Owner's correction ("I don't want it to be on front
        # page"): the served front page has NO settings markup
        # at all — no pane, no heading, no form host, no save
        # message — not even further down to scroll to. The
        # Settings button is in the bar, and the view is built
        # when it is tapped (proven in the node test below).
        # The menu titles live in the panel script (they are
        # built by renderSettings), not in the static HTML.
        text = self._page()
        head = text.split("<script>", 1)[0]
        for marker in ('id="tab-settings"', 'id="sec-settings"',
                       'id="settings"', 'id="savemsg"'):
            self.assertNotIn(marker, head)
            self.assertNotIn(marker, text)
        self.assertIn("Camera & scanning", _page_script())

    def test_status_pill_in_header_outside_every_pane(self):
        # The camera pill ("Camera unreachable" / "Camera OK")
        # must stay visible on every tab — so it lives in the
        # header above the bar, inside no pane at all.
        text = self._page()
        self.assertLess(text.index('id="camstate"'),
                        text.index('id="tabbar"'))
        self.assertLess(text.index("</header>"),
                        text.index('id="tabbar"'))
        for name, body in self._panes(text).items():
            self.assertNotIn('id="camstate"', body,
                             "pill must not be inside the %s pane"
                             % name)

    def test_every_section_in_exactly_one_pane(self):
        text = self._page()
        panes = self._panes(text)
        for tab, ids in PANE_CONTENT.items():
            for content_id in ids:
                owners = [t for t, body in panes.items()
                          if f'id="{content_id}"' in body]
                self.assertEqual(
                    owners, [tab],
                    "%s must live in the %s pane only, found in %s"
                    % (content_id, tab, owners))
        # And the tab bar itself is sticky, so it stays at the
        # top while a long tab (Live) scrolls.
        style = text.split("<style>", 1)[1].split("</style>", 1)[0]
        tabbar = style[style.index(".tabbar {"):
                       style.index("}", style.index(".tabbar {"))]
        self.assertIn("position: sticky", tabbar)
        self.assertIn("top: 0", tabbar)
        active = style[style.index(".tabbar .tabbtn.active {"):
                       style.index("}",
                                   style.index(".tabbar .tabbtn.active {"))]
        self.assertIn("background: var(--primary-color)", active)


class TestTabScript(unittest.TestCase):
    def test_tick_and_render_never_touch_the_tabs(self):
        # The refresh tick re-renders section contents; it must
        # never switch tabs. The only showTab calls in the whole
        # script are the definition, the initial show, and the
        # button wiring — and the only "tab-" id lookup is
        # inside showTab itself. The Settings pane is built by
        # exactly one call (showTab) and renderSettings bails
        # out until its host exists, so ticks before the first
        # Settings tap cannot build it or throw on it.
        script = _page_script()
        self.assertEqual(len(re.findall(r"showTab\(", script)), 3)
        self.assertIn("function showTab(name){", script)
        self.assertIn("showTab(activeTab);", script)
        self.assertIn(
            'showTab(btn.getAttribute("data-tab"));', script)
        tick = re.search(
            r"async function tick\(\)\{.*?\n\}", script, re.DOTALL)
        self.assertIsNotNone(tick)
        self.assertNotIn("showTab", tick.group(0))
        self.assertNotIn("activeTab", tick.group(0))
        lines = [line for line in script.splitlines()
                 if '"tab-"' in line]
        self.assertEqual(lines, ['    const pane = $("tab-" + t);'])
        self.assertEqual(len(re.findall(r"activeTab", script)), 12)
        # (definition, the saved-tab restore, the assignment in
        # showTab, the call in showTab, plus eight reads in the
        # parser tab-gates: hero maybeStart, Teach parser loop,
        # Teach maybeStart, Teach render gate — reads only, so
        # a tick still never switches tabs.)
        self.assertEqual(
            len(re.findall(r"ensureSettingsPane\(", script)), 3)
        self.assertIn("function ensureSettingsPane(){", script)
        self.assertIn(
            'if (name === "settings") ensureSettingsPane();', script)
        self.assertIn('if (name === "settings") tick();', script)
        self.assertIn("const host = $(\"settings\");\n  if (!host) return;",
                      script)

    def test_live_retry_markers_in_shipped_script(self):
        # A failed live.mjpg load must retry and fall back
        # (hero: newest still frame; Teach: snapshots) —
        # the node driver proves the behaviour; this pins
        # the wiring in the source.
        script = _page_script()
        self.assertIn("liveImgFailed", script)
        self.assertIn(".onerror", script)
        self.assertIn("frameImgPending", script)
        self.assertIn("liveEndedActionable()", script)
        self.assertIn("liveEndedBackoffUntil", script)
        self.assertIn("liveImgPending", script)
        self.assertIn("LIVE_PENDING_TIMEOUT_MS", script)
        self.assertIn("armLiveImg", script)
        self.assertIn("dropLivePending", script)
        self.assertIn(
            "!liveEndedActionable() && liveDeadMs <= LIVE_DEAD_MS",
            script)
        self.assertIn("teachLiveFailed", script)
        self.assertIn("LIVE_RETRY_MS", script)

    def test_pill_rule_prefers_live_frames_over_last_cycle(self):
        # The pill must show the CURRENT frame state, not the
        # last detection cycle's verdict (owner's 14:32 log:
        # "Camera unreachable" while frames were flowing).
        # Static half of the rule — the node driver proves the
        # behaviour; this pins the ordering in the source.
        script = _page_script()
        self.assertIn("else if (s.live || frameFresh)", script)
        self.assertIn("freshStillMs", script)
        self.assertIn("last frame", script)
        pill = script[script.index('const cam = $("camstate");'):]
        self.assertLess(pill.index("s.live || frameFresh"),
                        pill.index("Camera unreachable"))
        self.assertLess(pill.index("Frozen frame"),
                        pill.index("Camera unreachable"))

    def test_tab_behaviour_in_node_with_real_status(self):        # Runs the shipped panel script in node with a stub DOM
        # and the real PanelState.status() payload: before any
        # tap there is no settings pane at all; tap Settings and
        # the pane is built, shows only Settings with the menus
        # in it, and a real tick (fetch -> render) afterwards
        # does NOT reset the tab. Same for Teach. An unknown tab
        # falls back to Live.
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp, True)
        script_path = os.path.join(tmp, "panel.js")
        with open(script_path, "w") as fh:
            fh.write(_page_script())
        status_path = os.path.join(tmp, "status.json")
        with open(status_path, "w") as fh:
            json.dump(self._real_status(), fh)
        driver_path = os.path.join(tmp, "driver.js")
        with open(driver_path, "w") as fh:
            fh.write(_DRIVER_JS)
        proc = subprocess.run(
            [node, driver_path, script_path, status_path],
            capture_output=True, text=True, timeout=60)
        self.assertEqual(proc.returncode, 0,
                         "node driver failed:\n%s\n%s"
                         % (proc.stdout, proc.stderr))
        self.assertIn("TABS-OK", proc.stdout)

    def _real_status(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        snaps = os.path.join(tmp.name, "snapshots")
        uncertain = os.path.join(tmp.name, "uncertain")
        os.makedirs(snaps)
        os.makedirs(uncertain)
        # The form enabled (real field descriptors + a save
        # callback, as in production): the status payload then
        # carries the menus, so the node run proves the built
        # Settings view actually holds them — a bare PanelState
        # would only render the read-only settings list.
        state = PanelState(
            "camera.terrarium", "model", snaps, uncertain,
            settings_fields=settings_fields(),
            on_save=lambda submitted: (True, "Settings saved."))
        return state.status()


# Node driver for test_tab_behaviour_in_node_with_real_status.
# argv: [script.js, status.json]. Stub DOM only — no browser:
# elements are plain objects with the fields/methods the panel
# script actually uses (hidden, innerHTML, classList, attributes,
# listeners, style, dataset). fetch returns the real status
# payload; setInterval is stubbed out so the process exits.
_DRIVER_JS = r"""
"use strict";
const fs = require("fs");
const vm = require("vm");
const scriptSrc = fs.readFileSync(process.argv[2], "utf8");
const STATUS = JSON.parse(fs.readFileSync(process.argv[3], "utf8"));

function check(cond, label) {
  if (!cond) {
    console.error("FAIL: " + label);
    process.exit(1);
  }
  console.log("ok: " + label);
}

class ClassList {
  constructor() { this._s = new Set(); }
  add(c) { this._s.add(c); }
  remove(c) { this._s.delete(c); }
  toggle(c, force) {
    if (force === undefined) {
      if (this._s.has(c)) this._s.delete(c); else this._s.add(c);
    } else if (force) this._s.add(c); else this._s.delete(c);
    return this._s.has(c);
  }
  contains(c) { return this._s.has(c); }
}

class FakeEl {
  constructor(id) {
    this._id = "";
    this.id = id || "";
    this._html = "";
    this._text = "";
    this.hidden = false;
    this.className = "";
    this.value = "";
    this.checked = false;
    this.style = {};
    this.dataset = {};
    this.classList = new ClassList();
    this._attrs = {};
    this._handlers = {};
    this.children = [];
    this.tagName = "DIV";
    this.parentElement = null;
  }
  get id() { return this._id; }
  set id(v) {
    this._id = v || "";
    // Register under the new id, so getElementById finds
    // elements the script builds with createElement (the
    // Settings pane) exactly like ones from the served HTML.
    if (this._id) byId[this._id] = this;
  }
  // innerHTML/textContent mirror each other loosely, like a
  // browser: esc() sets textContent and reads innerHTML, so
  // the setter must escape (otherwise every escaped label in
  // the built settings form would come out empty here).
  get innerHTML() { return this._html; }
  set innerHTML(v) {
    this._html = String(v);
    this._text = String(v).replace(/<[^>]*>/g, "");
  }
  get textContent() { return this._text; }
  set textContent(v) {
    this._text = String(v);
    this._html = String(v).replace(/&/g, "&amp;")
      .replace(/</g, "&lt;").replace(/>/g, "&gt;");
  }
  setAttribute(k, v) { this._attrs[k] = String(v); }
  getAttribute(k) { return k in this._attrs ? this._attrs[k] : null; }
  removeAttribute(k) { delete this._attrs[k]; }
  hasAttribute(k) { return k in this._attrs; }
  addEventListener(type, fn) {
    (this._handlers[type] = this._handlers[type] || []).push(fn);
  }
  removeEventListener() {}
  click() { (this._handlers.click || []).forEach(fn => fn.call(this)); }
  appendChild(c) { this.children.push(c); c.parentElement = this; return c; }
  prepend(c) { const i = this.children.indexOf(c); if (i !== -1) this.children.splice(i, 1); this.children.unshift(c); c.parentElement = this; return c; }
  insertBefore(c, ref) {
    const i = ref ? this.children.indexOf(ref) : -1;
    if (i === -1) this.children.push(c);
    else this.children.splice(i, 0, c);
    c.parentElement = this;
    return c;
  }
  removeChild(c) {
    const i = this.children.indexOf(c);
    if (i !== -1) this.children.splice(i, 1);
    return c;
  }
  // remove() detaches from the parent, like a browser — the
  // live-view code removes imgs this way (v1.12.5: whether
  // the hero keeps its live img through a transient gap is
  // only observable when remove() actually removes it).
  remove() {
    if (this.parentElement) this.parentElement.removeChild(this);
    this.parentElement = null;
  }
  focus() {}
  blur() {}
  scrollIntoView() {}
  // querySelector(All) for "img": the live-view code finds
  // the hero's current picture this way (v1.12.5: the hero
  // keeps its live img, so the query must find it — a stub
  // that always returns null would make every tick rebuild
  // the img and hide the behaviour under test). Anything
  // else still returns null / [], as before.
  querySelector(sel) {
    if (sel === "img")
      return this.children.find(c => c.tagName === "IMG") || null;
    return null;
  }
  querySelectorAll(sel) {
    if (sel === "img")
      return this.children.filter(c => c.tagName === "IMG");
    return [];
  }
  getContext() { return null; }
  getBoundingClientRect() {
    return { left: 0, top: 0, width: 100, height: 100 };
  }
  closest() { return null; }
}

const TABS = ["live", "presence", "teach", "zones", "settings"];
const VIEW_TABS = ["live", "presence", "teach", "zones"];
// The Settings view's ids: they do NOT exist until the script
// builds the pane (ensureSettingsPane). getElementById must
// return null for them before that — exactly like a real
// browser served a page without them — or the "not on the
// front page" check below would be meaningless. Every other
// id auto-creates, approximating elements the script builds
// via innerHTML in a real browser (settings form, teach rows).
const SETTINGS_IDS = ["tab-settings", "sec-settings", "settings",
                      "savemsg"];
const byId = {};
function el(id) {
  if (!byId[id]) byId[id] = new FakeEl(id);
  return byId[id];
}
function getById(id) {
  if (byId[id]) return byId[id];
  if (SETTINGS_IDS.indexOf(id) !== -1) return null;
  return el(id);
}
// The served HTML: Live pane visible, the rest hidden. There
// is deliberately NO settings pane here.
VIEW_TABS.forEach(t => {
  el("tab-" + t).hidden = (t !== "live");
});
TABS.forEach(t => {
  const btn = el("tabbtn-" + t);
  btn.setAttribute("data-tab", t);
  btn.setAttribute("aria-selected", t === "live" ? "true" : "false");
  if (t === "live") btn.classList.add("active");
});
const wrapEl = el("wrap");
const footEl = el("foot");
footEl.className = "foot";

const store = {};
const sandbox = {
  console,
  document: {
    getElementById: id => getById(id),
    querySelector: sel => {
      const m = /\[data-tab="([^"]+)"\]/.exec(sel);
      if (m) return el("tabbtn-" + m[1]);
      if (sel === ".wrap") return wrapEl;
      if (sel === ".foot") return footEl;
      return null;
    },
    querySelectorAll: sel => {
      if (sel === "[data-tab]") return TABS.map(t => el("tabbtn-" + t));
      return [];
    },
    createElement: tag => {
      const e = new FakeEl("");
      e.tagName = String(tag).toUpperCase();
      return e;
    },
    execCommand: () => false,
    body: new FakeEl("body"),
  },
  sessionStorage: {
    getItem: k => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: k => { delete store[k]; },
  },
  window: { scrollTo: () => {}, location: { hash: "" } },
  navigator: { clipboard: { writeText: async () => {} } },
  fetch: async () => ({
    ok: true,
    json: async () => JSON.parse(JSON.stringify(STATUS)),
  }),
  setInterval: () => 0,
  setTimeout: () => 0,
  clearInterval: () => {},
  clearTimeout: () => {},
  location: { hash: "" },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);

(async () => {
  vm.runInContext(scriptSrc, sandbox, { filename: "panel.js" });
  // The script's own tick() already fired at load; run one
  // more explicitly so the first render definitely landed.
  await sandbox.tick();
  const pane = t => sandbox.document.getElementById("tab-" + t);
  const btn = t => el("tabbtn-" + t);
  const visible = () => TABS.filter(t => {
    const p = pane(t);
    return p && !p.hidden;
  });
  const settingsHost = () => sandbox.document.getElementById("settings");

  check(JSON.stringify(visible()) === '["live"]',
        "initial tab is Live only");
  check(btn("live").classList.contains("active"),
        "Live button active on load");
  check(el("camstate").innerHTML.length > 0,
        "status pill rendered on Live");
  // Settings is NOT on the front page: no pane, no host, and
  // the ticks that just ran did not build one or throw.
  check(sandbox.document.getElementById("tab-settings") === null,
        "no settings pane before the Settings tab is tapped");
  check(settingsHost() === null,
        "no settings host before the Settings tab is tapped");
  check(sandbox.document.getElementById("savemsg") === null,
        "no save message before the Settings tab is tapped");

  // Tap Settings: the view is built on demand and shows only
  // Settings, with the menus in it, right under the bar.
  btn("settings").click();
  await sandbox.tick();
  check(pane("settings") !== null,
        "Settings pane built on first tap");
  check(JSON.stringify(visible()) === '["settings"]',
        "Settings tab shows only Settings");
  check(settingsHost() !== null &&
        settingsHost().innerHTML.indexOf("Camera &amp; scanning") !== -1,
        "settings menus built, starting with Camera & scanning");
  check(btn("settings").classList.contains("active") &&
        btn("settings").getAttribute("aria-selected") === "true",
        "Settings button active + aria-selected");
  check(btn("live").getAttribute("aria-selected") === "false",
        "Live button deselected");
  check(store["ad-tab"] === "settings",
        "tab choice saved to sessionStorage");
  check(el("camstate").innerHTML.length > 0,
        "status pill still present on Settings tab");

  // A real status refresh tick must NOT reset the tab.
  await sandbox.tick();
  check(JSON.stringify(visible()) === '["settings"]',
        "Settings tab survives a status refresh tick");
  check(btn("settings").classList.contains("active"),
        "Settings button still active after tick");

  // Same for Teach; leaving Settings hides its pane again.
  btn("teach").click();
  await sandbox.tick();
  check(JSON.stringify(visible()) === '["teach"]',
        "Teach tab survives a status refresh tick");
  check(pane("settings").hidden === true,
        "Settings pane hidden again off its tab");
  sandbox.showTab("bogus");
  check(JSON.stringify(visible()) === '["live"]',
        "unknown tab falls back to Live");

  // Status pill (v1.12.2): shows the CURRENT frame state, not
  // the last detection cycle's verdict. Drive render() with
  // crafted statuses and read the pill straight off.
  const pillText = () => el("camstate").innerHTML;
  const pillCase = over => {
    const st = JSON.parse(JSON.stringify(STATUS));
    Object.keys(over).forEach(k => { st[k] = over[k]; });
    sandbox.render(st);
    return pillText();
  };
  const nowMs = Date.now();
  const recent = new Date(nowMs - 5000).toISOString();
  const old = new Date(nowMs - 600000).toISOString();
  // A failed cycle must not call a flowing camera unreachable.
  check(pillCase({camera_ok: false, live: true, live_ok: true,
                  live_source: "rtsp"}).indexOf("Camera OK") !== -1,
        "pill reachable while the live stream flows (cycle failed)");
  // A fresh still frame counts too (snapshots / recent cycle).
  check(pillCase({camera_ok: false, live: false, has_frame: true,
                  frame_at: recent, stale: false})
        .indexOf("Camera OK") !== -1,
        "pill reachable on a fresh still frame (cycle failed)");
  // No fresh frame anywhere: unreachable, whatever the flag.
  check(pillCase({camera_ok: false, live: false, has_frame: true,
                  frame_at: old, stale: false})
        .indexOf("Camera unreachable") !== -1,
        "pill unreachable on a stale still frame");
  check(pillCase({camera_ok: false, live: false, has_frame: false,
                  frame_at: null}).indexOf("Camera unreachable") !== -1,
        "pill unreachable with no frame at all");
  // Frozen picture beats a flowing stream: reachable, not moving.
  check(pillCase({camera_ok: true, live: true, has_frame: true,
                  frame_at: recent, stale: true})
        .indexOf("Frozen frame") !== -1,
        "pill frozen on a stale picture");
  // Never tried yet: waiting, not unreachable.
  check(pillCase({camera_ok: null, live: false, has_frame: false,
                  frame_at: null}).indexOf("Waiting") !== -1,
        "pill waiting before the first try");
  // Tooltip carries the live state: source + last frame time.
  pillCase({camera_ok: false, live: true, has_frame: true,
            frame_at: recent});
  check(el("camstate").title.indexOf("RTSP stream") !== -1 &&
        el("camstate").title.indexOf("last frame") !== -1,
        "pill tooltip names the source and last frame time");

  // Live-view retry (v1.12.2): one failed live.mjpg load
  // used to leave the hero (and the Teach live card) broken
  // forever while frames flowed. Drive render() with
  // crafted statuses and the stub hero/teach elements.
  const heroImg = () => el("hero").children.find(c => c.style.visibility !== "hidden") || el("hero").children[0] || null;
  const heroPending = () => el("hero").children.find(c => c.style.visibility === "hidden") || null;
  // Warm design (v1.12.16): a transition warms the next picture
  // hidden while the old picture stays visible; the pending
  // picture is promoted only once it decodes. In this stub a
  // picture never decodes on its own, so each warm step below
  // simulates the decode (naturalWidth + onload) before
  // asserting the promoted picture.
  const liveSt = {live: true, live_ok: true, live_source: "rtsp",
                  camera_ok: true, has_frame: true, stale: false};
  const recent2 = new Date(Date.now() - 2000).toISOString();
  const recent3 = new Date(Date.now() - 700).toISOString();
  // Stream live: the hero shows the live img.
  pillCase(Object.assign({}, liveSt, {frame_at: recent2}));
  check(heroImg() !== null && heroImg().dataset.kind === "live" &&
        heroImg().src === "live.mjpg",
        "hero shows the live stream while it flows");
  // Teach card shows the same stream.
  check(el("teachlive").innerHTML.indexOf("live.mjpg") !== -1,
        "teach card shows the live stream while it flows");
  // Live stream stays up through a transient gap (v1.12.5):
  // the reader stalls (reconnect), live flickers false for a
  // tick — the hero must keep the SAME live img, not tear it
  // down and rebuild it, the chip must say the feed is stale,
  // and the Teach card must stay on the stream too.
  const liveEl = heroImg();
  pillCase(Object.assign({}, liveSt, {live: false, live_ok: false,
            live_mode: "snapshots", frame_at: recent3}));
  check(heroImg() === liveEl && heroImg().dataset.kind === "live" &&
        heroImg().src === "live.mjpg",
        "hero keeps the live stream through a transient gap");
  check(el("chipmode").textContent.indexOf("LIVE") === -1,
        "chip says the feed is stale while the gap lasts");
  check(el("teachlive").innerHTML.indexOf("live.mjpg") !== -1,
        "teach card keeps the live stream through a transient gap");
  // Frames resume: the same img keeps streaming, not a rebuild.
  pillCase(Object.assign({}, liveSt, {frame_at: recent3}));
  check(heroImg() === liveEl,
        "hero keeps the same live img when frames resume");
  // The load fails (a 503 from the connecting window):
  // the hero must fall back to the newest still frame,
  // and the Teach card to its snapshots picture — not sit
  // on the broken picture.
  heroImg().onerror();
  el("teachliveimg").onerror();
  pillCase(Object.assign({}, liveSt, {frame_at: recent3}));
  check(heroPending() !== null && heroPending().dataset.kind === "frame" &&
        heroPending().src.indexOf("frame.jpg") === 0,
        "hero warms a still when the live load fails");
  heroPending().naturalWidth = 640; heroPending().onload();
  check(heroImg() !== null && heroImg().dataset.kind === "frame" &&
        heroImg().src.indexOf("frame.jpg") === 0,
        "hero falls back to the newest still frame when the live load fails");
  // Teach rescue (post-v1.12.16): a failed live.mjpg load no
  // longer flips the Teach card straight to snapshots -- through
  // Ingress the plain <img> can fail while the stream is fine,
  // so the Teach parser is tried first; snapshots come only
  // after the parser also fails (proven in
  // test_teach_live_rescue.py, where the stub fetch has a body).
  check(el("teachlive").innerHTML.indexOf("live.mjpg") !== -1,
        "teach card stays live while the parser is tried after a live load fails");
  // After the retry delay both heal: the stream is tried again.
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 5100);
  pillCase(Object.assign({}, liveSt, {frame_at: recent3}));
  check(heroPending() !== null && heroPending().dataset.kind === "live" &&
        heroPending().src === "live.mjpg",
        "hero retries the live stream after the delay");
  heroPending().naturalWidth = 640;
  pillCase(Object.assign({}, liveSt, {frame_at: recent3}));
  check(heroImg() !== null && heroImg().dataset.kind === "live",
        "hero shows the live stream once the retried stream decodes");
  check(el("teachlive").innerHTML.indexOf("live.mjpg") !== -1,
        "teach card retries the live stream after the delay");
  // Hero still broken on 1.12.5 (v1.12.7): the live load fails
  // AGAIN with the same frame_at — no new scan cycle ran in
  // between, so frame_at has not changed since the first
  // fallback. The old code only assigned the still's src when
  // frame_at had changed since the last fallback, so this
  // second fallback created an img with no src at all — the
  // browser's broken-image icon, while frames flowed. The
  // hero must show a still with a real src, and the failure
  // must fall back at once (not wait for the next tick).
  heroImg().onerror();
  check(heroPending() !== null && heroPending().dataset.kind === "frame" &&
        heroPending().src.indexOf("frame.jpg") === 0,
        "hero warms a still at once when the live load fails");
  heroPending().naturalWidth = 640; heroPending().onload();
  check(heroImg() !== null && heroImg().dataset.kind === "frame" &&
        heroImg().src && heroImg().src.indexOf("frame.jpg") === 0,
        "hero falls back to a still at once when the live load fails");
  pillCase(Object.assign({}, liveSt, {frame_at: recent3}));
  check(heroImg() !== null && heroImg().dataset.kind === "frame" &&
        heroImg().src && heroImg().src.indexOf("frame.jpg") === 0,
        "hero still shows a still (with a src) on a second live failure in the same cycle");
  // The still itself can fail to load (a transient drop of
  // frame.jpg): the next tick must re-fetch it with a fresh
  // cache-buster, not leave the broken icon up. The few-ms
  // wait models the real gap between ticks — without it the
  // re-fetch's Date.now() cache-buster lands in the same
  // millisecond as the first one and the URLs compare equal.
  const stillSrc = heroImg().src;
  heroImg().onerror();
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 5);
  pillCase(Object.assign({}, liveSt, {frame_at: recent3}));
  check(heroPending() !== null && heroPending().src.indexOf("frame.jpg") === 0 &&
        heroPending().src !== stillSrc,
        "hero warms a fresh still when its own load fails");
  heroPending().naturalWidth = 640; heroPending().onload();
  check(heroImg() !== null && heroImg().dataset.kind === "frame" &&
        heroImg().src && heroImg().src.indexOf("frame.jpg") === 0 &&
        heroImg().src !== stillSrc,
        "hero re-fetches the still when its own load fails");
  // No frame at all: the hero says so in plain words, and
  // never shows a blank that looks broken.
  heroImg().onerror();
  pillCase({camera_ok: false, live: true, live_ok: true,
            live_source: "rtsp", has_frame: false, frame_at: null,
            stale: false});
  check(el("noframe").style.display !== "none",
        "hero shows the no-frame message when there is no frame");
  // Clean stream end (v1.12.9): a chunked stream ends with
  // the terminating 0-chunk, and a browser fires `load` (not
  // `error`) when a response completes cleanly — v1.12.5's
  // "the img fires onerror when the stream ends" was only
  // ever server-verified (raw socket sees EOF), never
  // browser-verified. The hero must land on the newest still,
  // never frozen — and a `load` that fires while the stream
  // is still flowing must NOT tear it down. Rebuild the live
  // stream first (the retry delay has passed).
  Atomics.wait(new Int32Array(new SharedArrayBuffer(4)), 0, 0, 5100);
  pillCase(Object.assign({}, liveSt, {frame_at: recent3}));
  check(heroImg() !== null && heroImg().dataset.kind === "live",
        "hero shows the live stream again before the clean-end checks");
  const liveEl3 = heroImg();
  // `load` fires while the status still says live (an early
  // load, or the stream ended just as the status was taken):
  // the img stays — tearing it down here would spin a reload
  // loop if `load` fires per part, and the tick's
  // dead-duration check retires it once the source is
  // confirmed dead.
  heroImg().onload();
  check(heroImg() === liveEl3 && heroImg().dataset.kind === "live",
        "hero keeps the live stream when load fires while it is live");
  // A transient gap right after: the img still stays.
  pillCase(Object.assign({}, liveSt, {live: false, live_ok: false,
            live_mode: "snapshots", frame_at: recent3}));
  check(heroImg() === liveEl3 && heroImg().dataset.kind === "live",
        "hero keeps the live stream through a gap after an early load");
  // The source truly fails and the stream ends cleanly: with
  // the status already dead, `load` falls back to the newest
  // still at once — never a frozen frame.
  heroImg().onload();
  check(heroPending() !== null && heroPending().dataset.kind === "frame" &&
        heroPending().src.indexOf("frame.jpg") === 0,
        "hero warms a still when the stream ends cleanly");
  heroPending().naturalWidth = 640; heroPending().onload();
  check(heroImg() !== null && heroImg().dataset.kind === "frame" &&
        heroImg().src && heroImg().src.indexOf("frame.jpg") === 0,
        "hero falls back to the newest still when the stream ends cleanly");

  console.log("TABS-OK");
})().catch(e => {
  console.error("DRIVER-ERROR", e && e.stack || e);
  process.exit(1);
});
"""


if __name__ == "__main__":
    unittest.main()
