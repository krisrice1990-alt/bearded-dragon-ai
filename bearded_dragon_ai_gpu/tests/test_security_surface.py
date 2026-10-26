"""Security surface by code inspection: one panel, nothing controls.

The owner's posture, as amended 2026-10-24 (four times): the
add-on serves ONE status page (app/webui.py) through Home
Assistant Ingress — the owner chose a Home Assistant sidebar page
with the tradeoff stated. First amendment (v1.5.0): the page
itself exists. Second amendment (v1.5.2, the owner's explicit
choice): the page is no longer read-only — it may edit THIS
APP'S OWN SETTINGS via POST /settings carrying the page's
per-boot form token, validated server-side, written by
app/selfconfig.py through the Supervisor API for the add-on's
own options only, followed by a restart of this add-on only.
Third amendment (v1.5.4, the owner's explicit choice): the
panel gains exactly ONE more token-guarded write — the ask
spot's POST /answer, a Yes/No verdict on one uncertain frame.
A verdict writes ONLY into the feedback folder (the frame,
filed under yes/ or no/ by app/feedback.py, plus one line in
verdicts.jsonl) and removes the answered frame from the
uncertain dir. Verdicts are training data only: they never
reach detection, presence, or the running model.
Fourth amendment (v1.5.4, the owner's explicit choice): the
panel gains exactly ONE more token-guarded write — POST
/model/download, fetching the pinned profile-#1 model
(app/model_download.py: ONE fixed GitHub-release URL, one
fixed filename, one pinned SHA-256 that the bytes must match
before anything lands) into the app's own share folder, plus
its labelmap after the model verifies. No user-supplied URL,
no other hosts, no other files.

Fifth note (v1.6.0, the owner's explicit choice): NO new
write at all. The Zones drawer rides the existing POST
/settings endpoint as a scoped form (_form=zones: only the
three zone keys, parsed exactly like the teach form's scope,
validated and written by the same writer) — the settings
endpoint's nature is unchanged. Sixth note (v1.7.0, the
owner's explicit choice): STILL no new write. Zones v2
(delete any zone, custom-named marks, outline drawing)
rides that same scoped form — it now carries only the one
new option zones_json, from which the writer's usual
validation derives the three classic options; the classic-
keys shape is still accepted. The endpoint's nature is
unchanged. POST /answer gains a third
verdict (boxed: the owner draws a rectangle and
app/feedback.py files the picture under boxed/ with a YOLO
label file) and two more picture sources (the latest
snapshot — filed as a COPY, the snapshot itself is never
removed — and a frozen live frame, filed from its bytes),
but it files exactly where it always filed: the feedback
folder, as training data only. A "no" now also drops an
empty label file beside the picture. The write COUNT is
unchanged: three token-guarded POSTs, no others.

Eighth note (v1.9.0, the owner's explicit choice): STILL no
new write. The teach list replaces the review strip (tapping
a row focuses the existing ask; answering rides the existing
POST /answer), teach-from-a-snapshot generalises from the
latest snapshot to ANY snapshot through that same /answer
source (filed as a copy, its source_frame marking it), and
the "Lessons you've given" list is display only (a GET of a
filed lesson's picture at /lessons/<verdict>/<name>,
membership-checked against the feedback store) — there is
NO undo and no new POST. The write count below is unchanged.

Seventh note (v1.8.0, the owner's explicit choice): the live
view no longer needs a typed stream URL. The panel now proxies
the app's OWN configured camera through the app's EXISTING Home
Assistant access — one GET of the pinned stream path
(/core/api/camera_proxy_stream/<entity>) in app/ha_api.py,
authenticated with the Supervisor token the app already holds,
opened only by app/hastream.py, viewer-gated so it runs only
while the page is being viewed. This is a READ through an
existing access: no new write (the count below is unchanged),
no new host (the same Supervisor base as camera_proxy), no new
port, no new credential, no service call. When that stream does
not answer, the panel falls back to its existing scan pictures
and labels them as snapshots. The optional RTSP URL remains as
an advanced override and takes precedence when set; its module
(app/liveview.py) is unchanged in nature.

The panel now has exactly THREE token-guarded writes — POST
/settings (this app's own options), POST /answer (a verdict
on an uncertain frame), and POST /model/download (the pinned
model) — and no others. v1.5.5 hotfix note (NOT a new write
and no fence change): /api/status also carries the current
form token, because the token dies at every app restart and a
page left open across one otherwise loses every button. The
token travels the same Ingress-authenticated channel as the
page HTML that already embeds it, the page refreshes its
token from each status tick, and the server still accepts
ONLY the current token — an old boot's token 403s on all
three writes exactly as before. Everything else stands: no published
host ports, no other listening/server code anywhere in the
app (app/feedback.py and app/model_download.py introduce no
server code), neither the panel module nor the view-only
live-view decoder (app/liveview.py) holds a path to any action
of its own (no HA API client, no MQTT publisher, no service
calls), every Home Assistant service call stays notify-only,
detection-only toward the home is untouched, the ha_api guard
is untouched, and NO code anywhere calls a Supervisor update
endpoint — an add-on cannot update itself, so the panel only
links to the app's page in Home Assistant.
"""
import glob
import os
import sys
import unittest

ADDON = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
APP = os.path.join(ADDON, "app")
PANEL = os.path.join(APP, "webui.py")
LIVEVIEW = os.path.join(APP, "liveview.py")
SELFCONFIG = os.path.join(APP, "selfconfig.py")

FORBIDDEN_PATTERNS = (
    ".bind(",
    ".listen(",
    "socket.socket",
    "socketserver",
    "http.server",
    "HTTPServer",
    "flask",
    "uvicorn",
    "gunicorn",
    "serve_forever",
)

# The panel is handed plain data only, and the live-view decoder
# only decodes frames. If any of these names ever appears in
# webui.py or liveview.py, a view has grown a path to action.
PANEL_FORBIDDEN = (
    "ha_api",
    "mqtt_pub",
    "call_service",
    "HomeAssistantAPI",
    "PresencePublisher",
)


class TestNoListeningSurface(unittest.TestCase):
    def test_server_code_only_in_webui(self):
        self.assertTrue(
            os.path.isfile(PANEL), "the sanctioned panel module is missing")
        checked = 0
        for path in glob.glob(os.path.join(APP, "*.py")):
            if os.path.abspath(path) == os.path.abspath(PANEL):
                continue
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            checked += 1
            for pattern in FORBIDDEN_PATTERNS:
                self.assertNotIn(
                    pattern, src, f"{pattern!r} found in {path}: listening "
                    "surface is forbidden outside app/webui.py"
                )
        self.assertGreater(checked, 0)

    def test_panel_has_no_path_to_actions(self):
        with open(PANEL, encoding="utf-8") as fh:
            src = fh.read()
        for name in PANEL_FORBIDDEN:
            self.assertNotIn(
                name, src, f"{name!r} found in webui.py: the panel holds "
                "no API client or publisher of its own — its one write "
                "goes through the caller's save callback (selfconfig)"
            )

    def test_rtsp_source_has_no_path_to_actions(self):
        # v1.12.0: liveview.py stays deleted; hastream.py is
        # RESTORED for HA mode only (the held-open MJPEG
        # stream). The RTSP source (app/rtsp_source.py) is
        # still the only frame/audio reader in RTSP mode, and
        # like the old live view it must stay a view-only
        # reader with no path to any action — and so must the
        # restored HA stream: it takes an opener callable, it
        # never imports the HA client or calls a service.
        self.assertFalse(
            os.path.isfile(os.path.join(APP, "liveview.py")),
            "liveview.py still exists: it was superseded by "
            "RtspSource (RTSP mode) and HaCameraStream (HA mode)")
        self.assertTrue(
            os.path.isfile(os.path.join(APP, "hastream.py")),
            "hastream.py is missing: the HA chain needs it")
        ha_path = os.path.join(APP, "hastream.py")
        with open(ha_path, encoding="utf-8") as fh:
            ha_src = fh.read()
        for name in ("call_service", "mqtt", "SUPERVISOR_TOKEN",
                     "/core/api", "import ha_api", "from ha_api"):
            self.assertNotIn(
                name, ha_src, f"{name!r} found in hastream.py: the "
                "HA stream must stay a view-only reader with no "
                "path to any action")
        rtsp_path = os.path.join(APP, "rtsp_source.py")
        self.assertTrue(os.path.isfile(rtsp_path),
                        "the RTSP source module is missing")
        with open(rtsp_path, encoding="utf-8") as fh:
            src = fh.read()
        for name in PANEL_FORBIDDEN + ("/core/api", "SUPERVISOR_TOKEN",
                                       "call_service", "mqtt"):
            self.assertNotIn(
                name, src, f"{name!r} found in rtsp_source.py: the "
                "RTSP source must stay a view-only frame/audio "
                "reader with no path to any action"
            )

    def test_manifest_ingress_but_no_ports(self):
        text = open(os.path.join(ADDON, "config.yaml"), encoding="utf-8").read()
        self.assertNotIn("ports:", text)
        self.assertIn("ingress: true", text)
        self.assertIn("ingress_port: 8099", text)

    def test_ha_camera_stream_paths_restored_gated(self):
        # v1.12.0: the Home Assistant camera paths are BACK —
        # fetch_snapshot, open_camera_stream, camera_proxy and
        # camera_proxy_stream are in ha_api.py again — but only
        # for the two Home Assistant modes. The Worker dispatches
        # on source_mode (main.py gates the HA chain behind the
        # HA modes), so RTSP mode never touches them and there
        # is no silent fallback between sources. Home Assistant
        # is still used for entity state, the camera list, MQTT
        # credentials, and notify — and, in HA mode, frames.
        ha_path = os.path.join(APP, "ha_api.py")
        with open(ha_path, encoding="utf-8") as fh:
            src = fh.read()
        for name in ("def open_camera_stream", "def fetch_snapshot",
                     "camera_proxy", "camera_proxy_stream"):
            self.assertIn(
                name, src, f"{name!r} missing from ha_api.py: the HA "
                "camera paths are restored for HA mode in v1.12.0")
        # What remains is the states read + the notify-only
        # service call.
        self.assertIn("def get_state", src)
        self.assertIn("def list_camera_entities", src)
        self.assertIn("def notify", src)
        # The gate: the HA chain is reached only in the one HA
        # mode (home_assistant_camera) — auto-detect is gone,
        # so no dispatch ever lists the auto mode alongside it.
        main_path = os.path.join(APP, "main.py")
        with open(main_path, encoding="utf-8") as fh:
            main_src = fh.read()
        self.assertIn(
            'if self.source_mode == "home_assistant_camera":',
            main_src)
        self.assertNotIn(
            '("home_assistant_camera", "home_assistant_auto")',
            main_src)
        self.assertIn("def _fetch_frame_from_ha", main_src)
        self.assertIn('ALLOWED_SERVICE_DOMAINS = ("notify",)', src)

    def test_service_calls_notify_only(self):
        sys.path.insert(0, APP)
        import ha_api

        self.assertEqual(ha_api.ALLOWED_SERVICE_DOMAINS, ("notify",))
        api = ha_api.HomeAssistantAPI(token="x")
        with self.assertRaises(ha_api.ForbiddenServiceCall):
            api.call_service("light", "turn_on")
        with self.assertRaises(ha_api.ForbiddenServiceCall):
            api.call_service("switch", "turn_off")


class TestPanelWriteSurface(unittest.TestCase):
    """The amended owner rule (v1.5.2, amended v1.5.4 twice):
    exactly three panel writes, all token-guarded — POST
    /settings (this app's own options), POST /answer (a verdict
    on an uncertain frame; writes only into the feedback folder
    plus removes the answered frame from the uncertain dir),
    and POST /model/download (fetch the pinned profile-#1
    model, SHA-verified, into the app's own share folder)."""

    def setUp(self):
        with open(PANEL, encoding="utf-8") as fh:
            self.panel_src = fh.read()

    def test_only_post_targets_are_the_three_writes(self):
        src = self.panel_src
        self.assertIn('== "/settings"', src)  # write 1: own options
        self.assertIn('== "/answer"', src)  # write 2: one verdict
        self.assertIn('== "/model/download"', src)  # write 3: model
        self.assertIn("do_PUT = _reject", src)
        self.assertIn("do_DELETE = _reject", src)

    def test_model_download_is_one_pinned_verified_file(self):
        # The download is a constant, not a capability: one URL
        # per model version on the project's own GitHub releases
        # (v1.12.3: v1 + v3, each its own versioned asset —
        # v3 is NEVER written over v1.0.0), one filename and one
        # pinned fingerprint per version the bytes must match,
        # and the profile's labelmap. No other address appears
        # in the module, and the panel module itself holds no URL.
        dl_path = os.path.join(APP, "model_download.py")
        self.assertTrue(os.path.isfile(dl_path))
        with open(dl_path, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn(
            "https://github.com/krisrice1990-alt/bearded-dragon-ai",
            src)
        self.assertIn("/releases/download/v1.0.0/bearded_dragon.onnx", src)
        self.assertIn("/releases/download/v3.0.0/bearded_dragon_v3.onnx", src)
        self.assertEqual(src.count("https://"), 4)  # doc (2) + constants (2)
        self.assertIn(
            "147e7f864300d8eeced0cbfcb59450ff3d0eb35ccc2298433688"
            "e58700d71d6d", src)
        self.assertIn(
            "e5ec4b0b2652ab82167b928d25de29d7468f63a90ee3a04c04f65"
            "a241f0b2aab", src)
        self.assertIn("bearded_dragon.onnx", src)
        self.assertIn("bearded_dragon_v3.onnx", src)
        self.assertIn("0 bearded_dragon", src)
        self.assertIn("1 heating_lamp", src)
        self.assertNotIn("https://", self.panel_src)

    def test_teach_list_and_lessons_add_no_write(self):
        # v1.9.0: the teach list, any-snapshot teaching and the
        # lessons list ride existing surfaces only — /answer
        # for answers (source "snapshot" included), and a GET
        # route for lesson thumbnails. No new POST target, no
        # undo route anywhere in the panel.
        src = self.panel_src
        self.assertIn('"/lessons/"', src)  # the GET thumbnail route
        self.assertIn("lesson_bytes", src)
        self.assertIn("list_lessons", src)
        self.assertNotIn('== "/lessons"', src)
        self.assertNotIn('== "/teach', src)
        self.assertNotIn("/undo", src)

    def test_zones_ride_the_settings_endpoint(self):
        # v1.6.0: the Zones drawer is a scoped form on the
        # existing /settings endpoint — no new POST target, no
        # new endpoint string anywhere in the panel.
        # v1.7.0: the scoped form carries zones_json (the
        # classic-keys shape remains accepted as its fallback).
        src = self.panel_src
        self.assertIn('== "zones"', src)
        self.assertIn('"zones_json"', src)
        self.assertIn('"basking_zone"', src)
        self.assertIn('"hide_zone"', src)
        self.assertIn('"feed_zone"', src)
        self.assertNotIn("/zones", src.replace("zones_canvas", ""))

    def test_answer_files_verdicts_through_feedback_only(self):
        # The panel's verdict write goes through app/feedback.py
        # and nowhere else: webui calls its record_verdict, and
        # feedback.py itself is training-data plumbing — stdlib
        # file work with no detector, MQTT, HA, or server code.
        src = self.panel_src
        self.assertIn("record_verdict", src)
        # v1.6.0: the drawn-box verdict and the frozen-live-frame
        # lessons file through the same module, nowhere else.
        self.assertIn("record_boxed", src)
        self.assertIn("record_boxed_bytes", src)
        self.assertIn("record_verdict_bytes", src)
        feedback_path = os.path.join(APP, "feedback.py")
        self.assertTrue(os.path.isfile(feedback_path))
        with open(feedback_path, encoding="utf-8") as fh:
            fsrc = fh.read()
        self.assertIn("TRAINING DATA ONLY", fsrc)
        for name in ("from detector", "import detector", "mqtt_pub",
                     "ha_api", "import webui", "call_service",
                     "http.server", "socket"):
            self.assertNotIn(
                name, fsrc, f"{name!r} found in feedback.py: verdict "
                "filing is training-data plumbing with no path to "
                "detection, presence, the model, or the network")

    def test_settings_post_is_token_guarded(self):
        src = self.panel_src
        self.assertIn("form_token", src)
        self.assertIn("compare_digest", src)  # constant-time check
        self.assertIn("403", src)

    def test_selfconfig_scope_is_own_options_restart_info(self):
        self.assertTrue(
            os.path.isfile(SELFCONFIG), "the settings writer is missing")
        with open(SELFCONFIG, encoding="utf-8") as fh:
            src = fh.read()
        self.assertIn("/addons/self/options", src)
        self.assertIn("/addons/self/restart", src)
        self.assertIn("/addons/self/info", src)
        # Nothing beyond this add-on: no core API URL, no service
        # call, no other add-on's slug in a path. (Quote-prefixed:
        # the module's own docstring prose may NAME what it avoids;
        # what is forbidden is using it.)
        self.assertNotIn('"/core', src)
        self.assertNotIn("call_service(", src)
        self.assertNotIn("/addons/", src.replace("/addons/self/", ""))

    def test_no_self_update_endpoint_anywhere(self):
        # An add-on cannot update itself; the panel links out only.
        # Guard the whole app tree against anyone "fixing" that.
        for path in glob.glob(os.path.join(APP, "*.py")):
            with open(path, encoding="utf-8") as fh:
                src = fh.read()
            for pattern in ("self/update", '"/update', "'/update"):
                self.assertNotIn(
                    pattern, src, f"{pattern!r} found in {path}: no code "
                    "may call a Supervisor update endpoint"
                )


if __name__ == "__main__":
    unittest.main()
