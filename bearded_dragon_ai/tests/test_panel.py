"""Sidebar panel: PanelState data behaviour + HTTP surface.

The panel is read-only by construction (see app/webui.py): these
tests pin the state bookkeeping, the snapshot-serving refusals
(traversal can never escape the snapshot dir), and the HTTP contract
(GET only; everything else 405; unknown paths 404).
"""
import json
import os
import re
import socket
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

from liveview import LiveView  # noqa: E402
from selfconfig import OPTION_KINDS, SelfConfigWriter, settings_fields  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

SNAP_A = "20261024_113052_bearded_dragon.jpg"
SNAP_B = "20261024_120510_bearded_dragon.jpg"


class FakeLiveSource:
    """LiveView stand-in: latest()/ok() over a queue of frames."""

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
        self.state.attach_live(FakeLiveSource(ok=False))
        status = self.state.status()
        self.assertTrue(status["live"])
        self.assertFalse(status["live_ok"])

    def test_live_stream_url_never_in_status(self):
        url = "rtsp://user:secretpass@192.0.2.10:554/stream1"

        class _Cap:
            def read(self):
                return False, None

            def release(self):
                pass

        live = LiveView(url, capture_factory=lambda u: _Cap(),
                        encoder=lambda frame: b"JPEG")
        self.addCleanup(live.stop)
        self.state.attach_live(live)
        payload = json.dumps(self.state.status())
        self.assertNotIn("secretpass", payload)
        self.assertNotIn(url, payload)
        status = self.state.status()
        self.assertTrue(status["live"])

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
        self.assertIn(b"Animal Detector", body)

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

    def test_post_is_405(self):
        code, _ = self.fetch("/", method="POST", data=b"{}")
        self.assertEqual(code, 405)
        code, _ = self.fetch("/api/status", method="PUT", data=b"{}")
        self.assertEqual(code, 405)

    def test_unknown_path_404(self):
        code, _ = self.fetch("/nope")
        self.assertEqual(code, 404)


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
        self.assertEqual(status["system"], FakeSampler.DATA)
        self.assertEqual(status["settings"]["scan_interval"], 10)
        self.assertEqual(status["settings"]["mqtt_password"], "set")

    def test_default_system_shape(self):
        status = self.state.status()
        self.assertEqual(
            set(status["system"]),
            {"cpu_percent", "cpu_temp_c", "mem_percent",
             "load1", "gpu_percent"})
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
        kind = field["kind"]
        if kind == "bool":
            values[field["key"]] = "on"
        elif kind in ("int", "port"):
            values[field["key"]] = "10"
        elif kind == "float":
            values[field["key"]] = "0.5"
        elif kind == "zone":
            values[field["key"]] = "0.1,0.1,0.9,0.9"
        elif kind == "strlist":
            values[field["key"]] = "crash, camera_offline"
        elif kind == "log_level":
            values[field["key"]] = "info"
        elif kind == "password":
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
        ("Camera & scanning",
         ["camera_entity", "scan_interval", "analysis_width"]),
        ("Detection",
         ["motion_threshold", "min_blob_area", "confidence_threshold",
          "moving_motion_threshold"]),
        ("Zones & behaviour",
         ["basking_zone", "hide_zone", "feed_zone",
          "basking_settle_seconds", "hide_timeout_minutes",
          "activity_enabled", "activity_gap_seconds"]),
        ("Teach the AI",
         ["model_path"]),
        ("AI model",
         ["model_sha256", "labelmap_path"]),
        ("Snapshots & storage",
         ["snapshot_on_event", "max_snapshots",
          "retention_days_observations", "retention_days_summaries",
          "retention_days_snapshots"]),
        ("Live view & panel",
         ["panel_enabled", "live_stream_url"]),
        ("Connection (MQTT)",
         ["mqtt_host", "mqtt_port", "mqtt_use_tls", "mqtt_username",
          "mqtt_password", "discovery_prefix"]),
        ("Notifications",
         ["notify_service", "notify_events"]),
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

    def test_teach_the_ai_menu_immediately_before_ai_model(self):
        # Part C (v1.5.3): the chooser's home is its own menu,
        # directly before "AI model", which keeps only the two
        # advanced path fields. model_path appears in exactly
        # one group — the fallback text field can never render
        # in both menus.
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        groups, _text = self._groups_from_page(body)
        titles = [title for title, _keys in groups]
        teach_at = titles.index("Teach the AI")
        self.assertEqual(titles[teach_at + 1], "AI model")
        by_title = dict(groups)
        self.assertEqual(by_title["Teach the AI"], ["model_path"])
        self.assertEqual(
            by_title["AI model"], ["model_sha256", "labelmap_path"])
        self.assertEqual(len(groups), 10)

    def test_chooser_renders_inside_teach_menu_branch(self):
        # The menus are built client-side, so placement is pinned
        # at the source: the chooser call must sit inside the
        # "Teach the AI" branch of the group loop, and the
        # "AI model" branch must not call it.
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        text = body.decode("utf-8")
        teach = text.index('group.title === "Teach the AI"')
        ai_model = text.index('group.title === "AI model"')
        chooser_call = text.index("modelChooserHtml()", teach)
        self.assertLess(teach, chooser_call)
        self.assertLess(chooser_call, ai_model)
        ai_branch = text[ai_model:text.index("} else {", ai_model)]
        self.assertNotIn("modelChooserHtml", ai_branch)
        self.assertIn("Advanced — file paths", ai_branch)

    def test_settings_menus_group_every_field_exactly_once(self):
        code, body = self.fetch("/")
        self.assertEqual(code, 200)
        groups, _text = self._groups_from_page(body)
        self.assertEqual(groups, self.EXPECTED_GROUPS)
        flat = [key for _title, keys in groups for key in keys]
        # Amendment #3 (v1.5.3): the app has 33 options and the
        # panel renders every one of them exactly once. The
        # removed temperature_entity / humidity_entity exist
        # nowhere — no Environment sensors menu.
        self.assertEqual(len(OPTION_KINDS), 33)
        self.assertEqual(len(flat), 33)
        self.assertEqual(len(set(flat)), 33, "a key is rendered twice")
        code, body = self.fetch("/api/status")
        self.assertEqual(code, 200)
        panel_keys = {
            field["key"]
            for field in json.loads(body)["settings_form"]["fields"]
        }
        self.assertEqual(set(flat), panel_keys)
        self.assertEqual(set(flat), set(OPTION_KINDS))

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
            ["bearded_dragon", "heating_lamp"])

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
            ["bearded_dragon", "heating_lamp"])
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
                "class names unavailable",
                "Advanced — file paths"):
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
    is the app's 33 options with no sign of them, and a real panel
    save through the real SelfConfigWriter writes exactly those
    33 keys — the removed ones are not written back."""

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
        self.assertEqual(len(fields), 33)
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
        # …and the written set is exactly the app's 33 options.
        self.assertEqual(set(written), set(OPTION_KINDS))
        self.assertNotIn("temperature_entity", written)
        self.assertNotIn("humidity_entity", written)


if __name__ == "__main__":
    unittest.main()
