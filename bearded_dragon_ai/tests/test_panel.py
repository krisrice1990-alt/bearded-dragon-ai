"""Sidebar panel: PanelState data behaviour + HTTP surface.

The panel is read-only by construction apart from its two
token-guarded writes (see app/webui.py): these tests pin the
state bookkeeping, the snapshot/uncertain serving refusals
(traversal can never escape the directory a name is resolved in),
and the HTTP contract (GET plus POST /settings and POST /answer
under the per-boot form token; everything else 405; unknown
paths 404).
"""
import json
import os
import re
import socket
import sys
import tempfile
import unittest
from unittest import mock
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from rtsp_source import RtspSource  # noqa: E402
from selfconfig import OPTION_KINDS, SelfConfigWriter, settings_fields  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

SNAP_A = "20261024_113052_bearded_dragon.jpg"
SNAP_B = "20261024_120510_bearded_dragon.jpg"


class FakeLiveSource:
    """Live-source stand-in with the RtspSource face:
    latest()/ok()/failed()/acquire()/release().

    latest() mirrors the real source: it returns the newest
    frame and only advances the sequence when a NEW frame
    arrives (frames are popped from the queue one at a time,
    then the last one keeps being returned)."""

    source_kind = "rtsp"

    def __init__(self, frames=(), ok=True):
        self._frames = list(frames)
        self._ok = ok
        self._latest = None
        self._seq = 0

    def latest(self):
        if self._frames:
            self._latest = self._frames.pop(0)
            self._seq += 1
        return self._latest, self._seq

    def ok(self):
        return self._ok

    def failed(self):
        return not self._ok

    def acquire(self):
        return True

    def release(self):
        pass


class PanelStateCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain)

    def write_snap(self, name, body=b"\xff\xd8snap"):
        with open(os.path.join(self.snaps, name), "wb") as fh:
            fh.write(body)


class TestPanelState(PanelStateCase):
    def test_initial_status(self):
        status = self.state.status()
        self.assertEqual(status["camera_entity"], "camera.terrarium")
        self.assertEqual(status["mode"], "model")
        self.assertIsNone(status["camera_ok"])
        self.assertFalse(status["has_frame"])
        self.assertIsNone(status["frame_at"])
        self.assertEqual(status["classes"], [])
        self.assertEqual(status["events"], [])
        self.assertEqual(status["snapshots"], [])
        self.assertEqual(status["snapshot_count"], 0)
        self.assertEqual(status["uncertain_waiting"], 0)

    def test_update_status_roundtrip(self):
        self.state.set_meta(scan_interval_s=10.0, confidence_threshold=0.45)
        self.state.update(
            frame=b"\xff\xd8frame",
            frame_at="2026-10-24T11:30:52-02:30",
            present={"bearded_dragon": True, "cat": False},
            confidence={"bearded_dragon": 0.9, "cat": None},
            last_seen={"bearded_dragon": "2026-10-24T11:30:52-02:30"},
            camera_ok=True,
            stale=False,
            failures_today=2,
        )
        status = self.state.status()
        self.assertTrue(status["has_frame"])
        self.assertEqual(status["frame_at"], "2026-10-24T11:30:52-02:30")
        self.assertEqual(self.state.frame(), b"\xff\xd8frame")
        self.assertTrue(status["camera_ok"])
        self.assertEqual(status["failures_today"], 2)
        self.assertEqual(status["meta"]["scan_interval_s"], 10.0)
        classes = {c["name"]: c for c in status["classes"]}
        self.assertEqual(set(classes), {"bearded_dragon", "cat"})
        self.assertTrue(classes["bearded_dragon"]["present"])
        self.assertAlmostEqual(classes["bearded_dragon"]["confidence"], 0.9)
        self.assertEqual(
            classes["bearded_dragon"]["last_seen"], "2026-10-24T11:30:52-02:30")
        self.assertFalse(classes["cat"]["present"])
        self.assertIsNone(classes["cat"]["confidence"])
        self.assertIsNone(classes["cat"]["last_seen"])

    def test_update_carries_hwaccel(self):
        # Video decode (v1.11.0, old hardware): the worker
        # reports which decode the RTSP source uses, and
        # whether VA-API failed and fell back to CPU.
        status = self.state.status()
        self.assertEqual(status["hwaccel"], "cpu")
        self.assertFalse(status["vaapi_fallback"])
        self.state.update(hwaccel="vaapi", vaapi_fallback=False)
        status = self.state.status()
        self.assertEqual(status["hwaccel"], "vaapi")
        self.assertFalse(status["vaapi_fallback"])
        self.state.update(hwaccel="cpu", vaapi_fallback=True)
        status = self.state.status()
        self.assertEqual(status["hwaccel"], "cpu")
        self.assertTrue(status["vaapi_fallback"])

    def test_camera_failure_update_keeps_frame(self):
        self.state.update(frame=b"\xff\xd8frame", camera_ok=True)
        self.state.update(camera_ok=False, failures_today=3)
        status = self.state.status()
        self.assertFalse(status["camera_ok"])
        self.assertEqual(status["failures_today"], 3)
        self.assertTrue(status["has_frame"])

    def test_events_newest_first_and_snapshot_basename(self):
        self.state.add_event(
            "appeared", "bearded_dragon", "2026-10-24T11:30:52-02:30",
            snapshot="/share/animal_detector/snapshots/" + SNAP_A)
        self.state.add_event(
            "disappeared", "bearded_dragon", "2026-10-24T12:05:10-02:30")
        events = self.state.status()["events"]
        self.assertEqual(len(events), 2)
        self.assertEqual(events[0]["kind"], "disappeared")
        self.assertEqual(events[0]["class"], "bearded_dragon")
        self.assertIsNone(events[0]["snapshot"])
        self.assertEqual(events[1]["kind"], "appeared")
        self.assertEqual(events[1]["snapshot"], SNAP_A)

    def test_snapshots_listing_excludes_non_snapshots(self):
        self.write_snap(SNAP_A)
        self.write_snap(SNAP_B)
        self.write_snap("notes.txt")
        os.makedirs(os.path.join(self.snaps, "20261024_130000_dir.jpg"))
        status = self.state.status()
        # Newest first; the .txt file and the directory are excluded.
        self.assertEqual(status["snapshots"], [SNAP_B, SNAP_A])
        self.assertEqual(status["snapshot_count"], 2)
        self.assertEqual(self.state.snapshots(limit=1), [SNAP_B])

    def test_snapshot_bytes_and_traversal_refusals(self):
        self.write_snap(SNAP_A, b"\xff\xd8real")
        self.assertEqual(self.state.snapshot_bytes(SNAP_A), b"\xff\xd8real")
        self.assertIsNone(self.state.snapshot_bytes("../" + SNAP_A))
        self.assertIsNone(self.state.snapshot_bytes("..%2f" + SNAP_A))
        self.assertIsNone(self.state.snapshot_bytes(".." + SNAP_A))
        self.assertIsNone(self.state.snapshot_bytes("/etc/passwd"))
        self.assertIsNone(self.state.snapshot_bytes(""))
        # Well-formed name that simply does not exist.
        self.assertIsNone(
            self.state.snapshot_bytes("20260101_000000_bearded_dragon.jpg"))

    def test_uncertain_count(self):
        for name in ("uncertain_20261024-113000_0.30.jpg",
                     "uncertain_20261024-113100_0.31.jpg",
                     "other.jpg"):
            with open(os.path.join(self.uncertain, name), "wb") as fh:
                fh.write(b"x")
        self.assertEqual(self.state.status()["uncertain_waiting"], 2)

    def test_live_defaults_off(self):
        status = self.state.status()
        self.assertFalse(status["live"])
        self.assertFalse(status["live_ok"])
        self.assertFalse(self.state.has_live())
        self.assertEqual(self.state.live_latest(), (None, 0))

    def test_live_attached_mirrors_source(self):
        source = FakeLiveSource(frames=[b"\xff\xd8L1"], ok=True)
        self.state.attach_live(source)
        status = self.state.status()
        self.assertTrue(status["live"])
        self.assertTrue(status["live_ok"])
        self.assertTrue(self.state.has_live())
        self.assertEqual(self.state.live_latest(), (b"\xff\xd8L1", 1))

    def test_live_attached_not_ok(self):
        # RTSP-only (v1.11.0): "live" is the EFFECTIVE flag —
        # the source is attached but failing, so the page shows
        # stills, not a feed: live and live_ok are both False.
        self.state.attach_live(FakeLiveSource(ok=False))
        status = self.state.status()
        self.assertTrue(status["live_source"] is not None)
        self.assertFalse(status["live"])
        self.assertFalse(status["live_ok"])

    def test_live_stream_url_never_in_status(self):
        # RTSP-only (v1.11.0): the URL is a credential — the
        # real RtspSource holds it for ffmpeg only, and the
        # panel status must never carry it (or its password).
        # The source is not started here: no ffmpeg spawns.
        url = "rtsp://user:secretpass@192.0.2.10:554/stream1"
        source = RtspSource(url, audio_enabled=False)
        self.state.attach_live(source)
        payload = json.dumps(self.state.status())
        self.assertNotIn("secretpass", payload)
        self.assertNotIn(url, payload)
        status = self.state.status()
        # The source is attached but never started, so no
        # frames arrive: live/live_ok are both False — the
        # URL is still nowhere in the status.
        self.assertFalse(status["live"])
        self.assertFalse(status["live_ok"])

    def test_missing_directories_are_empty(self):
        state = PanelState(
            "camera.terrarium", "motion",
            os.path.join(self._tmp.name, "nope"),
            os.path.join(self._tmp.name, "alsonope"))
        status = state.status()
        self.assertEqual(status["snapshots"], [])
        self.assertEqual(status["snapshot_count"], 0)
        self.assertEqual(status["uncertain_waiting"], 0)
        self.assertIsNone(state.snapshot_bytes(SNAP_A))


class TestPanelHttp(PanelStateCase):
    def setUp(self):
        super().setUp()
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_index_page(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertIn(b"Bearded Dragon Detector", body)

    def test_status_json(self):
        self.state.update(
            present={"bearded_dragon": True},
            confidence={"bearded_dragon": 0.9}, camera_ok=True)
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertEqual(payload["camera_entity"], "camera.terrarium")
        self.assertIn("classes", payload)
        self.assertIn("events", payload)
        self.assertEqual(payload["classes"][0]["name"], "bearded_dragon")

    def test_health_returns_bare_ok(self):
        # Watchdog probe (audit H1, v1.12.9): unauthenticated,
        # bare "ok" — no state, no settings, nothing to leak.
        code, body = self.fetch("/health")
        self.assertEqual(code, 200)
        self.assertEqual(body, b"ok")

    def test_frame_404_then_200_exact_bytes(self):
        code, _ = self.fetch("/frame.jpg")
        self.assertEqual(code, 404)
        self.state.update(frame=b"\xff\xd8\x00exact-frame")
        code, body = self.fetch("/frame.jpg")
        self.assertEqual(code, 200)
        self.assertEqual(body, b"\xff\xd8\x00exact-frame")

    def test_snapshot_over_http(self):
        self.write_snap(SNAP_A, b"\xff\xd8snapbytes")
        code, body = self.fetch("/snapshots/" + SNAP_A)
        self.assertEqual(code, 200)
        self.assertEqual(body, b"\xff\xd8snapbytes")

    def test_snapshot_traversal_over_http_404(self):
        self.write_snap(SNAP_A)
        code, _ = self.fetch("/snapshots/..%2f..%2fconfig.yaml")
        self.assertEqual(code, 404)
        code, _ = self.fetch("/snapshots/%2e%2e%2fsecret.jpg")
        self.assertEqual(code, 404)

    def test_status_json_live_flags_default_off(self):
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertFalse(payload["live"])
        self.assertFalse(payload["live_ok"])

    def test_live_mjpg_404_without_source(self):
        code, _ = self.fetch("/live.mjpg")
        self.assertEqual(code, 404)

    def test_live_mjpg_streams_multipart_frames(self):
        self.state.attach_live(FakeLiveSource(
            frames=[b"\xff\xd8LIVE1", b"\xff\xd8LIVE2"]))
        # Raw socket: read only until the frames have arrived, then
        # close — the stream itself never ends, so the read must be
        # bounded by what we wait for, never by EOF.
        with socket.create_connection(
                ("127.0.0.1", self.server.port), timeout=5) as sock:
            sock.sendall(
                b"GET /live.mjpg HTTP/1.1\r\nHost: localhost\r\n\r\n")
            buf = b""
            while b"\xff\xd8LIVE2" not in buf and len(buf) < 65536:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        self.assertIn(b"multipart/x-mixed-replace; boundary=frame", buf)
        self.assertIn(b"--frame\r\n", buf)
        self.assertIn(b"Content-Type: image/jpeg", buf)
        self.assertIn(b"\xff\xd8LIVE1", buf)
        self.assertIn(b"\xff\xd8LIVE2", buf)

    def test_live_mjpg_503_when_source_failed(self):
        # A source that has failed outright gets an honest
        # error at once — not a hang, not an empty stream.
        self.state.attach_live(FakeLiveSource(frames=(), ok=False))
        code, body = self.fetch("/live.mjpg")
        self.assertEqual(code, 503)
        self.assertEqual(body, b"camera stream unavailable")

    def test_live_mjpg_503_when_source_has_no_frame_yet(self):
        # A source that is still connecting (no frame, no
        # failure) waits briefly, then answers 503 — the
        # page's retry logic, not an empty stream, is what
        # heals this. The wait is 5s server-side, so this
        # fetch needs a longer client timeout than the
        # helper's 5s.
        self.state.attach_live(FakeLiveSource(frames=(), ok=True))
        req = urllib.request.Request(self.base + "/live.mjpg")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                code, body = resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            code, body = exc.code, exc.read()
        self.assertEqual(code, 503)
        self.assertEqual(body, b"camera stream unavailable")

    def test_hero_shows_no_frame_message(self):
        # The clear "no frame yet" state is in the served
        # page itself: a Live tab with no frame says so in
        # plain words, never a blank that looks broken.
        _code, body = self.fetch("/")
        self.assertIn(b"Waiting for the first frame", body)

    def test_post_is_405(self):
        code, _ = self.fetch("/", method="POST", data=b"{}")
        self.assertEqual(code, 405)
        code, _ = self.fetch("/api/status", method="PUT", data=b"{}")
        self.assertEqual(code, 405)

    def test_art_hero_over_http(self):
        # Panel art (v1.9.2): the pet banner ships with the
        # code (base64 in app/hero_art.py) and is served as a
        # plain image, and the index page points at it.
        from hero_art import hero_jpeg
        code, body = self.fetch("/art/hero.jpg")
        self.assertEqual(code, 200)
        self.assertEqual(body, hero_jpeg())
        code, page = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertIn(b"art/hero.jpg", page)

    def test_unknown_path_404(self):
        code, _ = self.fetch("/nope")
        self.assertEqual(code, 404)


class TestPanelFigmaLook(PanelStateCase):
    """Figma panel look (v1.9.6): the full Figma frame applied
    to the panel home — header subtitle + version pill, hero
    chips from the real detections, a "Today at a glance"
    section from the real activity counters, and (since
    v1.10.1) the flat HA card look on every home section
    instead of the Figma gradient cards. No example
    numbers anywhere: Figma's 42/18/25/1h05 and 0.70 were
    labelled examples, never data to bake in."""

    def setUp(self):
        super().setUp()
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _figma_state(self, activity=None, update=None):
        kwargs = {}
        if activity is not None:
            kwargs["activity_summary"] = activity
        if update is not None:
            kwargs["update_checker"] = update
        return PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            **kwargs)

    def test_status_carries_activity_today(self):
        snap = {"class": "bearded_dragon", "date": "2026-10-24",
                "current_zone": "basking",
                "basking_minutes": 42.0, "hide_minutes": 18.0,
                "feed_minutes": 5.0, "elsewhere_minutes": 3.0,
                "unknown_minutes": 0.0, "active_minutes": 25.0,
                "rest_minutes": 65.0, "basking_visits": 2,
                "first_seen": None, "last_seen": None}
        state = self._figma_state(activity=lambda: [snap])
        status = state.status()
        self.assertEqual(status["activity_today"], [snap])
        # No summary wired: an explicit empty list, never a
        # missing key — the page renders an honest empty state.
        self.assertEqual(self.state.status()["activity_today"], [])
        # A broken summary must never break the status call.
        broken = self._figma_state(
            activity=lambda: (_ for _ in ()).throw(RuntimeError("boom")))
        self.assertEqual(broken.status()["activity_today"], [])

    def test_index_page_has_figma_header_and_today(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn("Pet Life \u2014 your pet", text)
        self.assertIn('id="versionpill"', text)
        self.assertIn("Today at a glance", text)
        self.assertIn('id="today"', text)

    def test_hero_chips_come_from_real_detections(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn('id="herochips"', text)
        # The chips are built in JS from the live detections /
        # classes — Figma's 0.70 example must never appear as
        # static page text.
        self.assertNotIn("0.70 confidence", text)
        self.assertIn("herochips", text)

    def test_home_sections_use_figma_card_look(self):
        # v1.10.1 redesign: the Figma gradient-card look is
        # gone — home sections are flat HA cards now (HA theme
        # variables, 12px corners, 1px divider border, no
        # gradients, no heavy shadows).
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn(
            ".panelbox { background: var(--card-background-color)", text)
        self.assertIn("border-radius: 12px", text)
        self.assertIn(
            ".tile { background: var(--card-background-color)", text)
        self.assertNotIn("linear-gradient", text)
        self.assertNotIn("radial-gradient", text)


class TestPanelHaRedesign(PanelStateCase):
    """HA-native redesign (v1.10.1, presentation only): the
    approved Stage 2 design — HA theme variables instead of
    the hard-coded dark palette, flat 12px cards, tab bar
    (v1.12.2 — was a jump row), Settings at the top (v1.11.0),
    Diagnostics after System on Live (v1.12.3: Behaviour
    history / Feeding / Today / Events moved to the Presence
    tab), a proper camera status row, HA-blue
    primary buttons, a small art banner, and the mobile
    stacking rules. No section, setting, button or field is
    renamed or removed here — only the presentation."""

    def setUp(self):
        super().setUp()
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def _page(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        return body.decode("utf-8")

    def test_jump_row_links_to_sections(self):
        # v1.12.2: the jump row is a real tab bar now — five
        # buttons, one per section, each wired to its pane
        # (data-tab matches the pane id); no anchor links.
        # Settings is the exception: its button is in the bar
        # but its pane is NOT in the served page at all — it is
        # built on demand when the tab is tapped (owner's "not
        # on the front page"), so there is no tab-settings id
        # here to find.
        text = self._page()
        self.assertIn('<nav class="tabbar" id="tabbar"', text)
        self.assertNotIn('class="jumpnav"', text)
        self.assertNotIn('href="#hero"', text)
        for name in ("live", "presence", "teach", "zones", "settings"):
            self.assertIn(f'data-tab="{name}"', text)
            self.assertIn(
                f'aria-controls="tab-{name}"', text)
        for name in ("live", "presence", "teach", "zones"):
            self.assertIn(f'id="tab-{name}"', text)
        self.assertNotIn('id="tab-settings"', text)
        self.assertNotIn('id="sec-settings"', text)
        self.assertNotIn('id="settings"', text)

    def test_section_order(self):
        text = self._page()
        found = re.findall(r"<h2[^>]*>([^<]+)</h2>", text)
        # v1.12.2: the headings are grouped into tab panes, so
        # DOM order follows tab order — Live's sections first
        # (Audio only, since the logging consolidation moved
        # the v1.12.32 Diagnostics & downloads hub off Live
        # into Settings → Help & support — Snapshots was
        # removed from Live in v1.12.19, it lives
        # in Teach only), then
        # Presence (its cards, then Today, Events, Behaviour,
        # Feeding — v1.12.3, owner's "main page ain't so
        # congested": the sections that already had a matching
        # tab moved off the front page), then Teach (+ Learning),
        # Zones. Settings is NOT a heading on this page at all
        # any more (owner's "not on the front page"): it opens
        # as its own view behind the Settings tab. No other
        # heading is added, removed or renamed — only grouped.
        self.assertEqual(found, [
            "Audio & handling",
            "Presence", "Today at a glance", "Events",
            "Behaviour history", "Feeding",
            # v1.12.8: the Snapshots gallery also lives in the
            # Teach tab (teachsnaps), right after Teach the AI,
            # so snapshots can be taught on without going back
            # to Live. v1.12.19: the Live gallery is gone — Teach
            # is now the only gallery, and it is a to-teach queue.
            # v1.12.59: phone pairing is NOT a page section —
            # it is a group inside Settings (owner's placement
            # ruling), so no heading appears here for it.
            "Teach the AI", "Snapshots", "Progress",
            # In-app Kaggle login section, in the Teach tab
            # after Progress (renamed from "Learning progress"
            # in v1.12.77, when the placeholder became the real
            # Progress section), before Zones.
            "Windows training", "Sign in to Kaggle", "Zones", "Windows trainer",
            # v1.12.28: Settings AI toggles card (JS-built in
            # renderSettings, so it is last in served-text order).
            "AI toggles",
            # Logging consolidation: the Help & support card is
            # built right after the AI toggles card, so its
            # heading is the page's last.
            "Help &amp; support"])
        # The Audio & handling section sits first on Live;
        # the old hub heading is gone from the page entirely.
        # The only Snapshots heading left is Teach's.
        self.assertEqual(text.count(">Snapshots</h2>"), 1)
        self.assertNotIn(">Diagnostics &amp; downloads</h2>", text)
        self.assertNotIn("<h2>System</h2>", text)
        self.assertNotIn("<h2>Diagnostics</h2>", text)
        # The moved sections sit under Presence, after its
        # heading, in their old order.
        self.assertLess(text.index(">Presence</h2>"),
                        text.index(">Today at a glance</h2>"))
        self.assertLess(text.index(">Events</h2>"),
                        text.index(">Behaviour history</h2>"))
        self.assertLess(text.index(">Behaviour history</h2>"),
                        text.index(">Feeding</h2>"))

    def test_live_stream_url_hint_names_stream_slot(self):
        # RTSP-only (v1.11.0): where the owner pastes the URL,
        # the panel says the connection permanently uses one
        # of the camera's two stream slots. (The hint is built
        # from concatenated JS strings, so the page holds the
        # phrases split across lines — and the apostrophe is
        # backslash-escaped in the served JS — assert the
        # fragments as served.)
        text = self._page()
        self.assertIn("The ONLY source for the picture and", text)
        self.assertIn("permanently uses one of the camera\\'s two "
                      "stream", text)

    def test_camera_status_row(self):
        text = self._page()
        self.assertIn('<div class="camerarow">', text)
        self.assertIn('id="cameradot"', text)
        self.assertIn('id="camerasource"', text)
        self.assertIn(
            "Camera: RTSP stream — Connecting to RTSP stream", text)
        self.assertNotIn("frigaterediscover", text)
        self.assertNotIn("frigate", text.lower())
        # The dot's colour follows the words in JS: green when
        # connected, amber while connecting, red for every
        # failure state. Plain words end to end, so the code
        # matches the plain-words status, not just the
        # machine value.
        self.assertIn('cd.className = "dot "', text)
        self.assertIn(
            '_cs === "Connected — receiving frames") ? "ok"', text)
        self.assertIn(
            '_cs === "Connecting to RTSP stream"', text)

    def test_ha_theme_variables_and_type(self):
        text = self._page()
        style = text.split("<style>", 1)[1].split("</style>", 1)[0]
        for var in ("--primary-background-color:",
                    "--card-background-color:",
                    "--primary-text-color:",
                    "--secondary-text-color:",
                    "--divider-color:",
                    "--primary-color: #b9552f"):
            self.assertIn(var, style)
        self.assertIn("@media (prefers-color-scheme: dark)", style)
        h2 = style[style.index("h2 {"):style.index("}", style.index("h2 {"))]
        self.assertIn("font-size: 15px", h2)
        self.assertNotIn("uppercase", h2)
        body = style[style.index("body {"):style.index("}", style.index("body {"))]
        self.assertIn("font-size: 14px", body)
        sizes = [float(v) for v in re.findall(
            r"font-size:\s*([\d.]+)px", style)]
        self.assertTrue(sizes)
        self.assertEqual(min(sizes), 12.0)

    def test_buttons_ha_style(self):
        text = self._page()
        self.assertIn(
            ".savebtn { display: inline-block;", text)
        self.assertIn("background: var(--primary-color, #d97757)", text)
        self.assertIn(".savebtn.outline {", text)
        self.assertIn("background: var(--success-color)", text)
        self.assertIn(".askbtn.no {", text)
        self.assertIn("border-color: var(--warning-color)", text)
        # The one support button is primary; Test camera
        # connection is outlined (logging consolidation: the
        # hub's Download / Copy everything pair is gone —
        # Copy support report is the copy control now).
        self.assertIn('class="savebtn">Copy support report', text)
        self.assertIn(
            'class="savebtn outline">Test camera connection', text)
        self.assertIn('class="savebtn outline"', text)

    def test_art_banner_is_small_and_hero_first(self):
        text = self._page()
        self.assertIn("art/hero.jpg", text)
        self.assertIn(".artbanner img {", text)
        art = text[text.index(".artbanner img {"):
                   text.index("}", text.index(".artbanner img {"))]
        self.assertIn("height: 72px", art)
        self.assertLess(text.index("art/hero.jpg"),
                        text.index('id="hero"'))

    def test_mobile_rules(self):
        text = self._page()
        style = text.split("<style>", 1)[1].split("</style>", 1)[0]
        self.assertIn("@media (max-width: 640px)", style)
        mobile = style.split("@media (max-width: 640px)", 1)[1]
        self.assertIn(
            ".tiles { grid-template-columns: repeat(2, minmax(0, 1fr));",
            mobile)
        self.assertIn(
            ".snaps { grid-template-columns: repeat(2, minmax(0, 1fr));",
            mobile)
        self.assertIn(
            ".teachrow, .lessonrow { flex-direction: column;", mobile)
        self.assertIn("#settingsform .savebtn { width: 100%; }", mobile)
        self.assertIn("min-height: 44px", style)

    def test_detection_boxes_unchanged(self):
        # The one thing the redesign must not restyle: mint
        # solid = detected, amber dashed = maybe.
        text = self._page()
        self.assertIn(".detbox { position: absolute; border: 2px solid var(--mint);", text)
        self.assertIn(".detbox.unsure { border-style: dashed; border-color: var(--amber);", text)

    def test_version_pill_hidden_until_a_version_exists(self):
        # The version pill carries hidden until the update
        # check reports a version — but .verpill sets
        # display:inline-flex, which overrides hidden's
        # display:none, so without an explicit rule it shows
        # as an empty pill outline (seen in the 1.10.1
        # preview, where no update checker runs).
        text = self._page()
        self.assertIn('id="versionpill" class="verpill" hidden', text)
        self.assertIn(".verpill[hidden] { display: none; }", text)

    def test_panel_script_has_no_stray_escapes(self):
        # Pre-existing v1.10.0 bug, found by the redesign
        # verification: the Diagnostics / Behaviour history /
        # Feeding functions were written with $(\"id\") — a
        # backslash-quote outside any string — which is a JS
        # syntax error that kills the WHOLE panel script in a
        # browser (no tick, no rendering, no settings form).
        # The suite never executed the JS, so it never caught
        # it. The calls must use plain $("id"), like every
        # other $() call in the script.
        from webui import _PAGE_HTML
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        self.assertNotIn('$(\\"', script)
        for call in ('$("diagnostics")', '$("behaviour")',
                     '$("feeding")', '$("supportmsg")',
                     '$("support-connmsg")', '$("feedmsg")'):
            self.assertIn(call, script)


class FakeSampler:
    """SysStats stand-in returning a fixed collect() dict."""

    DATA = {"cpu_percent": 12.0, "cpu_temp_c": 55.0,
            "mem_percent": 40.0, "load1": 0.5, "gpu_percent": None}

    def collect(self):
        return dict(self.DATA)


class TestPanelSystemSettings(PanelStateCase):
    def test_status_carries_system_and_settings(self):
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"scan_interval": 10, "mqtt_password": "set"},
            sampler=FakeSampler())
        status = state.status()
        # v1.12.43: the add-on process CPU rides in the same
        # System dict, None until the worker hands one in.
        self.assertEqual(status["system"],
                         dict(FakeSampler.DATA,
                              process_cpu_percent=None))
        self.assertEqual(status["settings"]["scan_interval"], 10)
        self.assertEqual(status["settings"]["mqtt_password"], "set")

    def test_default_system_shape(self):
        status = self.state.status()
        self.assertEqual(
            set(status["system"]),
            {"cpu_percent", "cpu_temp_c", "mem_percent",
             "load1", "gpu_percent", "process_cpu_percent"})
        # A fresh sampler has no previous CPU read: percent is None,
        # never an invented number.
        self.assertIsNone(status["system"]["cpu_percent"])

    def test_settings_default_empty_form_disabled_no_update(self):
        status = self.state.status()
        self.assertEqual(status["settings"], {})
        self.assertFalse(status["settings_form"]["enabled"])
        self.assertNotIn("update", status)

    def test_update_banner_data(self):
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            update_checker=lambda: {
                "current": "1.5.1", "latest": "1.5.2",
                "slug": "abc_bearded_dragon_ai"})
        self.assertEqual(
            state.status()["update"],
            {"current": "1.5.1", "latest": "1.5.2",
             "slug": "abc_bearded_dragon_ai"})

    def test_update_checker_none_and_broken_mean_no_banner(self):
        for checker in (lambda: None, lambda: 1 / 0):
            state = PanelState(
                "camera.terrarium", "model", self.snaps, self.uncertain,
                update_checker=checker)
            self.assertNotIn("update", state.status())

    def test_panel_settings_masks_secrets(self):
        import main as worker_main

        shown = worker_main.panel_settings({
            "mqtt_password": "real-secret",
            "live_stream_url": "rtsp://user:pw123@192.0.2.10/stream",
            "scan_interval": 10,
            "camera_entity": "camera.terrarium",
        })
        self.assertEqual(shown["mqtt_password"], "set")
        self.assertEqual(shown["live_stream_url"], "set")
        self.assertEqual(shown["scan_interval"], 10)
        payload = json.dumps(shown)
        self.assertNotIn("real-secret", payload)
        self.assertNotIn("pw123", payload)
        unset = worker_main.panel_settings(
            {"mqtt_password": "", "live_stream_url": "  "})
        self.assertEqual(unset["mqtt_password"], "not set")
        self.assertEqual(unset["live_stream_url"], "not set")


def form_values(fields, **overrides):
    """A plausible submitted value for every field, by kind."""
    values = {}
    for field in fields:
        # Learn on its own fields live in the Learn section's
        # own form, not the Settings form — a Settings post
        # never carries them (webui skip_absent fence), so a
        # test Settings post must not fabricate them either
        # (in particular, learn_enabled="on" with no Kaggle
        # credentials is rightly rejected by validate_config).
        if field["key"].startswith("learn_"):
            continue
        if field["key"].startswith("secondary_"):
            if field["key"] == "secondary_camera_entity":
                values[field["key"]] = ""
            continue
        kind = field["kind"]
        if kind == "bool":
            # v1.11.0: audio_enabled is the exception — turning
            # it on with no live stream URL is not a plausible
            # submit (validate_config rightly refuses audio with
            # no RTSP source), so it defaults to off (absent)
            # unless the caller turns it on with a URL.
            if field["key"] == "audio_enabled":
                continue
            values[field["key"]] = "on"
        elif kind in ("int", "port"):
            values[field["key"]] = "10"
        elif kind == "float":
            values[field["key"]] = "0.5"
        elif kind == "zone":
            values[field["key"]] = "0.1,0.1,0.9,0.9"
        elif kind == "zones_json":
            values[field["key"]] = ""
        elif kind == "strlist":
            values[field["key"]] = "crash, camera_offline"
        elif kind == "log_level":
            values[field["key"]] = "info"
        elif kind == "source_mode":
            # v1.12.0: the inference-source choice — a plausible
            # submit is a real mode, never the "x" every other
            # str field gets (validate_config rightly refuses it).
            values[field["key"]] = "direct_rtsp"
        elif kind == "model_version":
            # v1.12.3: the AI model menu — a plausible submit is
            # a real version, never "x" (validate_config rightly
            # refuses it).
            values[field["key"]] = "v1"
        elif kind == "password":
            values[field["key"]] = ""
        elif field["key"] == "snapshot_url":
            values[field["key"]] = "http://192.0.2.3:1984/api/frame.jpeg?src=testcam"
        elif field["key"] in ("quiet_hours_start", "quiet_hours_end"):
            # v1.10.0: quiet hours are "HH:MM" or blank — the
            # plain "x" every other str field gets is not a time
            # and the settings validation rightly refuses it.
            # Blank means no quiet hours.
            values[field["key"]] = ""
        else:
            values[field["key"]] = "x"
    values.update(overrides)
    return values


class TestPanelSettingsForm(PanelStateCase):
    def setUp(self):
        super().setUp()
        import main as worker_main

        self.saved = []
        self.save_result = (True, "Settings saved.")
        self.fields = settings_fields()
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings({
                "mqtt_password": "real-secret",
                "live_stream_url": "rtsp://user:pw123@192.0.2.10/stream",
                "scan_interval": 10,
            }),
            settings_fields=self.fields,
            on_save=self._save)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _save(self, submitted):
        self.saved.append(submitted)
        return self.save_result

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post_form(self, values, path="/settings"):
        body = urllib.parse.urlencode(values).encode("utf-8")
        return self.fetch(path, method="POST", data=body)

    def test_page_embeds_form_token(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertIn(self.state.form_token.encode("utf-8"), body)
        self.assertNotIn(b"__PANEL_TOKEN__", body)

    def test_page_js_uses_latest_token_and_recovers_saves(self):
        # v1.5.5 hotfix pins: the page's token is a mutable
        # variable refreshed from every status payload (a page
        # left open across a restart must not die), the form
        # submits stamp the CURRENT token over the build-time
        # hidden field, and a cut-off save never prints a raw
        # exception — it polls status and verifies the save.
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn("let FORM_TOKEN", text)
        self.assertIn("FORM_TOKEN = s.form_token", text)
        self.assertIn('params.set("token", FORM_TOKEN)', text)
        self.assertIn("recoverSave", text)
        self.assertIn("Saved — the app restarted to apply it", text)
        self.assertIn("settingsLanded", text)
        self.assertNotIn('"Save failed: " + e', text)
        self.assertNotIn('"Could not save that answer: " + e', text)

    def test_secrets_never_in_page_or_status(self):
        for path in ("/", "/api/status"):
            code, body = self.fetch(path)
            self.assertEqual(code, 200)
            self.assertNotIn(b"real-secret", body)
            self.assertNotIn(b"pw123", body)

    def test_post_without_token_is_403_and_saves_nothing(self):
        code, _ = self.post_form(form_values(self.fields))
        self.assertEqual(code, 403)
        self.assertEqual(self.saved, [])

    def test_post_wrong_token_is_403_and_saves_nothing(self):
        code, _ = self.post_form(
            form_values(self.fields, token="not-the-token"))
        self.assertEqual(code, 403)
        self.assertEqual(self.saved, [])

    def test_post_valid_token_saves_typed_values(self):
        code, body = self.post_form(
            form_values(self.fields, token=self.state.form_token))
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(len(self.saved), 1)
        submitted = self.saved[0]
        self.assertEqual(submitted["scan_interval"], 10)
        self.assertIsInstance(submitted["scan_interval"], int)
        self.assertEqual(submitted["confidence_threshold"], 0.5)
        self.assertEqual(submitted["basking_zone"], [0.1, 0.1, 0.9, 0.9])
        self.assertEqual(
            submitted["notify_events"], ["crash", "camera_offline"])
        self.assertTrue(submitted["activity_enabled"])
        # Password passes through empty: "keep current" is the
        # writer's merge, resolved server-side in selfconfig.
        self.assertEqual(submitted["mqtt_password"], "")

    def test_post_save_rejection_is_400(self):
        self.save_result = (False, "Settings not saved: bad zone")
        code, body = self.post_form(
            form_values(self.fields, token=self.state.form_token))
        self.assertEqual(code, 400)
        payload = json.loads(body)
        self.assertFalse(payload["ok"])
        self.assertIn("bad zone", payload["message"])

    def test_post_unparsable_value_is_400_and_saves_nothing(self):
        code, _ = self.post_form(form_values(
            self.fields, token=self.state.form_token,
            scan_interval="not-a-number"))
        self.assertEqual(code, 400)
        self.assertEqual(self.saved, [])

    def test_post_to_other_paths_still_405(self):
        code, _ = self.post_form(
            form_values(self.fields, token=self.state.form_token),
            path="/api/status")
        self.assertEqual(code, 405)
        self.assertEqual(self.saved, [])

    # -- grouped settings menus (v1.5.3) ------------------------------
    # The grouping is client-side rendering in the page's script:
    # the tests parse the SETTINGS_GROUPS table the page is served
    # with — that table is what renderSettings() builds the menus
    # from, so pinning it pins the rendered form.
    EXPECTED_GROUPS = [
        ("Your pet", ["pet_name"]),
        ("Camera & scanning",
         ["source_mode", "camera_entity", "secondary_camera_entity", "scan_interval",
          "snapshot_url", "http_jpeg_scan_interval",
          "http_jpeg_timeout_seconds", "http_jpeg_frozen_seconds",
          "analysis_width", "live_stream_url", "use_vaapi",
          "audio_enabled", "audio_threshold", "show_live_overlays",
          "show_cage_object_outlines"]),
        ("Motion", ["motion_enabled"]),
        ("AI model", []),
        ("Snapshots & storage",
         ["snapshot_on_event", "max_snapshots",
          "retention_days_observations", "retention_days_summaries",
          "retention_days_snapshots"]),
        ("Connection (MQTT)",
         ["mqtt_host", "mqtt_port", "mqtt_use_tls", "mqtt_username",
          "mqtt_password", "discovery_prefix"]),
        # v1.12.59: the phone-pairing group — a SETTINGS_GROUPS
        # entry with NO keys (pairing state is not a setting);
        # its content is rendered server-side into the group.
        ("Connect Dragon Learner", []),
        ("Notifications",
         ["notify_service", "notify_events", "quiet_hours_start",
          "quiet_hours_end"]),
        # The Dragon Learner download spot: a SETTINGS_GROUPS
        # entry with NO keys, between Notifications and System
        # (owner's placement) — its content is a download
        # button rendered server-side, not a setting.
        ("Get the Dragon Learner app", []),
        ("System", ["log_level"]),
    ]

    def _groups_from_page(self, body):
        text = body.decode("utf-8")
        start = text.index("const SETTINGS_GROUPS")
        end = text.index("];", start)
        table = text[start:end]
        groups = []
        for title, keys_blob in re.findall(
                r'\{title: "([^"]+)", keys: \[([^\]]*)\]\}', table):
            groups.append(
                (title, re.findall(r'"([^"]+)"', keys_blob)))
        return groups, text

    def test_settings_menus_present_in_order(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        groups, text = self._groups_from_page(body)
        self.assertEqual(
            [title for title, _keys in groups],
            [title for title, _keys in self.EXPECTED_GROUPS])
        # The menus also appear in that order in the groups table
        # (scoped there: a title like "AI model" also occurs in
        # unrelated page script outside the table).
        start = text.index("const SETTINGS_GROUPS")
        positions = [text.index(f'"{title}"', start) for title, _ in groups]
        self.assertEqual(positions, sorted(positions))

    def test_teach_the_ai_is_not_a_settings_menu(self):
        # v1.5.4 (owner's placement ruling, superseding Part C's
        # v1.5.3 menu): "Teach the AI" is NOT one of the settings
        # menus — it is its own section on the page, before Zones,
        # holding the chooser and the ask spot. Since v1.11.0
        # Settings sits at the very top, before the live-view
        # hero. The settings groups are the remaining five
        # (v1.10.4): the Detection, Zones & behaviour and AI
        # model menus are gone and their 12 options are fenced
        # — still in the add-on options, still used by the
        # detector, just not editable in the panel. model_path
        # is in no group at all. v1.12.3: the AI model menu is
        # back, slim — ONE field, the v1/v3 version switch
        # (model_version) — while the advanced file-path fields
        # (model_path, model_sha256, labelmap_path) stay fenced.
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        groups, text = self._groups_from_page(body)
        titles = [title for title, _keys in groups]
        self.assertNotIn("Teach the AI", titles)
        # 9 groups since v1.12.59 added the field-less
        # "Connect Dragon Learner" pairing group; 10 with
        # the field-less "Get the Dragon Learner app"
        # download group between Notifications and System.
        self.assertEqual(len(groups), 10)
        self.assertNotIn("Detection", titles)
        self.assertNotIn("Zones & behaviour", titles)
        flat = [key for _title, keys in groups for key in keys]
        self.assertNotIn("model_path", flat)
        self.assertEqual(
            [key for title, keys in groups for key in keys
             if title == "AI model"], [])
        self.assertIn("modelSettingsSummaryHtml(s, st)", text)
        for fenced in ("motion_threshold", "min_blob_area",
                       "confidence_threshold",
                       "moving_motion_threshold",
                       "basking_settle_seconds",
                       "hide_timeout_minutes", "activity_enabled",
                       "activity_gap_seconds", "track_grace_seconds",
                       "feeding_settle_seconds", "model_sha256",
                       "labelmap_path"):
            self.assertNotIn(fenced, flat)
        # The spot itself: its own section, before Zones.
        # Settings is not a section on this page at all any
        # more (v1.12.2, owner's "not on the front page"): it
        # opens as its own view behind the Settings tab.
        self.assertIn('<h2 id="sec-teach">Teach the AI</h2>', text)
        self.assertIn('<div id="teach">', text)
        self.assertIn('<div class="askspot" id="askspot">', text)
        self.assertNotIn(">Settings</h2>", text)
        self.assertLess(
            text.index(">Teach the AI</h2>"),
            text.index(">Zones</h2>"))

    def test_chooser_renders_in_teach_spot_not_settings_form(self):
        # Placement pinned at the source (the page is built
        # client-side): the chooser is called from renderTeach —
        # the bottom spot's builder — and never from inside
        # renderSettings or its group loop; there is no "Teach
        # the AI" branch in the loop any more, and the "AI model"
        # branch is gone entirely (v1.10.4 — its two advanced
        # fields are fenced with the other removed menus).
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertNotIn('group.title === "Teach the AI"', text)
        self.assertIn('group.title === "AI model"', text)
        self.assertNotIn("Advanced — file paths", text)
        settings_src = text[text.index("function renderSettings"):
                            text.index("function renderTeach")]
        self.assertNotIn("modelChooserHtml(", settings_src)
        self.assertIn("modelSettingsSummaryHtml(s, st)", settings_src)
        teach_src = text[text.index("function renderTeach"):
                         text.index("function renderAsk")]
        self.assertIn("modelChooserHtml(s, st, byKey)", teach_src)
        self.assertIn('<form id="teachform">', teach_src)
        self.assertIn('name="_form" value="teach"', teach_src)

    def test_settings_menus_group_every_field_exactly_once(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        groups, text = self._groups_from_page(body)
        self.assertEqual(groups, self.EXPECTED_GROUPS)
        flat = [key for _title, keys in groups for key in keys]
        # The app has 40 options (amendment #3, v1.5.3: the
        # removed temperature_entity / humidity_entity exist
        # nowhere — no Environment sensors menu; v1.10.4
        # removed camera_source / frigate_url /
        # frigate_camera; v1.11.0 added audio_enabled /
        # audio_threshold and brought live_stream_url back
        # into the Camera & scanning menu). Since v1.5.4
        # the settings menus group 22 of them exactly once;
        # model_path is the one exception BY DESIGN — it renders
        # exactly once across the page in the bottom Teach the
        # AI spot's chooser, never in a settings menu.
        # Since v1.6.0 (the owner's draw-only ruling) the three
        # zone keys are also exceptions BY DESIGN: they render
        # NOWHERE in the settings menus — zones are drawn in
        # the Zones section, and no zone numbers are shown or
        # typed here. zones_json (v1.7.0) is the same: it is the
        # Zones drawer's storage and renders nowhere in the
        # menus. Since v1.9.4 (the owner's "don't need live view
        # and panel") panel_enabled is the same: the panel is
        # the app itself, so it is not a setting to change
        # from inside the panel — it still lives in the
        # add-on options and survives every save. Since
        # v1.11.0 (RTSP-only) live_stream_url is BACK in the
        # Camera & scanning menu: it is the only source for
        # picture and detection, so it is editable again.
        # v1.12.0 adds source_mode at the head of that menu
        # (the explicit inference-source choice). Since
        # v1.10.4 (the owner's screenshot ruling) the
        # Detection, Zones & behaviour and AI model menus are
        # the same: their 12 keys still live in the add-on
        # options and the detector keeps using them, but they
        # are not editable in the panel — the menus are gone,
        # the values survive every save. v1.12.3 brings the AI
        # model menu back slim — model_version only — so the
        # menus group 24 keys. v1.12.4 adds the VA-API decode
        # toggle (use_vaapi) to Camera & scanning, so the
        # menus group 25 keys. v1.12.58 adds the Motion menu
        # (motion_enabled), so the menus group 31 keys.
        self.assertEqual(len(OPTION_KINDS), 68)
        self.assertEqual(len(flat), 33)
        self.assertEqual(len(set(flat)), 33, "a key is rendered twice")
        self.assertEqual(
            set(flat),
            set(OPTION_KINDS) - {"model_path", "basking_zone",
                                 "secondary_model_path", "secondary_model_sha256",
                                 "hide_zone", "feed_zone", "zones_json",
                                 "panel_enabled",
                                 "motion_threshold", "min_blob_area",
                                 "confidence_threshold",
                                 "moving_motion_threshold",
                                 "basking_settle_seconds",
                                 "hide_timeout_minutes",
                                 "activity_enabled",
                                 "activity_gap_seconds",
                                 "track_grace_seconds",
                                 "feeding_settle_seconds",
                                 "model_sha256", "labelmap_path",
                                 "model_version", "use_home_model",
                                 "use_internet_model", "learn_backend",
                                 # Dual-model (v1.12.76): the internet
                                 # slot's file keys are add-on
                                 # configuration values like the home
                                 # model's \u2014 only the two model
                                 # switches are settings-menu fields.
                                 "internet_model_path",
                                 "internet_labelmap_path",
                                 "internet_model_sha256",
                                 # Learn on its own keys: own section,
                                 # not settings menus (see webui fence).
                                 "learn_enabled", "learn_kaggle_username",
                                 "learn_kaggle_api_key",
                                 "learn_trigger_min_new",
                                 "learn_trigger_min_boxed",
                                 "learn_trigger_min_days",
                                 "learn_time_cap_days",
                                 "learn_auto_promote"})
        for zone_key in ("basking_zone", "hide_zone", "feed_zone",
                         "zones_json"):
            self.assertNotIn(zone_key, flat)
        self.assertEqual(
            text.count('<select id="f_model_path" name="model_path">'), 1)
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        panel_keys = {
            field["key"]
            for field in json.loads(body)["settings_form"]["fields"]
        }
        self.assertEqual(
            set(flat) | {"model_path", "basking_zone", "hide_zone",
                         "secondary_model_path", "secondary_model_sha256",
                         "feed_zone", "zones_json", "panel_enabled",
                         "motion_threshold", "min_blob_area",
                         "confidence_threshold",
                         "moving_motion_threshold",
                         "basking_settle_seconds",
                         "hide_timeout_minutes", "activity_enabled",
                         "activity_gap_seconds", "track_grace_seconds",
                         "feeding_settle_seconds", "model_sha256",
                         "labelmap_path",
                         "model_version", "use_home_model",
                         "use_internet_model", "learn_backend",
                         "internet_model_path",
                         "internet_labelmap_path",
                         "internet_model_sha256",
                         "learn_enabled", "learn_kaggle_username",
                         "learn_kaggle_api_key",
                         "learn_trigger_min_new",
                         "learn_trigger_min_boxed",
                         "learn_trigger_min_days",
                         "learn_time_cap_days",
                         "learn_auto_promote"}, panel_keys)
        self.assertEqual(panel_keys, set(OPTION_KINDS))

    def test_removed_env_fields_never_in_page_or_status(self):
        for path in ("/", "/api/status"):
            code, body = self.fetch(path)
            self.assertEqual(code, 200)
            self.assertNotIn(b"temperature_entity", body)
            self.assertNotIn(b"humidity_entity", body)
            self.assertNotIn(b"Environment sensors", body)

    def test_settings_menus_collapsible_first_open_only(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        # Accordion markup + pure client-side toggle, no round-trip.
        for marker in (b'data-group=', b'data-menu-toggle',
                       b'data-menu-body', b'class="menu"',
                       b'class="menu-head"', b'class="menu-body"',
                       b'addEventListener("click"'):
            self.assertIn(marker, body)
        # First menu open, the rest collapsed by default.
        self.assertIn(b"gi === 0", body)
        self.assertIn(b'aria-expanded', body)
        self.assertIn(b"hidden", body)
        # The form is built once: the 3-second refresh must not
        # rebuild it (which would wipe typed edits / menu state).
        self.assertIn(b"if (formBuilt) return", body)

    def test_settings_menus_figma_card_look(self):
        # v1.10.1 redesign, palette v1.12.61: the settings menus
        # wear the panel look — cards with a primary-colour edge
        # on the open menu, primary focus on fields, and a
        # primary Save button. The toggle also marks the menu
        # open in the DOM so the accent can follow it. Same
        # fields, same save.
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn(".menu.open", text)
        self.assertIn("background: var(--primary-color, #d97757)", text)
        self.assertIn("border-color: var(--primary-color)", text)
        self.assertNotIn("background: #f0b95c", text)
        self.assertIn('classList.toggle("open"', text)

    def test_settings_form_single_form_single_save(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        self.assertEqual(body.count(b'<form id="settingsform">'), 1)
        self.assertEqual(body.count(b"Save settings"), 1)
        self.assertIn(
            b'<button type="submit" class="savebtn">Save settings</button>',
            body)
        # Menu headers are plain buttons, never submit buttons:
        # opening a menu cannot submit the form.
        self.assertIn(b'<button type="button" class="menu-head"', body)

    def test_settings_menus_preserve_field_help_and_hints(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        # Zone help text and the password keep-current hint survive
        # the regrouping unchanged.
        self.assertIn(
            b"x1,y1,x2,y2 \xe2\x80\x94 fractions of the frame, 0 to 1.",
            body)
        self.assertIn(b"Leave blank to keep the current value.", body)


class TestPanelModelPicker(PanelStateCase):
    """'What to look for' chooser (v1.5.3): model-file scan,
    labelmap class names, AI status, save-through-picker."""

    def setUp(self):
        super().setUp()
        self.model_dir = os.path.join(self._tmp.name, "appfolder")
        self.sub_dir = os.path.join(self.model_dir, "models")
        deep = os.path.join(self.model_dir, "deep", "deeper")
        os.makedirs(self.sub_dir)
        os.makedirs(deep)

        def put(path, body=b"x"):
            with open(path, "wb") as fh:
                fh.write(body)

        self.onnx = os.path.join(self.model_dir, "bearded_dragon.onnx")
        put(self.onnx, b"onnx-bytes")
        # The stem labelmap for the ONNX above (derived lookup).
        self.stem_labelmap = os.path.join(
            self.model_dir, "bearded_dragon.txt")
        put(self.stem_labelmap, b"0 bearded_dragon\n1 heating_lamp\n")
        put(os.path.join(self.model_dir, "bearded_dragon.ncnn.bin"))
        put(os.path.join(self.sub_dir, "kitty.ncnn.param"), b"param")
        put(os.path.join(self.sub_dir, "kitty.onnx"), b"onnx2")
        put(os.path.join(deep, "deep.onnx"), b"too deep")
        put(os.path.join(self.model_dir, "notes.md"), b"not a model")
        # Server state for the page + save-through tests.
        self.fields = settings_fields()
        self.saved = []
        self.state2 = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"model_path": self.onnx},
            settings_fields=self.fields,
            on_save=self._save, model_dir=self.model_dir)
        self.server = PanelServer(self.state2, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _save(self, submitted):
        self.saved.append(submitted)
        return True, "Settings saved."

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def make_state(self, mode="motion", settings=None, model_dir=None):
        return PanelState(
            "camera.terrarium", mode, self.snaps, self.uncertain,
            settings=settings or {},
            model_dir=self.model_dir if model_dir is None else model_dir)

    def test_scan_finds_root_and_one_level_only(self):
        status = self.make_state().status()
        files = status["model_files"]
        self.assertEqual(
            [f["name"] for f in files],
            ["bearded_dragon.onnx", "kitty.ncnn.param", "kitty.onnx"])
        self.assertEqual(files[0]["path"], self.onnx)
        self.assertEqual(
            files[1]["path"],
            os.path.join(self.sub_dir, "kitty.ncnn.param"))
        paths = [f["path"] for f in files]
        self.assertNotIn(
            os.path.join(self.model_dir, "deep", "deeper", "deep.onnx"),
            paths)

    def test_scan_empty_when_folder_missing_or_unset(self):
        missing = os.path.join(self._tmp.name, "no-such-folder")
        self.assertEqual(
            self.make_state(model_dir=missing).status()["model_files"], [])
        plain = PanelState(
            "camera.terrarium", "motion", self.snaps, self.uncertain)
        self.assertEqual(plain.status()["model_files"], [])

    def test_ai_status_on_and_classes_from_explicit_labelmap(self):
        custom = os.path.join(self._tmp.name, "custom_labels.txt")
        with open(custom, "w", encoding="utf-8") as fh:
            fh.write("cat\ndog\n")
        state = self.make_state(mode="model", settings={
            "model_path": self.onnx, "labelmap_path": custom})
        ai = state.status()["ai_status"]
        self.assertTrue(ai["ai_on"])
        self.assertEqual(ai["mode"], "model")
        self.assertEqual(ai["classes"], ["cat", "dog"])

    def test_ai_status_classes_derived_from_model_path(self):
        state = self.make_state(mode="model", settings={
            "model_path": self.onnx, "labelmap_path": ""})
        self.assertEqual(
            state.status()["ai_status"]["classes"],
            ["bearded_dragon"])  # v1.12.27 dragon-only: panel shows tracked class only

    def test_ai_status_classes_derived_labelmap_txt_fallback(self):
        folder = os.path.join(self._tmp.name, "derived2")
        os.makedirs(folder)
        model = os.path.join(folder, "pet.onnx")
        with open(model, "wb") as fh:
            fh.write(b"onnx")
        with open(os.path.join(folder, "labelmap.txt"), "w",
                  encoding="utf-8") as fh:
            fh.write("0 pet_bird\n")
        state = self.make_state(mode="model", settings={
            "model_path": model, "labelmap_path": ""})
        self.assertEqual(
            state.status()["ai_status"]["classes"], ["pet_bird"])

    def test_ai_status_unavailable_never_guessed(self):
        # Model with no labelmap beside it and none configured.
        kitty = os.path.join(self.sub_dir, "kitty.onnx")
        state = self.make_state(mode="model", settings={
            "model_path": kitty, "labelmap_path": ""})
        self.assertIsNone(state.status()["ai_status"]["classes"])
        # An explicit labelmap that cannot be read wins — and
        # fails honestly — instead of falling back to a guess.
        state = self.make_state(mode="model", settings={
            "model_path": self.onnx,
            "labelmap_path": os.path.join(self._tmp.name, "missing.txt")})
        self.assertIsNone(state.status()["ai_status"]["classes"])
        # No model configured at all.
        state = self.make_state(mode="motion", settings={})
        ai = state.status()["ai_status"]
        self.assertFalse(ai["ai_on"])
        self.assertIsNone(ai["classes"])

    def test_ai_status_off_for_motion_modes(self):
        for mode in ("motion", "motion (model unavailable)"):
            state = self.make_state(mode=mode, settings={
                "model_path": self.onnx})
            self.assertFalse(state.status()["ai_status"]["ai_on"])

    def test_status_json_carries_picker_data_over_http(self):
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertEqual(
            [f["name"] for f in payload["model_files"]],
            ["bearded_dragon.onnx", "kitty.ncnn.param", "kitty.onnx"])
        self.assertEqual(
            payload["ai_status"]["classes"],
            ["bearded_dragon"])  # v1.12.27 dragon-only
        self.assertTrue(payload["ai_status"]["ai_on"])

    def test_page_contains_picker_rendering(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for marker in (
                "Teach the AI",
                "What to look for",
                '<select id="f_model_path" name="model_path">',
                "None — motion only",
                "No model files in the app folder yet — "
                "the AI has nothing to look for.",
                "AI detection: ",
                "ON — model",
                "OFF — motion only",
                "Looking for: ",
                "class names unavailable"):
            self.assertIn(marker, text)

    def test_save_through_picker_posts_chosen_path(self):
        kitty = os.path.join(self.sub_dir, "kitty.onnx")
        values = form_values(
            self.fields, token=self.state2.form_token, model_path=kitty)
        code, body = self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(self.saved[-1]["model_path"], kitty)

    def test_save_through_picker_none_posts_empty_path(self):
        values = form_values(
            self.fields, token=self.state2.form_token, model_path="")
        code, body = self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(self.saved[-1]["model_path"], "")


class TestPanelEnvOptionsRemoved(PanelStateCase):
    """Amendment #3 (v1.5.3): temperature_entity / humidity_entity
    were removed from the build entirely. The panel's field list
    is the app's 40 options with no sign of them, and a real panel
    save through the real SelfConfigWriter writes exactly those
    40 keys — the removed ones are not written back."""

    def setUp(self):
        super().setUp()
        from config import DEFAULTS
        import main as worker_main

        self.current = dict(DEFAULTS)
        self.current.update({
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
        })
        self.calls = []
        self.writer = SelfConfigWriter(
            self.current, transport=self._transport)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _transport(self, method, path, payload):
        self.calls.append((method, path, payload))
        return 200, b"{}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def test_panel_fields_have_no_env_keys(self):
        status = self.state.status()
        fields = status["settings_form"]["fields"]
        self.assertEqual(len(fields), 68)
        keys = {field["key"] for field in fields}
        self.assertNotIn("temperature_entity", keys)
        self.assertNotIn("humidity_entity", keys)
        self.assertNotIn("temperature_entity", status["settings"])
        self.assertNotIn("humidity_entity", status["settings"])

    def test_panel_save_writes_no_env_keys(self):
        fields = self.state.status()["settings_form"]["fields"]
        values = form_values(
            fields, token=self.state.form_token, scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        code, body = self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        options_calls = [
            payload for _m, path, payload in self.calls
            if path.endswith("/options")]
        self.assertEqual(len(options_calls), 1)
        written = options_calls[0]["options"]
        # The change went through…
        self.assertEqual(written["scan_interval"], 25)
        # …and the written set is exactly the app's 38 options.
        self.assertEqual(set(written), set(OPTION_KINDS))
        self.assertNotIn("temperature_entity", written)
        self.assertNotIn("humidity_entity", written)


class TestFencedMenusSurviveSave(TestPanelEnvOptionsRemoved):
    """v1.10.4 (owner's screenshot ruling): the Detection,
    Zones & behaviour and AI model menus are gone from the
    panel — but their 12 options still live in the add-on
    options and the detector keeps using them. A settings
    save that does not carry them (the panel no longer
    renders them, so a real post never does) must leave
    every one untouched — an absent bool must not parse as
    False and switch activity tracking off, and an absent
    int/float must not fail the save."""

    FENCED = (
        "secondary_model_path", "secondary_model_sha256",
        "motion_threshold", "min_blob_area",
        "confidence_threshold", "moving_motion_threshold",
        "basking_settle_seconds", "hide_timeout_minutes",
        "activity_enabled", "activity_gap_seconds",
        "track_grace_seconds", "feeding_settle_seconds",
                         "model_sha256", "labelmap_path",
                         "model_version", "use_home_model",
                         "use_internet_model", "learn_backend",
    )

    def test_save_without_fenced_keys_keeps_them(self):
        fields = self.state.status()["settings_form"]["fields"]
        values = form_values(
            fields, token=self.state.form_token, scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        for key in self.FENCED:
            values.pop(key, None)
        code, body = self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        options_calls = [
            payload for _m, path, payload in self.calls
            if path.endswith("/options")]
        self.assertEqual(len(options_calls), 1)
        written = options_calls[0]["options"]
        for key in self.FENCED:
            self.assertEqual(written[key], self.current[key], key)
        # The posted change still went through.
        self.assertEqual(written["scan_interval"], 25)

    def test_fenced_keys_render_nowhere_in_settings_menus(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for title in ("Detection", "Zones &amp; behaviour",
                      "Zones & behaviour"):
            self.assertNotIn(f">{title}<", text)
        self.assertIn(">AI model<", text)
        for key in self.FENCED:
            self.assertNotIn(f'name="{key}"', text)


class TestPanelTeachSpotSaves(PanelStateCase):
    """The two-form fence (v1.5.4): the Teach the AI chooser is
    its own mini-form and the settings form no longer carries
    model_path, so EACH form's save must leave the other form's
    values untouched. Pinned end-to-end through the real
    SelfConfigWriter: the parser fabricates a value for every
    field a post does not carry, so without the scoping these
    posts would write fabrications over real settings."""

    MODEL = "/share/animal_detector/bearded_dragon.onnx"
    KITTY = "/share/animal_detector/kitty.onnx"

    def setUp(self):
        super().setUp()
        from config import DEFAULTS
        import main as worker_main

        self.current = dict(DEFAULTS)
        self.current.update({
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
            "model_path": self.MODEL,
            "activity_enabled": True,
            "snapshot_on_event": True,
        })
        self.calls = []
        self.writer = SelfConfigWriter(
            self.current, transport=self._transport)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _transport(self, method, path, payload):
        self.calls.append((method, path, payload))
        return 200, b"{}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post(self, values):
        return self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))

    def written_options(self):
        calls = [payload for _m, path, payload in self.calls
                 if path.endswith("/options")]
        self.assertEqual(len(calls), 1)
        return calls[0]["options"]

    def test_teach_save_changes_only_model_path(self):
        code, body = self.post({
            "token": self.state.form_token,
            "_form": "teach",
            "model_path": self.KITTY,
        })
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(written["model_path"], self.KITTY)
        # Everything the teach post did NOT carry survives
        # exactly: no fabricated "" strings, no fabricated
        # False booleans, no fabricated numbers.
        self.assertEqual(written["camera_entity"], "camera.terrarium")
        self.assertEqual(written["scan_interval"], 10)
        self.assertTrue(written["activity_enabled"])
        self.assertTrue(written["snapshot_on_event"])
        self.assertEqual(set(written), set(OPTION_KINDS))

    def test_teach_save_none_changes_only_model_path_to_empty(self):
        code, body = self.post({
            "token": self.state.form_token,
            "_form": "teach",
            "model_path": "",
        })
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(written["model_path"], "")
        self.assertEqual(written["camera_entity"], "camera.terrarium")
        self.assertTrue(written["activity_enabled"])

    def test_settings_save_without_panel_enabled_preserves_it(self):
        values = form_values(
            settings_fields(), token=self.state.form_token,
            _form="settings", scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        # v1.9.4: the settings form does not render
        # panel_enabled at all — the panel is the app
        # itself — so its post carries no such key. The
        # bool trap: an absent bool parses as False, so
        # without the skip the save would DISABLE the panel.
        # (live_stream_url is NOT in this test any more:
        # since v1.11.0 it is rendered in the Camera &
        # scanning menu, so a settings post carries it.)
        del values["panel_enabled"]
        code, body = self.post(values)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(written["scan_interval"], 25)  # it saved
        self.assertTrue(written["panel_enabled"])  # not switched off

    def test_settings_save_without_model_path_preserves_it(self):
        values = form_values(
            settings_fields(), token=self.state.form_token,
            _form="settings", scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        # The v1.5.4 settings form does not render model_path,
        # so its post does not carry it.
        del values["model_path"]
        code, body = self.post(values)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(written["scan_interval"], 25)  # it saved
        self.assertEqual(written["model_path"], self.MODEL)  # intact


class TestPanelAskSpot(PanelStateCase):
    """Ask spot (v1.5.4): the "Is this your pet?" card's data, the
    uncertain-frame serving, and POST /answer end-to-end over
    real HTTP. A verdict files the frame as a lesson through
    app/feedback.py — and touches nothing else."""

    FRAME = "uncertain_20261024-113100_0.42.jpg"
    OLDER = "uncertain_20261024-113000_0.30.jpg"
    JPEG = b"\xff\xd8\xff\xe0ask-frame-bytes"

    def setUp(self):
        super().setUp()
        self.feedback_root = os.path.join(self._tmp.name, "feedback")
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=self.feedback_root)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def frame(self, name=FRAME, body=JPEG, mtime=2_000_000):
        path = os.path.join(self.uncertain, name)
        with open(path, "wb") as fh:
            fh.write(body)
        os.utime(path, (mtime, mtime))
        return path

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post_answer(self, values):
        return self.fetch(
            "/answer", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))

    def filed(self, verdict):
        folder = os.path.join(self.feedback_root, verdict)
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    # -- status + page -------------------------------------------

    def test_status_ask_object_newest_frame_and_counts(self):
        self.frame(self.OLDER, mtime=1_000_000)
        self.frame(self.FRAME, mtime=2_000_000)
        ask = self.state.status()["ask"]
        self.assertEqual(ask["awaiting"], 2)
        self.assertEqual(ask["yes"], 0)
        self.assertEqual(ask["no"], 0)
        self.assertEqual(ask["next"], {
            "filename": self.FRAME,
            "timestamp": "2026-10-24T11:31:00",
            "confidence": 0.42,
        })

    def test_status_ask_empty_state(self):
        ask = self.state.status()["ask"]
        self.assertEqual(
            ask, {"awaiting": 0, "yes": 0, "no": 0, "boxed": 0,
                  "boxed_per_class": {}, "object_lessons": 0,
                  "next": None, "frames": []})

    def test_page_contains_ask_card_and_empty_states(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for marker in (
                "Is this your pet?",
                "Yes — that",
                ">No</button>",
                "Nothing to ask right now — when the AI",
                "show up here",
                "Waiting to ask: ",
                "Lessons saved: ",
                "ask spot needs AI detection on",
                'src="uncertain/',  # the frame image route in JS
                ):
            self.assertIn(marker, text)

    def test_page_ask_captions_motion_when_ai_off_ai_when_on(self):
        # v1.5.5 hotfix: the two honest captions. With the AI
        # off a queued frame was set aside by MOVEMENT — the
        # card must say that (never "the AI was …% sure") and
        # note answers still save as lessons; the AI wording
        # stays for when the AI is on.
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn(
            "Movement set this one aside — the AI isn't on yet", text)
        self.assertIn("Your answers still save as lessons", text)
        self.assertIn('ai.ai_on ? "ask:" : "ask-motion:"', text)
        self.assertIn('"the AI was " + Math.round(', text)

    # -- frame serving ---------------------------------------------

    def test_uncertain_frame_over_http_exact_bytes(self):
        self.frame()
        code, body = self.fetch("/uncertain/" + self.FRAME)
        self.assertEqual(code, 200)
        self.assertEqual(body, self.JPEG)

    def test_uncertain_traversal_and_missing_over_http_404(self):
        self.frame()
        for path in ("/uncertain/..%2f..%2ffeedback",
                     "/uncertain/%2e%2e%2fsecret.jpg",
                     "/uncertain/" + self.OLDER,  # well-formed, absent
                     "/uncertain/notes.txt"):
            code, _ = self.fetch(path)
            self.assertEqual(code, 404, path)
        self.assertIsNone(self.state.uncertain_bytes("../" + self.FRAME))
        self.assertIsNone(self.state.uncertain_bytes("a/" + self.FRAME))
        self.assertIsNone(self.state.uncertain_bytes(""))

    # -- answering ---------------------------------------------------

    def test_answer_yes_files_lesson_and_updates_counts(self):
        src = self.frame()
        code, body = self.post_answer({
            "token": self.state.form_token,
            "frame": self.FRAME, "verdict": "yes"})
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["awaiting"], 0)
        self.assertEqual(payload["yes"], 1)
        self.assertEqual(payload["no"], 0)
        self.assertIsNone(payload["ask"]["next"])
        # The lesson is filed with its picture; the original is
        # gone, so it is never asked twice.
        self.assertEqual(self.filed("yes"), [self.FRAME])
        with open(os.path.join(
                self.feedback_root, "yes", self.FRAME), "rb") as fh:
            self.assertEqual(fh.read(), self.JPEG)
        self.assertFalse(os.path.exists(src))
        with open(os.path.join(
                self.feedback_root, "verdicts.jsonl"),
                encoding="utf-8") as fh:
            lines = [json.loads(line) for line in fh if line.strip()]
        self.assertEqual(len(lines), 1)
        self.assertEqual(lines[0]["verdict"], "yes")
        self.assertEqual(lines[0]["source_frame"], src)
        # And the state agrees on the next status read.
        ask = self.state.status()["ask"]
        self.assertEqual((ask["awaiting"], ask["yes"], ask["no"]), (0, 1, 0))

    def test_answer_no_files_under_no(self):
        self.frame()
        code, _ = self.post_answer({
            "token": self.state.form_token,
            "frame": self.FRAME, "verdict": "no"})
        self.assertEqual(code, 200)
        # v1.6.0: the "no" lesson is the image plus its EMPTY
        # label file — a training-ready negative pair.
        self.assertEqual(
            self.filed("no"),
            [self.FRAME, self.FRAME[:-len(".jpg")] + ".txt"])
        label = os.path.join(
            self.feedback_root, "no",
            self.FRAME[:-len(".jpg")] + ".txt")
        with open(label, "rb") as fh:
            self.assertEqual(fh.read(), b"")
        self.assertEqual(self.filed("yes"), [])

    def test_answer_token_failures_403_and_file_nothing(self):
        src = self.frame()
        for values in (
                {"frame": self.FRAME, "verdict": "yes"},  # no token
                {"token": "not-the-token",
                 "frame": self.FRAME, "verdict": "yes"}):
            code, _ = self.post_answer(values)
            self.assertEqual(code, 403)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("yes"), [])
        self.assertFalse(os.path.exists(
            os.path.join(self.feedback_root, "verdicts.jsonl")))

    def test_answer_bad_verdict_400_and_files_nothing(self):
        src = self.frame()
        code, _ = self.post_answer({
            "token": self.state.form_token,
            "frame": self.FRAME, "verdict": "maybe"})
        self.assertEqual(code, 400)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("yes"), [])
        self.assertEqual(self.filed("no"), [])

    def test_answer_traversal_400_and_files_nothing(self):
        src = self.frame()
        for bad in ("../" + self.FRAME, "sub/" + self.FRAME, ".."):
            code, _ = self.post_answer({
                "token": self.state.form_token,
                "frame": bad, "verdict": "yes"})
            self.assertEqual(code, 400, bad)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("yes"), [])

    def test_answer_missing_frame_404(self):
        code, _ = self.post_answer({
            "token": self.state.form_token,
            "frame": self.OLDER, "verdict": "yes"})  # well-formed, absent
        self.assertEqual(code, 404)
        self.assertEqual(self.filed("yes"), [])

    def test_answer_on_other_paths_still_405(self):
        code, _ = self.fetch(
            "/answers", method="POST",
            data=urllib.parse.urlencode({
                "token": self.state.form_token,
                "frame": self.FRAME, "verdict": "yes"}).encode("utf-8"))
        self.assertEqual(code, 405)


class TestPanelZonesSaves(PanelStateCase):
    """The Zones drawer form (v1.6.0; Zones v2 in v1.7.0): a
    third scoped form on the SAME POST /settings endpoint
    (_form=zones). Since v1.7.0 it carries only zones_json,
    and the writer keeps the three classic options in sync
    with it; the v1.6.0 classic-keys shape still parses for
    compatibility. Pinned end-to-end through the real
    SelfConfigWriter in both directions: a zones save changes
    exactly the zones (zones_json + the synced classics) and
    preserves everything else (model_path included); a
    settings save that carries no zone keys and no zones_json
    preserves the zones instead of fabricating values."""

    MODEL = "/share/animal_detector/bearded_dragon.onnx"

    def setUp(self):
        super().setUp()
        from config import DEFAULTS
        import main as worker_main

        self.current = dict(DEFAULTS)
        self.current.update({
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
            "model_path": self.MODEL,
            "activity_enabled": True,
        })
        self.calls = []
        self.writer = SelfConfigWriter(
            self.current, transport=self._transport)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _transport(self, method, path, payload):
        self.calls.append((method, path, payload))
        return 200, b"{}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post(self, values):
        return self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))

    def written_options(self):
        calls = [payload for _m, path, payload in self.calls
                 if path.endswith("/options")]
        self.assertEqual(len(calls), 1)
        return calls[0]["options"]

    def zones_post(self, **zones):
        values = {
            "token": self.state.form_token,
            "_form": "zones",
            "basking_zone": "0.55,0.05,0.95,0.45",
            "hide_zone": "0.02,0.55,0.30,0.95",
            "feed_zone": "0.40,0.60,0.60,0.95",
        }
        values.update(zones)
        return self.post(values)

    def test_zones_save_changes_only_the_three_zones(self):
        code, body = self.zones_post(basking_zone="0.10,0.10,0.50,0.50")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(written["basking_zone"], [0.10, 0.10, 0.50, 0.50])
        self.assertEqual(written["hide_zone"], [0.02, 0.55, 0.30, 0.95])
        self.assertEqual(written["feed_zone"], [0.40, 0.60, 0.60, 0.95])
        # Everything the zones post did NOT carry survives.
        self.assertEqual(written["model_path"], self.MODEL)
        self.assertEqual(written["camera_entity"], "camera.terrarium")
        self.assertEqual(written["scan_interval"], 10)
        self.assertTrue(written["activity_enabled"])
        self.assertEqual(set(written), set(OPTION_KINDS))

    def test_zones_save_normalizes_reversed_and_clamps(self):
        code, _body = self.zones_post(
            basking_zone="0.9,0.9,0.1,0.1",
            hide_zone="-0.5,0.0,1.5,1.0")
        self.assertEqual(code, 200)
        written = self.written_options()
        self.assertEqual(written["basking_zone"], [0.1, 0.1, 0.9, 0.9])
        self.assertEqual(written["hide_zone"], [0.0, 0.0, 1.0, 1.0])

    def test_zones_save_too_small_is_400_and_writes_nothing(self):
        code, _body = self.zones_post(basking_zone="0.40,0.40,0.405,0.90")
        self.assertEqual(code, 400)
        self.assertEqual(self.calls, [])

    def test_zones_save_without_token_is_403_and_writes_nothing(self):
        code, _body = self.post({
            "_form": "zones",
            "basking_zone": "0.1,0.1,0.5,0.5",
            "hide_zone": "0.02,0.55,0.30,0.95",
            "feed_zone": "0.40,0.60,0.60,0.95",
        })
        self.assertEqual(code, 403)
        self.assertEqual(self.calls, [])

    def test_settings_save_without_zone_keys_preserves_zones(self):
        values = form_values(
            settings_fields(), token=self.state.form_token,
            _form="settings", scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        # The v1.6.0 settings form submits neither model_path
        # (disabled chooser field lives in the Teach spot) nor
        # the zone keys (disabled numeric views; the Zones
        # drawer owns them now) nor zones_json (v1.7.0 — the
        # drawer's storage, fenced the same way).
        for key in ("model_path", "basking_zone", "hide_zone",
                    "feed_zone", "zones_json"):
            del values[key]
        code, body = self.post(values)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(written["scan_interval"], 25)  # it saved
        self.assertEqual(written["basking_zone"], [0.55, 0.05, 0.95, 0.45])
        self.assertEqual(written["hide_zone"], [0.02, 0.55, 0.30, 0.95])
        self.assertEqual(written["feed_zone"], [0.40, 0.60, 0.60, 0.95])
        self.assertEqual(written["zones_json"], "")
        self.assertEqual(written["model_path"], self.MODEL)

    def test_preexisting_zone_config_survives_and_reaches_drawer(self):
        # A calibration drawn before this update (stored values,
        # the tracker's storage) must load into the drawer
        # intact and survive both save directions — never wiped.
        # The drawer's canvas is rendered from the status
        # settings, so pin those values end-to-end first.
        custom = {
            "basking_zone": [0.11, 0.12, 0.44, 0.40],
            "hide_zone": [0.05, 0.50, 0.25, 0.90],
            "feed_zone": [0.50, 0.55, 0.70, 0.90],
        }
        self.writer._current.update(custom)
        import main as worker_main

        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.writer._current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        shown = state.status()["settings"]
        for key, value in custom.items():
            self.assertEqual(shown[key], value)  # the drawer reads these
        # The seeded drawer state (v1.7.0): with zones_json
        # empty, the status zone list IS the calibration, as
        # three rects with the classic names.
        seeded = state.status()["zones"]
        self.assertEqual(
            [(z["classic"], z["name"], z["shape"], z["points"])
             for z in seeded],
            [("basking", "Basking", "rect",
              [[0.11, 0.12], [0.44, 0.40]]),
             ("hide", "Hide", "rect",
              [[0.05, 0.50], [0.25, 0.90]]),
             ("feed", "Feed", "rect",
              [[0.50, 0.55], [0.70, 0.90]])])
        # A settings save carrying no zone keys keeps them…
        values = form_values(
            settings_fields(), token=self.state.form_token,
            _form="settings", scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        for key in ("model_path", "basking_zone", "hide_zone",
                    "feed_zone", "zones_json"):
            del values[key]
        code, body = self.post(values)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        for key, value in custom.items():
            self.assertEqual(written[key], value)
        # …and a zones save restating the same drawn values
        # writes exactly them back, everything else preserved.
        self.calls.clear()
        code, body = self.zones_post(
            basking_zone="0.11,0.12,0.44,0.40",
            hide_zone="0.05,0.50,0.25,0.90",
            feed_zone="0.50,0.55,0.70,0.90")
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        for key, value in custom.items():
            self.assertEqual(written[key], value)
        self.assertEqual(written["model_path"], self.MODEL)

    def test_page_has_zones_section_and_scoped_form(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for marker in (
                "<h2 id=\"sec-zones\">Zones</h2>",
                '<div id="zones">',
                "Save zones",
                "data-zonechip",
                "Basking", "Hide", "Feed",
                '_form: "zones"',
                "Zones are drawn on a frozen frame from the live view.",
                "Zones are drawn on the newest snapshot",
                "No picture yet",
                # The settings form's numeric zone fields are
                # disabled views now — they cannot submit.
                'data-zone-field="1"',
                "Draw these in the Zones section",
                # Zones v2 (v1.7.0): delete, custom marks,
                # outline drawing, visible filled outlines,
                # and the honest tracker hint.
                "Remove this zone",
                "Add a mark",
                "data-addclassic",
                "Rectangle", "Outline",
                "Finish outline", "Undo point", "Cancel drawing",
                "closeOutline", "undoOutlinePoint", "removeZone",
                "addCustomMark", "validateZoneName",
                "tracks time in",
                "labels on the picture",
                "<polygon",
                "zones_json",
                'data-zones-json-field="1"',
                ):
            self.assertIn(marker, text)
        # The Zones section is its own section, after Teach.
        self.assertLess(
            text.index(">Teach the AI</h2>"),
            text.index(">Zones</h2>"))



class TestPanelZonesV2(PanelStateCase):
    """Zones v2 (v1.7.0): the zones save carries ONLY
    zones_json; the writer keeps the three classic options in
    sync (bounding rect per classic, [] when a classic is
    removed) so the activity tracker reads the same
    rectangles as always. Custom marks ride along as labels;
    name/shape validation refuses bad lists before any
    write; the status zone list seeds from the classics when
    zones_json is empty and falls back to that seed — never
    a crash — when a saved zones_json is malformed."""

    MODEL = "/share/animal_detector/bearded_dragon.onnx"
    BASK = {"id": "basking", "name": "Basking", "classic": "basking",
            "shape": "rect", "points": [[0.55, 0.05], [0.95, 0.45]]}
    HIDE = {"id": "hide", "name": "Hide", "classic": "hide",
            "shape": "rect", "points": [[0.02, 0.55], [0.30, 0.95]]}
    FEED = {"id": "feed", "name": "Feed", "classic": "feed",
            "shape": "rect", "points": [[0.40, 0.60], [0.60, 0.95]]}
    ROCK = {"id": "custom-rock", "name": "Rock", "classic": None,
            "shape": "poly",
            "points": [[0.10, 0.10], [0.30, 0.10], [0.20, 0.30]]}

    def setUp(self):
        super().setUp()
        from config import DEFAULTS
        import main as worker_main

        self.current = dict(DEFAULTS)
        self.current.update({
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
            "model_path": self.MODEL,
            "activity_enabled": True,
        })
        self.calls = []
        self.writer = SelfConfigWriter(
            self.current, transport=self._transport)
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(self.current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def _transport(self, method, path, payload):
        self.calls.append((method, path, payload))
        return 200, b"{}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post_zones(self, zones):
        return self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode({
                "token": self.state.form_token,
                "_form": "zones",
                "zones_json": json.dumps(zones),
            }).encode("utf-8"))

    def post_settings(self, values):
        return self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))

    def written_options(self):
        calls = [payload for _m, path, payload in self.calls
                 if path.endswith("/options")]
        self.assertEqual(len(calls), 1)
        return calls[0]["options"]

    # -- sync: classics follow zones_json ---------------------

    def test_zones_json_save_syncs_classics_and_preserves_rest(self):
        code, body = self.post_zones([self.BASK, self.HIDE, self.FEED])
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(written["basking_zone"], [0.55, 0.05, 0.95, 0.45])
        self.assertEqual(written["hide_zone"], [0.02, 0.55, 0.30, 0.95])
        self.assertEqual(written["feed_zone"], [0.40, 0.60, 0.60, 0.95])
        saved = json.loads(written["zones_json"])
        self.assertEqual([z["name"] for z in saved],
                         ["Basking", "Hide", "Feed"])
        self.assertEqual(written["model_path"], self.MODEL)
        self.assertEqual(written["camera_entity"], "camera.terrarium")
        self.assertTrue(written["activity_enabled"])
        self.assertEqual(set(written), set(OPTION_KINDS))
        self.assertEqual(len(OPTION_KINDS), 68)

    def test_polygon_classic_syncs_its_bounding_rect(self):
        bask_poly = {"id": "basking", "name": "Basking",
                     "classic": "basking", "shape": "poly",
                     "points": [[0.50, 0.10], [0.90, 0.05],
                                [0.95, 0.40], [0.60, 0.45]]}
        code, _body = self.post_zones([bask_poly, self.HIDE, self.FEED])
        self.assertEqual(code, 200)
        written = self.written_options()
        self.assertEqual(written["basking_zone"], [0.50, 0.05, 0.95, 0.45])
        saved = json.loads(written["zones_json"])
        self.assertEqual(saved[0]["shape"], "poly")
        self.assertEqual(len(saved[0]["points"]), 4)

    # -- delete ------------------------------------------------

    def test_delete_classic_zone_writes_empty_list(self):
        # The owner's complaint: "I can't get rid of the
        # hiding." A zones list without Hide saves with
        # hide_zone [] — removed, not defaulted back.
        code, _body = self.post_zones([self.BASK, self.FEED])
        self.assertEqual(code, 200)
        written = self.written_options()
        self.assertEqual(written["hide_zone"], [])
        self.assertEqual(written["basking_zone"], [0.55, 0.05, 0.95, 0.45])
        self.assertEqual(
            [z["classic"] for z in json.loads(written["zones_json"])],
            ["basking", "feed"])

    def test_removed_classic_can_be_readded_by_drawing_again(self):
        code, _body = self.post_zones([self.BASK, self.FEED])
        self.assertEqual(code, 200)
        self.assertEqual(self.written_options()["hide_zone"], [])
        self.calls.clear()
        code, _body = self.post_zones([self.BASK, self.HIDE, self.FEED])
        self.assertEqual(code, 200)
        self.assertEqual(
            self.written_options()["hide_zone"], [0.02, 0.55, 0.30, 0.95])

    def test_delete_custom_mark(self):
        code, _body = self.post_zones(
            [self.BASK, self.HIDE, self.FEED, self.ROCK])
        self.assertEqual(code, 200)
        self.calls.clear()
        code, _body = self.post_zones([self.BASK, self.HIDE, self.FEED])
        self.assertEqual(code, 200)
        written = self.written_options()
        self.assertEqual(
            [z["name"] for z in json.loads(written["zones_json"])],
            ["Basking", "Hide", "Feed"])
        self.assertEqual(written["hide_zone"], [0.02, 0.55, 0.30, 0.95])

    def test_delete_everything_writes_empty_list_and_no_zones(self):
        code, _body = self.post_zones([])
        self.assertEqual(code, 200)
        written = self.written_options()
        self.assertEqual(written["zones_json"], "[]")
        self.assertEqual(written["basking_zone"], [])
        self.assertEqual(written["hide_zone"], [])
        self.assertEqual(written["feed_zone"], [])

    def test_status_zones_follow_a_removal_without_a_restart(self):
        # The owner's complaint: "can't remove Basking." The
        # Supervisor options WERE written (his report shows
        # feed_zone [] and hide_zone []), but the panel kept
        # showing Basking: status() read the startup settings,
        # so the next 3-second tick put the removed zone
        # straight back on the picture — and tapping "Save
        # zones" after that (as the hint told him to) re-saved
        # it for real. A removal must be visible in status at
        # once, before any restart.
        code, _body = self.post_zones([self.FEED])
        self.assertEqual(code, 200)
        status = self.state.status()
        self.assertEqual(
            [z["classic"] for z in status["zones"]], ["feed"])
        self.assertEqual(status["settings"]["basking_zone"], [])
        self.assertEqual(status["settings"]["hide_zone"], [])
        # And removing the last zone too: status must show none.
        self.calls.clear()
        code, _body = self.post_zones([])
        self.assertEqual(code, 200)
        status = self.state.status()
        self.assertEqual(status["zones"], [])
        self.assertEqual(status["settings"]["basking_zone"], [])
        self.assertEqual(status["settings"]["feed_zone"], [])

    # -- custom marks + name validation -------------------------

    def test_add_custom_mark_keeps_classics_untouched(self):
        code, _body = self.post_zones(
            [self.BASK, self.HIDE, self.FEED, self.ROCK])
        self.assertEqual(code, 200)
        written = self.written_options()
        saved = json.loads(written["zones_json"])
        self.assertEqual(saved[-1]["name"], "Rock")
        self.assertIsNone(saved[-1]["classic"])
        self.assertEqual(saved[-1]["shape"], "poly")
        self.assertEqual(written["basking_zone"], [0.55, 0.05, 0.95, 0.45])

    def test_add_custom_bad_names_refused_and_write_nothing(self):
        for zones in (
                # empty name
                [dict(self.ROCK, name="  ")],
                # too long
                [dict(self.ROCK, name="x" * 41)],
                # duplicate of a classic, case-insensitive
                [self.BASK, dict(self.ROCK, name="basking")],
                # duplicate customs, case-insensitive
                [self.ROCK, dict(self.ROCK, id="custom-rock-2",
                                 name="ROCK")],
                ):
            code, _body = self.post_zones(zones)
            self.assertEqual(code, 400, zones)
        self.assertEqual(self.calls, [])

    def test_outline_needs_at_least_three_points(self):
        bad = dict(self.ROCK, points=[[0.1, 0.1], [0.3, 0.3]])
        code, _body = self.post_zones([bad])
        self.assertEqual(code, 400)
        self.assertEqual(self.calls, [])

    def test_malformed_zones_json_refused_and_writes_nothing(self):
        for raw in ("not json", "{}", '[{"id": 1}]',
                    '[{"id":"a","name":"A","classic":null,'
                    '"shape":"rect","points":[[2,0],[0.5,0.5]]}]',
                    '[{"id":"a","name":"A","classic":"attic",'
                    '"shape":"rect","points":[[0,0],[0.5,0.5]]}]',
                    '[{"id":"a","name":"A","classic":null,'
                    '"shape":"rect","points":[[0.4,0.4],[0.405,0.9]]}]',
                    ):
            code, _body = self.fetch(
                "/settings", method="POST",
                data=urllib.parse.urlencode({
                    "token": self.state.form_token,
                    "_form": "zones", "zones_json": raw,
                }).encode("utf-8"))
            self.assertEqual(code, 400, raw)
        self.assertEqual(self.calls, [])

    def test_zones_save_without_token_is_403(self):
        code, _body = self.fetch(
            "/settings", method="POST",
            data=urllib.parse.urlencode({
                "_form": "zones", "zones_json": "[]",
            }).encode("utf-8"))
        self.assertEqual(code, 403)
        self.assertEqual(self.calls, [])

    # -- fences, both directions --------------------------------

    def test_settings_save_preserves_zones_json_and_classics(self):
        zones = [self.BASK, self.HIDE, self.FEED, self.ROCK]
        self.writer._current["zones_json"] = json.dumps(zones)
        values = form_values(
            settings_fields(), token=self.state.form_token,
            _form="settings", scan_interval="25",
            camera_entity="camera.terrarium", notify_service="",
            activity_gap_seconds="300")
        for key in ("model_path", "basking_zone", "hide_zone",
                    "feed_zone", "zones_json"):
            del values[key]
        code, body = self.post_settings(values)
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        written = self.written_options()
        self.assertEqual(json.loads(written["zones_json"]), zones)
        self.assertEqual(written["basking_zone"], [0.55, 0.05, 0.95, 0.45])
        self.assertEqual(written["hide_zone"], [0.02, 0.55, 0.30, 0.95])

    # -- status: seed, parse, fallback ---------------------------

    def test_status_zones_seed_from_classics_when_json_empty(self):
        zones = self.state.status()["zones"]
        self.assertEqual(
            [(z["classic"], z["shape"], z["points"]) for z in zones],
            [("basking", "rect", [[0.55, 0.05], [0.95, 0.45]]),
             ("hide", "rect", [[0.02, 0.55], [0.30, 0.95]]),
             ("feed", "rect", [[0.40, 0.60], [0.60, 0.95]])])

    def test_status_zones_come_from_zones_json_when_set(self):
        import main as worker_main

        current = dict(self.current)
        current["zones_json"] = json.dumps([self.BASK, self.ROCK])
        current["hide_zone"] = []
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        zones = state.status()["zones"]
        self.assertEqual([z["name"] for z in zones], ["Basking", "Rock"])
        self.assertEqual(zones[1]["shape"], "poly")

    def test_status_zones_empty_list_means_no_zones(self):
        import main as worker_main

        current = dict(self.current)
        current["zones_json"] = "[]"
        current["basking_zone"] = []
        current["hide_zone"] = []
        current["feed_zone"] = []
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        self.assertEqual(state.status()["zones"], [])

    def test_status_malformed_zones_json_falls_back_to_seed(self):
        import main as worker_main

        current = dict(self.current)
        current["zones_json"] = "{broken json"
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings=worker_main.panel_settings(current),
            settings_fields=settings_fields(),
            on_save=self.writer.save)
        with self.assertLogs("animal_detector.panel", level="WARNING"):
            zones = state.status()["zones"]  # never raises
        self.assertEqual(
            [z["classic"] for z in zones], ["basking", "hide", "feed"])

    # -- page: outline drawing is JS-level ------------------------

    def test_page_outline_controls_and_close_logic(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for marker in (
                "Finish outline",
                "Undo point",
                "Cancel drawing",
                "Tap the first point again to close the outline",
                "zonesDraft.points.length < 3",
                "at least 3 points",
                "undoOutlinePoint",
                "closeOutline",
                "stroke-dasharray",
                "<polygon",
                ):
            self.assertIn(marker, text)


class TestPanelTeachLive(PanelStateCase):
    """Teach-live (v1.6.0): the live candidate overlay data,
    the frozen live frame, the teach-list data, and answers
    about snapshot and live pictures through POST /answer."""

    FRAME = "uncertain_20261024-113100_0.42.jpg"
    OLDER = "uncertain_20261024-113000_0.30.jpg"
    JPEG = b"\xff\xd8\xff\xe0ask-frame-bytes"
    LIVE = b"\xff\xd8LIVE-FRAME"

    def setUp(self):
        super().setUp()
        self.feedback_root = os.path.join(self._tmp.name, "feedback")
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=self.feedback_root)
        self.state.set_meta(
            confidence_threshold=0.45, uncertainty_low=0.20)
        self.state.attach_live(FakeLiveSource(frames=[self.LIVE]))
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def frame(self, name=FRAME, body=JPEG, mtime=2_000_000):
        path = os.path.join(self.uncertain, name)
        with open(path, "wb") as fh:
            fh.write(body)
        os.utime(path, (mtime, mtime))
        return path

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.headers, exc.read()

    def post_answer(self, values):
        code, _headers, body = self.fetch(
            "/answer", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))
        return code, body

    def filed(self, verdict):
        folder = os.path.join(self.feedback_root, verdict)
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def candidate(self, conf=0.30):
        return {"label": "bearded_dragon", "confidence": conf,
                "box": [0.10, 0.20, 0.50, 0.60]}

    # -- candidate + canvas status --------------------------------

    def test_status_live_candidate_and_uncertain_band(self):
        # v1.7.1 semantics: `candidate` is the UNSURE candidate
        # only — the worker hands threshold-passing detections
        # via update(detections=...) instead (see
        # TestPanelDetectionOverlay below).
        self.state.update(candidate=self.candidate(0.30))
        cand = self.state.status()["live_candidate"]
        self.assertEqual(cand["label"], "bearded_dragon")
        self.assertAlmostEqual(cand["confidence"], 0.30)
        self.assertEqual(cand["box"], [0.10, 0.20, 0.50, 0.60])
        self.assertTrue(cand["uncertain"])  # 0.20 <= 0.30 < 0.45
        self.assertEqual(self.state.status()["detections"], [])
        # A sure detection arrives as a detection, with no
        # unsure candidate riding along: not asked, drawn solid.
        self.state.update(
            candidate=None,
            detections=[{"label": "bearded_dragon", "confidence": 0.90,
                         "box": [0.10, 0.20, 0.50, 0.60]}])
        status = self.state.status()
        self.assertIsNone(status["live_candidate"])
        self.assertEqual(len(status["detections"]), 1)
        self.assertAlmostEqual(
            status["detections"][0]["confidence"], 0.90)
        # An update that does not mention the candidate keeps it.
        self.state.update(candidate=self.candidate(0.30), detections=[])
        self.state.update(camera_ok=True)
        self.assertIsNotNone(self.state.status()["live_candidate"])
        # An explicit None (a cycle with no candidate) clears it.
        self.state.update(candidate=None)
        self.assertIsNone(self.state.status()["live_candidate"])

    def test_status_no_candidate_by_default(self):
        self.assertIsNone(self.state.status()["live_candidate"])
        self.assertEqual(self.state.status()["detections"], [])
        self.assertIsNone(self.state.status()["detection_frame_at"])

    def test_zones_canvas_prefers_live_then_snapshot_then_none(self):
        # Live source attached and ok: the canvas is live.
        self.assertEqual(
            self.state.status()["zones_canvas"],
            {"source": "live", "snapshot": None,
             "frame_at": None, "live_available": True})
        plain = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=self.feedback_root)
        self.assertEqual(
            plain.status()["zones_canvas"],
            {"source": None, "snapshot": None,
             "frame_at": None, "live_available": False})
        self.write_snap(SNAP_A)
        self.assertEqual(
            plain.status()["zones_canvas"],
            {"source": "snapshot", "snapshot": SNAP_A,
             "frame_at": None, "live_available": False})

    def test_ask_frames_list_all_unanswered_newest_first(self):
        self.frame(self.OLDER, mtime=1_000_000)
        self.frame(self.FRAME, mtime=2_000_000)
        ask = self.state.status()["ask"]
        self.assertEqual(
            [f["filename"] for f in ask["frames"]],
            [self.FRAME, self.OLDER])
        self.assertEqual(ask["next"]["filename"], self.FRAME)
        self.assertEqual(ask["boxed"], 0)

    # -- frozen live frame ------------------------------------------

    def test_liveframe_endpoint_serves_and_freezes(self):
        code, headers, body = self.fetch("/liveframe.jpg")
        self.assertEqual(code, 200)
        self.assertEqual(body, self.LIVE)
        freeze_id = headers.get("X-Freeze-Id")
        self.assertTrue(freeze_id)
        self.assertEqual(
            self.state.frozen_live_frame(freeze_id), self.LIVE)
        self.assertIsNone(self.state.frozen_live_frame("99999"))

    def test_liveframe_404_without_live_source(self):
        plain = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain)
        server = PanelServer(plain, 0)
        server.start()
        self.addCleanup(server.stop)
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/liveframe.jpg")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertEqual(code, 404)

    # -- page markers -------------------------------------------------

    def test_page_contains_still_teach_draw_and_list(self):
        code, _headers, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for marker in (
                '<div class="askspot" id="askspot"></div>',
                "Still picture from the latest",
                "Review this picture",
                # v1.8.0: no stream address is asked for anywhere —
                # the live modes are labelled, and the old
                # "add the camera's stream address" copy is gone.
                "Teach is deliberately a still-picture workflow",
                # v1.11.0: the "optional stream URL for a
                # smoother view" copy is gone — the RTSP URL
                # is the only source now, set in Settings.
                "Your pet is elsewhere — draw correct box",
                "draw the box",
                "Draw a box around him",
                "frozen frame from the live view",
                "Drag a rectangle around him",
                # v1.9.0: the review strip is replaced by the
                # teach list; snapshots teach via their Teach
                # buttons (any snapshot, not just the latest).
                "Teach list — pictures",
                "data-teach",
                "data-snapteach",
                "The latest snapshot",
                "liveframe.jpg",
                "Save the box",
                ):
            self.assertIn(marker, text)
        self.assertNotIn("renderTeachLive(s);", text)
        self.assertIn("Your pet is elsewhere — draw correct box", text)
        self.assertIn("startDraw(target));", text)
        self.assertIn('src="frame.jpg?t=', text)
        self.assertNotIn("add the camera's stream address", text)

    # -- boxed answers --------------------------------------------------

    def test_answer_boxed_on_uncertain_files_pair_and_removes(self):
        src = self.frame()
        code, body = self.post_answer({
            "token": self.state.form_token,
            "frame": self.FRAME, "verdict": "boxed",
            "box": "0.10,0.20,0.50,0.60"})
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["boxed"], 1)
        names = self.filed("boxed")
        self.assertEqual(
            names, [self.FRAME, self.FRAME[:-len(".jpg")] + ".txt"])
        label = os.path.join(
            self.feedback_root, "boxed",
            self.FRAME[:-len(".jpg")] + ".txt")
        with open(label, encoding="utf-8") as fh:
            parts = fh.read().split()
        self.assertEqual(parts[0], "0")
        self.assertAlmostEqual(float(parts[1]), 0.30)
        self.assertAlmostEqual(float(parts[2]), 0.40)
        self.assertAlmostEqual(float(parts[3]), 0.40)
        self.assertAlmostEqual(float(parts[4]), 0.40)
        self.assertFalse(os.path.exists(src))  # never asked twice

    def test_answer_boxed_bad_box_400_and_files_nothing(self):
        src = self.frame()
        for values in (
                {"verdict": "boxed"},  # no box at all
                {"verdict": "boxed", "box": "0.1,0.2,0.3"},  # 3 nums
                {"verdict": "boxed", "box": "a,b,c,d"},
                # a sliver: feedback's minimum size refuses it
                {"verdict": "boxed", "box": "0.40,0.40,0.405,0.90"},
                ):
            values.update({"token": self.state.form_token,
                           "frame": self.FRAME})
            code, _ = self.post_answer(values)
            self.assertEqual(code, 400, values)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("boxed"), [])

    # -- snapshot answers ------------------------------------------------

    def test_answer_snapshot_no_copies_and_keeps_snapshot(self):
        self.write_snap(SNAP_A, b"\xff\xd8snapbytes")
        code, body = self.post_answer({
            "token": self.state.form_token, "source": "snapshot",
            "frame": SNAP_A, "verdict": "no"})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(
            self.filed("no"),
            [SNAP_A, SNAP_A[:-len(".jpg")] + ".txt"])
        # The gallery keeps its picture — the lesson is a copy.
        self.assertTrue(
            os.path.exists(os.path.join(self.snaps, SNAP_A)))

    def test_answer_snapshot_boxed(self):
        self.write_snap(SNAP_A, b"\xff\xd8snapbytes")
        code, _body = self.post_answer({
            "token": self.state.form_token, "source": "snapshot",
            "frame": SNAP_A, "verdict": "boxed",
            "box": "0.0,0.0,1.0,1.0"})
        self.assertEqual(code, 200)
        self.assertIn(SNAP_A, self.filed("boxed"))
        self.assertTrue(
            os.path.exists(os.path.join(self.snaps, SNAP_A)))

    def test_answer_snapshot_missing_and_traversal(self):
        self.write_snap(SNAP_A)
        code, _ = self.post_answer({
            "token": self.state.form_token, "source": "snapshot",
            "frame": SNAP_B, "verdict": "yes"})  # well-formed, absent
        self.assertEqual(code, 404)
        code, _ = self.post_answer({
            "token": self.state.form_token, "source": "snapshot",
            "frame": "../" + SNAP_A, "verdict": "yes"})
        self.assertEqual(code, 400)
        self.assertEqual(self.filed("yes"), [])

    # -- live answers ------------------------------------------------------

    def test_answer_live_yes_files_the_live_frame(self):
        code, body = self.post_answer({
            "token": self.state.form_token, "source": "live",
            "frame": "live", "verdict": "yes"})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        names = [n for n in self.filed("yes") if n.endswith(".jpg")]
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].startswith("live_"))
        with open(os.path.join(
                self.feedback_root, "yes", names[0]), "rb") as fh:
            self.assertEqual(fh.read(), self.LIVE)

    def test_answer_live_boxed_with_freeze_files_frozen_frame(self):
        _code, headers, _body = self.fetch("/liveframe.jpg")
        freeze_id = headers.get("X-Freeze-Id")
        code, body = self.post_answer({
            "token": self.state.form_token, "source": "live",
            "frame": "live", "verdict": "boxed",
            "box": "0.10,0.20,0.50,0.60", "freeze_id": freeze_id})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["boxed"], 1)
        names = [n for n in self.filed("boxed") if n.endswith(".jpg")]
        self.assertEqual(len(names), 1)
        with open(os.path.join(
                self.feedback_root, "boxed", names[0]), "rb") as fh:
            self.assertEqual(fh.read(), self.LIVE)

    def test_answer_live_boxed_stale_freeze_is_400(self):
        code, _body = self.post_answer({
            "token": self.state.form_token, "source": "live",
            "frame": "live", "verdict": "boxed",
            "box": "0.10,0.20,0.50,0.60", "freeze_id": "99999"})
        self.assertEqual(code, 400)
        self.assertEqual(self.filed("boxed"), [])

    def test_answer_live_without_live_source_is_404(self):
        plain = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=self.feedback_root)
        server = PanelServer(plain, 0)
        server.start()
        self.addCleanup(server.stop)
        req = urllib.request.Request(
            f"http://127.0.0.1:{server.port}/answer",
            data=urllib.parse.urlencode({
                "token": plain.form_token, "source": "live",
                "frame": "live", "verdict": "yes"}).encode("utf-8"),
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertEqual(code, 404)

    def test_answer_bad_source_is_400(self):
        self.frame()
        code, _ = self.post_answer({
            "token": self.state.form_token, "source": "elsewhere",
            "frame": self.FRAME, "verdict": "yes"})
        self.assertEqual(code, 400)
        self.assertEqual(self.filed("yes"), [])


class TestPanelTeachList(PanelStateCase):
    """Teach list (v1.9.0): the waiting pictures as a full list
    (newest first, thumbnail + time + AI-% or "from motion"),
    teach from ANY snapshot, and the read-only "Lessons you've
    given" list — all through the existing /answer path, no
    new write. The list count and the "Frames to label" tile
    are the same number from the same source."""

    FRAME = "uncertain_20261024-113100_0.42.jpg"
    OLDER = "uncertain_20261024-113000_0.30.jpg"
    OLDEST = "uncertain_20261024-112900_0.25.jpg"
    JPEG = b"\xff\xd8\xff\xe0teach-list-frame"

    def setUp(self):
        super().setUp()
        self.feedback_root = os.path.join(self._tmp.name, "feedback")
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=self.feedback_root)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def frame(self, name=FRAME, body=JPEG, mtime=2_000_000):
        path = os.path.join(self.uncertain, name)
        with open(path, "wb") as fh:
            fh.write(body)
        os.utime(path, (mtime, mtime))
        return path

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post_answer(self, values):
        return self.fetch(
            "/answer", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))

    def post_raw(self, path, values=None):
        return self.fetch(
            path, method="POST",
            data=urllib.parse.urlencode(values or {}).encode("utf-8"))

    def filed(self, verdict):
        folder = os.path.join(self.feedback_root, verdict)
        return sorted(os.listdir(folder)) if os.path.isdir(folder) else []

    def index_lines(self):
        path = os.path.join(self.feedback_root, "verdicts.jsonl")
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as fh:
            return [json.loads(line) for line in fh if line.strip()]

    # -- the list itself -------------------------------------------

    def test_list_ordering_metadata_and_count_parity(self):
        self.frame(self.OLDEST, mtime=1_000_000)
        self.frame(self.FRAME, mtime=3_000_000)
        self.frame(self.OLDER, mtime=2_000_000)
        status = self.state.status()
        frames = status["ask"]["frames"]
        # Newest first, with the metadata the collector recorded.
        self.assertEqual(
            [f["filename"] for f in frames],
            [self.FRAME, self.OLDER, self.OLDEST])
        self.assertEqual(frames[0]["timestamp"], "2026-10-24T11:31:00")
        self.assertEqual(frames[0]["confidence"], 0.42)
        self.assertEqual(frames[2]["confidence"], 0.25)
        # Count parity: list, ask awaiting and the tile's source
        # are one number from one source.
        self.assertEqual(status["ask"]["awaiting"], 3)
        self.assertEqual(status["uncertain_waiting"], 3)
        self.assertEqual(
            status["uncertain_waiting"], len(frames))

    def test_page_teach_list_markers_ai_and_motion_captions(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        for marker in (
                '<div id="teachlist">',
                '<div id="lessons">',
                "Teach list — pictures",
                "data-teach",
                # AI caption rule (v1.5.5, carried into the list):
                '"the AI was " + Math.round(f.confidence * 100)',
                # The honest motion label when the AI is off:
                "from motion",
                "Movement set this one aside",
                # Empty states, said plainly:
                "No pictures waiting to teach",
                "Lessons you've given",
                "No lessons yet",
                # Snapshot teach affordance + lessons thumbnails:
                "data-snapteach",
                ">Teach</button>",
                "lessons/",
                "Showing latest ",
                ):
            self.assertIn(marker, text)
        # The strip is gone — subsumed, not duplicated.
        self.assertNotIn('<div id="reviewstrip">', text)
        self.assertNotIn("Still to answer", text)
        self.assertNotIn("renderReview", text)

    def test_empty_states_in_status(self):
        status = self.state.status()
        self.assertEqual(status["ask"]["frames"], [])
        self.assertEqual(status["uncertain_waiting"], 0)
        self.assertEqual(status["lessons"], [])
        self.assertEqual(status["lessons_total"], 0)

    # -- teach from a row -------------------------------------------

    def test_teach_from_row_files_lesson_and_row_leaves(self):
        older_path = self.frame(self.OLDER, mtime=1_000_000)
        self.frame(self.FRAME, mtime=2_000_000)
        # Answer the OLDER row specifically — not the newest,
        # which is what the default ask would have shown.
        code, body = self.post_answer({
            "token": self.state.form_token,
            "frame": self.OLDER, "verdict": "no"})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertFalse(os.path.exists(older_path))
        self.assertIn(self.OLDER, self.filed("no"))
        status = self.state.status()
        self.assertEqual(
            [f["filename"] for f in status["ask"]["frames"]],
            [self.FRAME])
        self.assertEqual(status["uncertain_waiting"], 1)
        self.assertEqual(status["ask"]["awaiting"], 1)
        # …and the lesson shows in the lessons list.
        self.assertEqual(status["lessons_total"], 1)
        (lesson,) = status["lessons"]
        self.assertEqual(lesson["verdict"], "no")
        self.assertEqual(lesson["stored_name"], self.OLDER)

    def test_teach_from_row_boxed(self):
        self.frame(self.OLDER, mtime=1_000_000)
        code, _ = self.post_answer({
            "token": self.state.form_token,
            "frame": self.OLDER, "verdict": "boxed",
            "box": "0.10,0.20,0.50,0.60"})
        self.assertEqual(code, 200)
        (lesson,) = self.state.status()["lessons"]
        self.assertEqual(lesson["verdict"], "boxed")
        self.assertEqual(lesson["box"], [0.10, 0.20, 0.50, 0.60])

    # -- teach from any snapshot -------------------------------------

    def test_teach_from_any_snapshot_not_just_latest(self):
        self.write_snap(SNAP_A, b"\xff\xd8snap-a")
        self.write_snap(SNAP_B, b"\xff\xd8snap-b")  # B is latest
        # Teach from A — the OLDER snapshot, unreachable before
        # v1.9.0 (the ask only ever offered the latest).
        code, body = self.post_answer({
            "token": self.state.form_token, "source": "snapshot",
            "frame": SNAP_A, "verdict": "yes"})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertIn(SNAP_A, self.filed("yes"))
        # The snapshot itself stays in the gallery.
        self.assertTrue(os.path.exists(os.path.join(self.snaps, SNAP_A)))
        self.assertTrue(os.path.exists(os.path.join(self.snaps, SNAP_B)))
        # The source is marked: verdicts.jsonl records the
        # snapshot's own path as the lesson's source_frame.
        (line,) = self.index_lines()
        self.assertEqual(line["verdict"], "yes")
        self.assertTrue(line["source_frame"].endswith(SNAP_A))
        self.assertIn("snapshots", line["source_frame"])
        (lesson,) = self.state.status()["lessons"]
        self.assertEqual(lesson["stored_name"], SNAP_A)
        self.assertTrue(lesson["source_frame"].endswith(SNAP_A))

    def test_teach_from_snapshot_boxed_keeps_snapshot(self):
        self.write_snap(SNAP_B, b"\xff\xd8snap-b")
        code, _ = self.post_answer({
            "token": self.state.form_token, "source": "snapshot",
            "frame": SNAP_B, "verdict": "boxed",
            "box": "0.0,0.0,1.0,1.0"})
        self.assertEqual(code, 200)
        self.assertIn(SNAP_B, self.filed("boxed"))
        self.assertTrue(os.path.exists(os.path.join(self.snaps, SNAP_B)))

    # -- lessons list --------------------------------------------------

    def test_lessons_list_newest_first_incl_boxed(self):
        self.frame(self.OLDEST, mtime=1_000_000)
        self.frame(self.OLDER, mtime=2_000_000)
        self.frame(self.FRAME, mtime=3_000_000)
        self.post_answer({"token": self.state.form_token,
                          "frame": self.OLDEST, "verdict": "yes"})
        self.post_answer({"token": self.state.form_token,
                          "frame": self.OLDER, "verdict": "no"})
        self.post_answer({"token": self.state.form_token,
                          "frame": self.FRAME, "verdict": "boxed",
                          "box": "0.10,0.20,0.50,0.60"})
        status = self.state.status()
        self.assertEqual(status["lessons_total"], 3)
        self.assertEqual(
            [(l["stored_name"], l["verdict"]) for l in status["lessons"]],
            [(self.FRAME, "boxed"), (self.OLDER, "no"),
             (self.OLDEST, "yes")])
        self.assertTrue(all(l["ts"] for l in status["lessons"]))
        self.assertEqual(status["lessons"][0]["box"],
                         [0.10, 0.20, 0.50, 0.60])
        self.assertIsNone(status["lessons"][1]["box"])

    def test_lessons_cap_and_total(self):
        import feedback as feedback_mod

        for i in range(25):
            feedback_mod.record_verdict_bytes(
                self.JPEG, f"live_20261024-1200{i:02d}.jpg",
                "yes", self.feedback_root)
        status = self.state.status()
        self.assertEqual(status["lessons_total"], 25)
        self.assertEqual(len(status["lessons"]), 20)
        self.assertEqual(status["lessons"][0]["stored_name"],
                         "live_20261024-120024.jpg")
        self.assertEqual(status["lessons"][-1]["stored_name"],
                         "live_20261024-120005.jpg")

    def test_lessons_collapsed_by_default_with_count(self):
        # v1.11.0: "Lessons you've given" is collapsed by
        # default — header row with the count, tap to expand.
        # The rows render only when expanded; the collapsed
        # state is panel-local and survives the 3s status
        # tick because the rebuild key includes open/shut.
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn("let lessonsOpen = false;", text)
        self.assertIn("Lessons you", text)
        self.assertIn("(' + total + ')'", text)
        self.assertIn("Collapsed — tap above to see the", text)
        # Rows exist only in the expanded branch, after the
        # collapsed placeholder (scoped to renderLessons —
        # the CSS defines .lessonrow earlier in the page).
        fn = text[text.index("function renderLessons(s)"):
                  text.index("// Draw the box")]
        self.assertLess(fn.index("Collapsed — tap above"),
                        fn.index("lessonrow"))
        # Toggle + tick-survival: the key carries open/shut,
        # the guard skips rebuilds when nothing changed, and
        # the tap flips the flag and forces a rebuild.
        self.assertIn("(lessonsOpen ? \"open\" : \"shut\")", text)
        self.assertIn("if (key === lessonsKey) return;", text)
        self.assertIn("data-lessons-toggle", text)
        self.assertIn("lessonsOpen = !lessonsOpen;", text)
        # Collapsing hides the list only — the lessons data
        # (verdicts + filed pictures) is untouched.
        import feedback as feedback_mod

        feedback_mod.record_verdict_bytes(
            self.JPEG, "live_20261024-120000.jpg", "yes",
            self.feedback_root)
        self.assertEqual(self.state.status()["lessons_total"], 1)

    def test_lesson_thumbnail_route_and_refusals(self):
        self.frame()
        self.post_answer({"token": self.state.form_token,
                          "frame": self.FRAME, "verdict": "yes"})
        code, body = self.fetch("/lessons/yes/" + self.FRAME)
        self.assertEqual(code, 200)
        self.assertEqual(body, self.JPEG)
        for path in (
                "/lessons/no/" + self.FRAME,         # wrong folder
                "/lessons/yes/" + self.OLDER,        # not a lesson
                "/lessons/boxed/" + self.FRAME,      # wrong folder
                "/lessons/evil/" + self.FRAME,       # bad verdict
                "/lessons/yes/..%2f..%2fverdicts.jsonl",
                "/lessons/yes",                      # no name
                ):
            code, _ = self.fetch(path)
            self.assertEqual(code, 404, path)
        self.assertIsNone(self.state.lesson_bytes("yes", "../" + self.FRAME))
        self.assertIsNone(self.state.lesson_bytes("no", self.FRAME))
        self.assertIsNone(self.state.lesson_bytes("evil", self.FRAME))

    # -- fences unchanged ----------------------------------------------

    def test_no_new_write_for_lists(self):
        self.frame()
        self.post_answer({"token": self.state.form_token,
                          "frame": self.FRAME, "verdict": "yes"})
        # The lists are read-only: POSTing at them (or at any
        # invented undo route) is the blanket 405, and nothing
        # is filed or removed by it.
        for path in ("/lessons/yes/" + self.FRAME, "/teachlist",
                     "/lessons", "/undo", "/answer/undo"):
            code, _ = self.post_raw(
                path, {"token": self.state.form_token})
            self.assertEqual(code, 405, path)
        self.assertEqual(self.filed("yes"), [self.FRAME])
        self.assertEqual(self.state.status()["lessons_total"], 1)

    def test_answer_token_fence_still_guards_teach_rows(self):
        src = self.frame(self.OLDER, mtime=1_000_000)
        code, _ = self.post_answer({
            "token": "not-the-token",
            "frame": self.OLDER, "verdict": "yes"})
        self.assertEqual(code, 403)
        self.assertTrue(os.path.exists(src))
        self.assertEqual(self.filed("yes"), [])
        self.assertEqual(self.state.status()["lessons_total"], 0)


class TestPanelDetectionOverlay(PanelStateCase):
    """Show the detection (v1.7.1): PanelState carries ALL
    threshold-passing detections plus the unsure candidate,
    bound to the frame they were computed from, and the page
    draws them on BOTH surfaces (hero + Teach live card) in
    three states — solid DETECTED boxes, a dashed amber
    UNSURE "maybe" box, or nothing."""

    T1 = "2026-10-24T18:30:00-02:30"
    T2 = "2026-10-24T18:30:10-02:30"

    def setUp(self):
        super().setUp()
        self.state.set_meta(
            confidence_threshold=0.45, uncertainty_low=0.20)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    @staticmethod
    def det(conf=0.87, box=(0.10, 0.20, 0.50, 0.60), label="bearded_dragon"):
        return {"label": label, "confidence": conf, "box": list(box)}

    def fetch_page(self):
        req = urllib.request.Request(self.base + "/")
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.read().decode("utf-8")

    # -- status data: the three states ---------------------------

    def test_detected_state_all_passing_detections(self):
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[self.det(0.87), self.det(0.62)], candidate=None)
        status = self.state.status()
        self.assertEqual(len(status["detections"]), 2)
        self.assertIsNone(status["live_candidate"])

    def test_unsure_state_candidate_only_when_none_passed(self):
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[], candidate=self.det(0.35))
        status = self.state.status()
        self.assertEqual(status["detections"], [])
        cand = status["live_candidate"]
        self.assertAlmostEqual(cand["confidence"], 0.35)
        self.assertTrue(cand["uncertain"])  # 0.20 <= 0.35 < 0.45

    def test_nothing_state_is_empty(self):
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[], candidate=None)
        status = self.state.status()
        self.assertEqual(status["detections"], [])
        self.assertIsNone(status["live_candidate"])

    def test_multi_detection_preserved_in_order(self):
        dets = [self.det(0.91, (0.0, 0.0, 0.2, 0.2)),
                self.det(0.62, (0.60, 0.05, 0.90, 0.40),
                         label="heating_lamp"),
                self.det(0.55, (0.30, 0.60, 0.45, 0.95))]
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=dets, candidate=None)
        out = self.state.status()["detections"]
        self.assertEqual(
            [(d["label"], d["confidence"]) for d in out],
            [("bearded_dragon", 0.91), ("heating_lamp", 0.62),
             ("bearded_dragon", 0.55)])
        self.assertEqual(out[1]["box"], [0.60, 0.05, 0.90, 0.40])

    def test_status_detections_are_copies(self):
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[self.det()], candidate=None)
        out = self.state.status()["detections"]
        out[0]["box"][0] = 9.9
        out.append(self.det(0.11))
        fresh = self.state.status()["detections"]
        self.assertEqual(len(fresh), 1)
        self.assertEqual(fresh[0]["box"], [0.10, 0.20, 0.50, 0.60])

    # -- frame honesty -------------------------------------------

    def test_detections_bound_to_their_frame_time(self):
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[self.det()], candidate=None)
        status = self.state.status()
        self.assertEqual(status["frame_at"], self.T1)
        self.assertEqual(status["detection_frame_at"], self.T1)

    def test_newer_frame_without_detections_shows_no_box(self):
        self.state.update(
            frame=b"\xff\xd8one", frame_at=self.T1,
            detections=[self.det()], candidate=None)
        self.assertEqual(len(self.state.status()["detections"]), 1)
        # A newer frame arrives with no detection data in the
        # update: the old cycle's box must not land on it.
        self.state.update(frame=b"\xff\xd8two", frame_at=self.T2)
        status = self.state.status()
        self.assertEqual(status["frame_at"], self.T2)
        self.assertEqual(status["detections"], [])
        self.assertIsNone(status["live_candidate"])

    def test_camera_failure_clears_overlay_but_keeps_frame(self):
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[self.det()], candidate=None)
        self.state.update(
            camera_ok=False, failures_today=1,
            detections=[], candidate=None)
        status = self.state.status()
        self.assertEqual(status["detections"], [])
        self.assertIsNone(status["live_candidate"])
        self.assertTrue(status["has_frame"])  # old frame stays

    def test_stream_caption_time_is_the_detection_frame(self):
        # Stream surfaces caption the overlay "from the <time>
        # check": the time in status is the scan frame's own
        # time — the moment the boxes were computed.
        self.state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[], candidate=self.det(0.35))
        status = self.state.status()
        self.assertEqual(status["detection_frame_at"], self.T1)
        self.assertIsNotNone(status["live_candidate"])

    # -- page: both surfaces, three states, caption -------------

    def test_page_has_hero_and_teach_overlays(self):
        text = self.fetch_page()
        for marker in (
                'id="herooverlay"',
                'id="herocaption"',
                "teachoverlay",
                "teachdetcaption",
                "paintDetections",
                "renderHeroDetections",
                ):
            self.assertIn(marker, text)

    def test_page_three_states_and_stream_caption(self):
        text = self.fetch_page()
        for marker in (
                # DETECTED: solid box, label · N% chip, drawn
                # from s.detections — every passing detection.
                "s.detections",
                "detbox",
                # UNSURE: dashed amber box, "maybe · N%" chip,
                # only via the candidate's uncertain flag.
                "detbox unsure",
                "border-style: dashed",
                ".detbox.unsure",
                "maybe · ",
                "cand.uncertain",
                # Stream staleness caption.
                "from the ",
                " check",
                "detection_frame_at",
                ):
            self.assertIn(marker, text)

    # -- live box label + stream surface (v1.12.57) --------------

    def test_status_live_box_present_update_removal(self):
        # The live-hero sequence the owner asked for, at status
        # level: a detection appears (present), the next scan
        # moves it (update — the box follows), a scan that
        # sees nothing removes it. The pet_name setting rides
        # in status settings the whole time (the page's chip
        # reads it from there; it is never baked into code).
        state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"pet_name": "Biscuit"}, pet_name="Biscuit")
        state.set_meta(confidence_threshold=0.45, uncertainty_low=0.20)
        t3 = "2026-10-24T18:30:20-02:30"
        state.update(
            frame=b"\xff\xd8f", frame_at=self.T1,
            detections=[self.det(0.87, (0.10, 0.20, 0.50, 0.60))],
            candidate=None)
        status = state.status()
        self.assertEqual(status["settings"]["pet_name"], "Biscuit")
        self.assertEqual(len(status["detections"]), 1)
        self.assertEqual(status["detections"][0]["box"],
                         [0.10, 0.20, 0.50, 0.60])
        self.assertEqual(status["detections"][0]["confidence"], 0.87)
        self.assertEqual(status["detection_frame_at"], self.T1)
        state.update(
            frame=b"\xff\xd8g", frame_at=self.T2,
            detections=[self.det(0.92, (0.50, 0.02, 0.90, 0.40))],
            candidate=None)
        status = state.status()
        self.assertEqual(len(status["detections"]), 1)
        self.assertEqual(status["detections"][0]["box"],
                         [0.50, 0.02, 0.90, 0.40])
        self.assertEqual(status["detections"][0]["confidence"], 0.92)
        self.assertEqual(status["detection_frame_at"], self.T2)
        state.update(
            frame=b"\xff\xd8h", frame_at=t3,
            detections=[], candidate=None)
        status = state.status()
        self.assertEqual(status["detections"], [])
        self.assertIsNone(status["live_candidate"])
        self.assertEqual(status["detection_frame_at"], t3)

    def test_page_pet_chip_flip_and_stream_flag_markers(self):
        text = self.fetch_page()
        for marker in (
                # Pet-name chip: name read from the pet_name
                # setting at paint time, both chip wordings.
                "function detName",
                "s.settings.pet_name",
                '" — maybe · "',
                # Label flip inside the box near the frame top.
                "chip.style.top",
                "b[1] < 0.07",
                # Transient-gap stream flag: the hero's own
                # live picture keeps stream treatment.
                'im.dataset.kind === "live"',
                'paintDetections($("herooverlay"), '
                '$("herocaption"), s, stream)',
                ):
            self.assertIn(marker, text)
        # No pet name is baked into the painter itself: with
        # a blank pet_name (this state's default) the served
        # painter slice carries no name at all — the name can
        # only arrive via the setting.
        from webui import _PAGE_HTML
        start = _PAGE_HTML.index("function detName")
        end = _PAGE_HTML.index("// Hero chips", start)
        self.assertNotIn("Biscuit", _PAGE_HTML[start:end])

    def test_live_hero_stream_painter_behaviour(self):
        # Execute the SHIPPED painter (detName +
        # paintDetections + renderHeroDetections, extracted
        # from _PAGE_HTML, not a copy) under node with a DOM
        # stub, and pin the live-stream behaviour end to end.
        import shutil
        import subprocess
        node = shutil.which("node")
        if node is None:
            self.skipTest("node not installed")
        from webui import _PAGE_HTML
        script = _PAGE_HTML.split("<script>", 1)[1].split(
            "</script>", 1)[0]
        driver = r"""
const fs = require("fs");
const script = fs.readFileSync(process.argv[2], "utf8");
const start = script.indexOf("function detName");
const end = script.indexOf("// Hero chips", start);
if (start < 0 || end < 0) { console.log("EXTRACT-FAIL"); process.exit(2); }
const code = script.slice(start, end);
function makeEl(id) {
  const el = {id: id, children: [], style: {}, dataset: {},
    className: "", textContent: "", hidden: false,
    appendChild: function(c) { this.children.push(c); }};
  Object.defineProperty(el, "innerHTML", {
    get: function() { return ""; },
    set: function(v) { if (v === "") this.children = []; }});
  return el;
}
const overlay = makeEl("herooverlay");
const caption = makeEl("herocaption"); caption.hidden = true;
let heroImgs = [];
const hero = {querySelectorAll: function(sel) {
  return sel === "img" ? heroImgs : []; }};
const registry = {herooverlay: overlay, herocaption: caption, hero: hero};
global.$ = (id) => registry[id] || null;
global.document = {createElement: function(tag) { return makeEl(tag); }};
eval(code);
const T1 = "2026-10-24T18:30:00-02:30";
const T2 = "2026-10-24T18:30:10-02:30";
function chipOf() {
  return overlay.children.length && overlay.children[0].children.length
    ? overlay.children[0].children[0] : null;
}
function snap() {
  const chip = chipOf();
  return {n: overlay.children.length,
    cls: overlay.children.length ? overlay.children[0].className : "",
    left: overlay.children.length ? overlay.children[0].style.left : "",
    chip: chip ? chip.textContent : "",
    chipTop: chip ? (chip.style.top || "") : "",
    capHidden: caption.hidden, cap: caption.textContent};
}
const out = {};
// PRESENT on the live stream: pet name + real %, caption on.
renderHeroDetections({live: true, settings: {pet_name: "Biscuit"},
  detections: [{label: "bearded_dragon", confidence: 0.87,
    box: [0.10, 0.20, 0.50, 0.60]}], live_candidate: null,
  detection_frame_at: T1, frame_at: T1});
out.present = snap();
// UPDATE: the next scan moves the box; top near the frame
// top flips the label inside.
renderHeroDetections({live: true, settings: {pet_name: "Biscuit"},
  detections: [{label: "bearded_dragon", confidence: 0.92,
    box: [0.50, 0.02, 0.90, 0.40]}], live_candidate: null,
  detection_frame_at: T2, frame_at: T2});
out.updated = snap();
// REMOVAL: a scan that sees nothing paints nothing.
renderHeroDetections({live: true, settings: {pet_name: "Biscuit"},
  detections: [], live_candidate: null,
  detection_frame_at: T2, frame_at: T2});
out.removed = snap();
// UNSURE on the stream: name + maybe wording, dashed class.
renderHeroDetections({live: true, settings: {pet_name: "Biscuit"},
  detections: [], live_candidate: {label: "bearded_dragon",
    confidence: 0.35, box: [0.10, 0.20, 0.50, 0.60], uncertain: true},
  detection_frame_at: T1, frame_at: T1});
out.unsure = snap();
// FALLBACK: blank pet_name uses the class label, both chips.
renderHeroDetections({live: true, settings: {pet_name: ""},
  detections: [{label: "bearded_dragon", confidence: 0.87,
    box: [0.10, 0.20, 0.50, 0.60]}], live_candidate: null,
  detection_frame_at: T1, frame_at: T1});
out.fallback = snap();
renderHeroDetections({live: true, settings: {pet_name: ""},
  detections: [], live_candidate: {label: "bearded_dragon",
    confidence: 0.35, box: [0.10, 0.20, 0.50, 0.60], uncertain: true},
  detection_frame_at: T1, frame_at: T1});
out.fallbackUnsure = snap();
// MOTION is not the pet: its own label survives a set name.
renderHeroDetections({live: true, settings: {pet_name: "Biscuit"},
  detections: [{label: "motion", confidence: 0.50,
    box: [0.10, 0.20, 0.50, 0.60]}], live_candidate: null,
  detection_frame_at: T1, frame_at: T1});
out.motion = snap();
// GAP: s.live false but the hero still SHOWS the stream
// picture (visible live img) — stream treatment survives:
// box drawn despite frame mismatch, caption stays.
heroImgs = [{dataset: {kind: "live"}, style: {visibility: ""}}];
renderHeroDetections({live: false, settings: {pet_name: "Biscuit"},
  detections: [{label: "bearded_dragon", confidence: 0.87,
    box: [0.10, 0.20, 0.50, 0.60]}], live_candidate: null,
  detection_frame_at: T1, frame_at: T2});
out.gap = snap();
// CONTROL: same mismatch over a still picture — no box.
heroImgs = [{dataset: {kind: "frame"}, style: {visibility: ""}}];
renderHeroDetections({live: false, settings: {pet_name: "Biscuit"},
  detections: [{label: "bearded_dragon", confidence: 0.87,
    box: [0.10, 0.20, 0.50, 0.60]}], live_candidate: null,
  detection_frame_at: T1, frame_at: T2});
out.stillsMismatch = snap();
// STILLS PAIRED: matching frame — box drawn, no caption.
renderHeroDetections({live: false, settings: {pet_name: "Biscuit"},
  detections: [{label: "bearded_dragon", confidence: 0.87,
    box: [0.10, 0.20, 0.50, 0.60]}], live_candidate: null,
  detection_frame_at: T1, frame_at: T1});
out.stillsPaired = snap();
console.log(JSON.stringify(out));
"""
        with tempfile.TemporaryDirectory() as tmp:
            script_path = os.path.join(tmp, "page.js")
            driver_path = os.path.join(tmp, "driver.js")
            with open(script_path, "w", encoding="utf-8") as fh:
                fh.write(script)
            with open(driver_path, "w", encoding="utf-8") as fh:
                fh.write(driver)
            proc = subprocess.run(
                [node, driver_path, script_path],
                capture_output=True, text=True, timeout=30)
        if proc.returncode != 0:
            raise AssertionError(
                "node driver failed:\n%s\n%s" % (proc.stdout, proc.stderr))
        out = json.loads(proc.stdout.strip().splitlines()[-1])
        present = out["present"]
        self.assertEqual(present["n"], 1)
        self.assertEqual(present["chip"], "Biscuit · 87%")
        self.assertEqual(present["chipTop"], "")
        self.assertFalse(present["capHidden"])
        self.assertIn(" check", present["cap"])
        updated = out["updated"]
        self.assertEqual(updated["n"], 1)
        self.assertEqual(updated["left"], "50%")
        self.assertEqual(updated["chip"], "Biscuit · 92%")
        self.assertEqual(updated["chipTop"], "4px")
        self.assertEqual(out["removed"]["n"], 0)
        self.assertTrue(out["removed"]["capHidden"])
        unsure = out["unsure"]
        self.assertEqual(unsure["cls"], "detbox unsure")
        self.assertEqual(unsure["chip"], "Biscuit — maybe · 35%")
        self.assertEqual(out["fallback"]["chip"], "bearded dragon · 87%")
        self.assertEqual(out["fallbackUnsure"]["chip"],
                         "bearded dragon — maybe · 35%")
        self.assertEqual(out["motion"]["chip"], "motion · 50%")
        gap = out["gap"]
        self.assertEqual(gap["n"], 1)
        self.assertFalse(gap["capHidden"])
        self.assertEqual(out["stillsMismatch"]["n"], 0)
        paired = out["stillsPaired"]
        self.assertEqual(paired["n"], 1)
        self.assertTrue(paired["capHidden"])


class TestWorkerDetectionWiring(PanelStateCase):
    """The worker hands each cycle's detections to the panel
    (v1.6.0 candidate; split in v1.7.1): EVERY detection at/
    above the working threshold goes in `detections`, and the
    best unsure-band candidate goes in `live_candidate` ONLY
    when nothing passed — the same threshold and the same
    cycle the presence publish uses, so tiles and overlay
    agree. Both clear on a cycle with nothing to show."""

    def _worker(self, det, panel):
        import io

        import main as worker_main
        from uncertain import UncertainFrameCollector

        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
        jpeg = buf.getvalue()

        class FakeHA:
            def notify(self, service, title, message):
                pass

        class FakeRtspSource:
            """RtspSource stand-in: always delivers the JPEG."""

            source_kind = "rtsp"

            def __init__(self, frame):
                self.frame = frame
                self.status = "listening"
                self.audio_status = "off"
                self.last_rms = None
                self.last_spike_at = None
                self.last_error = None
                self._seq = 0
                self._failed = False

            def latest(self):
                self._seq += 1
                return self.frame, self._seq

            def ok(self):
                return self.frame is not None and not self._failed

            def failed(self):
                return self._failed

            def acquire(self):
                return True

            def release(self):
                pass

            def poll_audio(self):
                return []

            def start(self):
                return True

            def stop(self):
                pass

        class FakePublisher:
            def publish_presence(self, *args, **kwargs):
                pass

        cfg = {
            "camera_entity": "camera.terrarium",
            "confidence_threshold": 0.45,
            "uncertainty_low": 0.20,
            "analysis_width": 640,
            "snapshot_dir": self.snaps,
            # RTSP only (v1.11.0): frames come from the
            # shared RTSP source, never from Home Assistant.
            "live_stream_url":
                "rtsp://testcam:secretpass@192.0.2.42:554/stream2",
            "audio_enabled": False,
            "audio_threshold": 0.08,
        }
        collector = UncertainFrameCollector(self.uncertain, 10)
        return worker_main.Worker(
            cfg, FakeHA(), det, FakePublisher(), collector, panel=panel,
            rtsp_source=FakeRtspSource(jpeg))

    def _panel(self):
        feedback_root = os.path.join(self._tmp.name, "feedback")
        panel = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            feedback_root=feedback_root)
        panel.set_meta(confidence_threshold=0.45, uncertainty_low=0.20)
        return panel

    def test_worker_unsure_only_when_nothing_passed(self):
        from detector import Detection

        class FakeDetector:
            mode = "model"
            class_names = ("bearded_dragon",)

            def __init__(self):
                self.detections = [
                    Detection("bearded_dragon", 0.30, 0.10, 0.20, 0.50, 0.60),
                    Detection("bearded_dragon", 0.25, 0.0, 0.0, 0.2, 0.2),
                ]

            def detect(self, frame):
                return list(self.detections)

        panel = self._panel()
        det = FakeDetector()
        worker = self._worker(det, panel)
        summary = worker.run_once()
        status = panel.status()
        # Nothing passed the 0.45 threshold: no detections, and
        # the best near-miss (0.30) is the unsure candidate.
        self.assertEqual(status["detections"], [])
        cand = status["live_candidate"]
        self.assertEqual(cand["label"], "bearded_dragon")
        self.assertAlmostEqual(cand["confidence"], 0.30)
        self.assertEqual(cand["box"], [0.10, 0.20, 0.50, 0.60])
        self.assertTrue(cand["uncertain"])
        # Presence agrees: not present this cycle.
        self.assertFalse(summary["present"]["bearded_dragon"])
        det.detections = []
        worker.run_once()
        status = panel.status()
        self.assertIsNone(status["live_candidate"])
        self.assertEqual(status["detections"], [])

    def test_worker_detections_all_passing_and_presence_agrees(self):
        from detector import Detection

        class FakeDetector:
            mode = "model"
            class_names = ("bearded_dragon", "heating_lamp")

            def __init__(self):
                self.detections = [
                    Detection("bearded_dragon", 0.87, 0.10, 0.20, 0.50, 0.60),
                    Detection("bearded_dragon", 0.30, 0.0, 0.0, 0.2, 0.2),
                    Detection("heating_lamp", 0.62, 0.60, 0.05, 0.90, 0.40),
                ]

            def detect(self, frame):
                return list(self.detections)

        panel = self._panel()
        worker = self._worker(FakeDetector(), panel)
        summary = worker.run_once()
        status = panel.status()
        # ALL threshold-passing detections — and only those:
        # the 0.30 near-miss is NOT drawn solid and does NOT
        # ride along as an unsure candidate once something
        # passed.
        dets = status["detections"]
        self.assertEqual(
            [(d["label"], round(d["confidence"], 2)) for d in dets],
            [("bearded_dragon", 0.87)])  # v1.12.27: lamp detection dropped
        self.assertEqual(dets[0]["box"], [0.10, 0.20, 0.50, 0.60])
        self.assertIsNone(status["live_candidate"])
        # Same cycle, same source of truth: presence tiles say
        # exactly what the overlay draws.
        self.assertTrue(summary["present"]["bearded_dragon"])
        self.assertNotIn("heating_lamp", summary["present"])  # v1.12.27
        classes = {c["name"]: c for c in status["classes"]}
        self.assertTrue(classes["bearded_dragon"]["present"])
        self.assertNotIn("heating_lamp", classes)  # v1.12.27
        # The detections belong to the frame this cycle put on
        # show — detection_frame_at is the frame's own time.
        self.assertEqual(
            status["detection_frame_at"], status["frame_at"])
        self.assertIsNotNone(status["frame_at"])



class TestPanelModelDownload(PanelStateCase):
    """One-tap model download (v1.5.4): POST /model/download
    fetches the ONE pinned profile-#1 model through an injectable
    transport (tests never touch the network), SHA-256-verified
    before it lands, labelmap written only after it verifies.
    Every failure keeps nothing and answers honestly."""

    BODY = b"\xff\xd8fake-onnx-model-bytes"
    MODEL_NAME = "bearded_dragon.onnx"
    LABELMAP = ("# version: 1\n"
                "# label map for the pet's models "
                "(bearded_dragon v1.0.0 / v3.0.0)\n"
                "0 bearded_dragon\n1 heating_lamp\n")

    def setUp(self):
        super().setUp()
        import hashlib

        from model_download import ModelDownloader

        self.model_dir = os.path.join(self._tmp.name, "appfolder")
        os.makedirs(self.model_dir)
        self.calls = []
        self.result = self.BODY
        self.error = None

        def fake_transport(url, timeout, max_bytes):
            self.calls.append((url, timeout, max_bytes))
            if self.error is not None:
                raise self.error
            return self.result

        self.downloader = ModelDownloader(
            self.model_dir, transport=fake_transport,
            expected_sha256=hashlib.sha256(self.BODY).hexdigest())
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"model_path": ""},
            settings_fields=settings_fields(),
            on_save=lambda submitted: (True, "Settings saved."),
            model_dir=self.model_dir, model_downloader=self.downloader)
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post_download(self, values):
        return self.fetch(
            "/model/download", method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))

    def test_download_success_lands_verified_model_and_labelmap(self):
        from model_download import MODEL_URL

        code, body = self.post_download({"token": self.state.form_token})
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertTrue(payload["ok"])
        # The 200 carries the refreshed list: the chooser appears
        # with bearded_dragon.onnx in it, no manual reload.
        self.assertEqual(
            [f["name"] for f in payload["model_files"]], [self.MODEL_NAME])
        self.assertEqual(
            payload["model_files"][0]["path"],
            os.path.join(self.model_dir, self.MODEL_NAME))
        # The fetch went to the ONE pinned address, exactly once.
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][0], MODEL_URL)
        with open(os.path.join(self.model_dir, self.MODEL_NAME), "rb") as fh:
            self.assertEqual(fh.read(), self.BODY)
        with open(os.path.join(self.model_dir, "bearded_dragon.txt"),
                  encoding="utf-8") as fh:
            self.assertEqual(fh.read(), self.LABELMAP)
        # And the panel's own status agrees (chooser data).
        status = self.state.status()
        self.assertEqual(
            [f["name"] for f in status["model_files"]], [self.MODEL_NAME])
        self.assertTrue(status["model_download_available"])

    def test_download_hash_mismatch_keeps_nothing(self):
        self.result = b"not-spikes-model"
        code, body = self.post_download({"token": self.state.form_token})
        self.assertEqual(code, 502)
        payload = json.loads(body)
        self.assertFalse(payload["ok"])
        self.assertIn("didn't finish", payload["message"])
        # No model, no labelmap, no temp file left behind.
        self.assertEqual(os.listdir(self.model_dir), [])

    def test_download_network_error_honest_and_writes_nothing(self):
        self.error = OSError("no route to host")
        code, body = self.post_download({"token": self.state.form_token})
        self.assertEqual(code, 502)
        payload = json.loads(body)
        self.assertFalse(payload["ok"])
        self.assertIn("didn't finish", payload["message"])
        self.assertEqual(os.listdir(self.model_dir), [])

    def test_download_oversize_aborted_and_cleaned(self):
        import hashlib

        from model_download import ModelDownloader

        folder = os.path.join(self._tmp.name, "oversize")
        os.makedirs(folder)
        dl = ModelDownloader(
            folder, transport=lambda url, timeout, max_bytes: self.BODY,
            expected_sha256=hashlib.sha256(self.BODY).hexdigest(),
            max_bytes=4)  # the fixture body is bigger than the cap
        ok, message = dl.download()
        self.assertFalse(ok)
        self.assertIn("didn't finish", message)
        self.assertEqual(os.listdir(folder), [])

    def test_download_without_token_403_and_downloads_nothing(self):
        for values in ({"download": "1"}, {"token": "not-the-token"}):
            code, _ = self.post_download(values)
            self.assertEqual(code, 403)
        self.assertEqual(self.calls, [])  # the fetch never even ran
        self.assertEqual(os.listdir(self.model_dir), [])

    def test_download_idempotent_when_verified_model_present(self):
        with open(os.path.join(self.model_dir, self.MODEL_NAME), "wb") as fh:
            fh.write(self.BODY)
        with open(os.path.join(self.model_dir, "bearded_dragon.txt"),
                  "w", encoding="utf-8") as fh:
            fh.write(self.LABELMAP)
        self.error = AssertionError("transport must not be called")
        code, body = self.post_download({"token": self.state.form_token})
        self.assertEqual(code, 200)
        self.assertTrue(json.loads(body)["ok"])
        self.assertEqual(self.calls, [])
        with open(os.path.join(self.model_dir, self.MODEL_NAME), "rb") as fh:
            self.assertEqual(fh.read(), self.BODY)

    def test_page_offers_download_button_and_status_flag(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        self.assertIn("Download your pet", text)
        self.assertIn('id="modeldownload"', text)
        self.assertIn('fetch("model/download"', text)
        self.assertTrue(self.state.status()["model_download_available"])
        # The exact production combination, over HTTP (v1.5.5):
        # downloader wired + empty model scan in the status the
        # page renders from — the no-files branch that shows
        # the button is the one this payload produces.
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        payload = json.loads(body)
        self.assertTrue(payload["model_download_available"])
        self.assertEqual(payload["model_files"], [])
        # And the chooser's next-step hint ships in the page
        # (split across JS string concatenation in the source,
        # so pin its two halves in order).
        first = text.find("Model downloaded — pick it here and ")
        self.assertNotEqual(first, -1)
        self.assertIn("tap Save choice.", text[first:])

    def test_no_downloader_means_no_button_and_refusal(self):
        plain = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            model_dir=self.model_dir)
        self.assertFalse(plain.status()["model_download_available"])
        ok, _message = plain.download_model()
        self.assertFalse(ok)


class TestPanelTokenRotation(PanelStateCase):
    """Form-token rotation (v1.5.5 hotfix): the token dies at
    every app restart — and every settings save restarts the
    app — so /api/status carries the CURRENT token and a page
    that picks it up keeps working. The fence is unchanged:
    the old token 403s on ALL THREE writes; the current one
    works on all three. Rotation is simulated by replacing the
    state's token, exactly what a new boot's new PanelState
    amounts to at the fence."""

    FRAME = "uncertain_20261024-120000_0.40.jpg"
    BODY = b"\xff\xd8rotation-model-bytes"

    def setUp(self):
        super().setUp()
        import hashlib

        from model_download import ModelDownloader

        self.feedback_root = os.path.join(self._tmp.name, "feedback")
        self.model_dir = os.path.join(self._tmp.name, "appfolder")
        os.makedirs(self.model_dir)
        self.download_calls = []

        def fake_transport(url, timeout, max_bytes):
            self.download_calls.append(url)
            return self.BODY

        self.saved = []

        def on_save(submitted):
            self.saved.append(dict(submitted))
            return True, "Settings saved."

        self.fields = settings_fields()
        self.state = PanelState(
            "camera.terrarium", "model", self.snaps, self.uncertain,
            settings={"model_path": "", "scan_interval": 10},
            settings_fields=self.fields, on_save=on_save,
            model_dir=self.model_dir, feedback_root=self.feedback_root,
            model_downloader=ModelDownloader(
                self.model_dir, transport=fake_transport,
                expected_sha256=hashlib.sha256(self.BODY).hexdigest()))
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.base = f"http://127.0.0.1:{self.server.port}"
        with open(os.path.join(self.uncertain, self.FRAME), "wb") as fh:
            fh.write(b"\xff\xd8rotation-frame")

    def fetch(self, path, method="GET", data=None):
        req = urllib.request.Request(
            self.base + path, data=data, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def post(self, path, values):
        return self.fetch(
            path, method="POST",
            data=urllib.parse.urlencode(values).encode("utf-8"))

    def test_status_carries_current_form_token(self):
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        self.assertEqual(
            json.loads(body)["form_token"], self.state.form_token)

    def test_rotated_token_old_403s_new_works_on_all_writes(self):
        old = self.state.form_token
        self.state.form_token = "rotated-token"  # the "restart"
        # Status hands the page the new token...
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        new = json.loads(body)["form_token"]
        self.assertEqual(new, "rotated-token")
        # ...the old token now 403s on all three writes, and
        # none of them did anything.
        code, _ = self.post("/settings", form_values(
            self.fields, token=old))
        self.assertEqual(code, 403)
        code, _ = self.post("/answer", {
            "token": old, "frame": self.FRAME, "verdict": "yes"})
        self.assertEqual(code, 403)
        code, _ = self.post("/model/download", {"token": old})
        self.assertEqual(code, 403)
        self.assertEqual(self.saved, [])
        self.assertTrue(
            os.path.exists(os.path.join(self.uncertain, self.FRAME)))
        self.assertEqual(self.download_calls, [])
        # The new token works on all three.
        code, _ = self.post("/settings", form_values(
            self.fields, token=new, scan_interval="25"))
        self.assertEqual(code, 200)
        self.assertEqual(len(self.saved), 1)
        code, _ = self.post("/answer", {
            "token": new, "frame": self.FRAME, "verdict": "yes"})
        self.assertEqual(code, 200)
        self.assertFalse(
            os.path.exists(os.path.join(self.uncertain, self.FRAME)))
        code, _ = self.post("/model/download", {"token": new})
        self.assertEqual(code, 200)
        self.assertEqual(len(self.download_calls), 1)
        self.assertTrue(os.path.exists(
            os.path.join(self.model_dir, "bearded_dragon.onnx")))


class TestWatchdogConfig(unittest.TestCase):
    """Watchdog (audit H1, v1.12.9): config.yaml must define a
    watchdog URL whose container port matches ingress_port —
    Supervisor probes the container IP + container port, so
    no host ports mapping is needed, and the panel must stay
    on (it is what listens on that port)."""

    def test_watchdog_url_port_matches_ingress_port(self):
        import yaml
        with open(os.path.join(
                os.path.dirname(__file__), "..", "config.yaml"),
                encoding="utf-8") as fh:
            doc = yaml.safe_load(fh)
        self.assertTrue(doc["ingress"])
        self.assertEqual(doc["ingress_port"], 8099)
        watchdog = str(doc.get("watchdog") or "")
        self.assertIn("[HOST]", watchdog)
        self.assertIn("[PORT:8099]", watchdog)
        self.assertTrue(watchdog.endswith("/health"))


if __name__ == "__main__":
    unittest.main()
