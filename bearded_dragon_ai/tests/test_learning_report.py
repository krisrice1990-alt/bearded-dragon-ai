"""Learning progress (v1.9.7): the AI's feedback to Muse.

The panel's "Learning progress" section plus GET
/api/learning-report — a readout and a downloadable report
of (1) whether the AI is actually detecting with its model
right now, and (2) how its learning is going: lessons given,
frames still waiting, and what it is getting wrong. The
report is the AI's feedback to the owner's AI assistant: the
owner hands it over and the assistant uses it to help the AI learn (more lessons of a kind,
a retrain, a threshold change). So the report must be honest
about what it knows and never invent progress: counts come
from the feedback store, detection state from status(), and
the note that lessons are training data for the NEXT model —
they never change the running detector — is printed in it.
"""
import hashlib
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import feedback  # noqa: E402
from webui import _PAGE_HTML, PanelServer, PanelState  # noqa: E402

MODEL_BYTES = b"fake-model-bytes-for-sha-test"
JPEG = (b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01"
        b"\x00\x00\xff\xd9")


class LearningCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        self.feedback_root = os.path.join(self._tmp.name, "feedback")
        for path in (self.snaps, self.uncertain, self.feedback_root):
            os.makedirs(path)
        self.model_path = os.path.join(self._tmp.name, "model.onnx")
        with open(self.model_path, "wb") as fh:
            fh.write(MODEL_BYTES)
        self.model_sha = hashlib.sha256(MODEL_BYTES).hexdigest()

    def make_state(self, settings=None, mode="model"):
        base = {
            "camera_entity": "camera.terrarium",
            "scan_interval": 10,
            "confidence_threshold": 0.45,
            "mqtt_host": "core-mosquitto",
            "mqtt_port": 1883,
            "mqtt_use_tls": False,
            "mqtt_username": "homeassistant",
            "mqtt_password": "SECRET-MQTT-PASSWORD",
            "live_stream_url": "SECRET-RTSP-URL",
            "discovery_prefix": "homeassistant",
            "activity_enabled": True,
            "model_path": self.model_path,
        }
        if settings:
            base.update(settings)
        return PanelState(
            "camera.terrarium", mode, self.snaps, self.uncertain,
            settings=base, feedback_root=self.feedback_root)

    def give_lessons(self):
        # Two yes, one no, one boxed — the store's real counts.
        feedback.record_verdict_bytes(
            JPEG, "yes-1.jpg", "yes", self.feedback_root)
        feedback.record_verdict_bytes(
            JPEG, "yes-2.jpg", "yes", self.feedback_root)
        feedback.record_verdict_bytes(
            JPEG, "no-1.jpg", "no", self.feedback_root)
        feedback.record_boxed_bytes(
            JPEG, "boxed-1.jpg", [0.2, 0.2, 0.6, 0.6],
            self.feedback_root)

    def add_waiting_frame(self):
        with open(os.path.join(
                self.uncertain,
                "uncertain_20261024-120000_0.25.jpg"), "wb") as fh:
            fh.write(JPEG)


class TestLearningReport(LearningCase):
    def test_report_has_detection_and_learning_sections(self):
        self.give_lessons()
        self.add_waiting_frame()
        state = self.make_state()
        state.update(
            present={"bearded_dragon": True},
            confidence={"bearded_dragon": 0.9}, camera_ok=True)
        report = state.learning_report()
        self.assertIn("Bearded Dragon Detector — learning report", report)
        for section in ("Detection", "Learning", "What the AI is telling Muse"):
            self.assertIn(section, report)
        self.assertIn("Mode: model (AI model on)", report)
        self.assertIn("Model SHA-256 on disk: " + self.model_sha, report)
        self.assertIn("bearded_dragon: seen (confidence 0.90)", report)
        self.assertIn("Lessons given: 4", report)
        self.assertIn("Yes: 2", report)
        self.assertIn("No: 1", report)
        self.assertIn("Boxed: 1", report)
        self.assertIn("Frames waiting for your answer: 1", report)

    def test_report_names_what_it_gets_wrong(self):
        # A "no" is the AI saying it saw the pet and being
        # corrected — the report must surface those as what
        # it is getting wrong, with when they happened.
        self.give_lessons()
        state = self.make_state()
        report = state.learning_report()
        self.assertIn("Times corrected (said your pet, was wrong): 1", report)
        self.assertIn("no-1.jpg", report)

    def test_report_says_lessons_do_not_change_live_detection(self):
        state = self.make_state()
        report = state.learning_report()
        self.assertIn(
            "lessons are training data for the next model",
            report.lower())
        self.assertIn("never change the running detector", report)

    def test_report_with_no_lessons_says_so(self):
        state = self.make_state()
        report = state.learning_report()
        self.assertIn("Lessons given: 0", report)
        self.assertIn("No lessons yet", report)
        self.assertIn("Frames waiting for your answer: 0", report)

    def test_report_motion_only_says_no_ai_detection(self):
        state = self.make_state(settings={"model_path": ""},
                                mode="motion")
        state.update(camera_ok=True)
        report = state.learning_report()
        self.assertIn("Mode: motion (motion only)", report)
        self.assertIn("No AI model configured", report)

    def test_report_never_prints_secrets(self):
        state = self.make_state()
        report = state.learning_report()
        self.assertNotIn("SECRET-MQTT-PASSWORD", report)
        self.assertNotIn("SECRET-RTSP-URL", report)


class TestLearningReportHttp(LearningCase):
    def get(self, path):
        server = PanelServer(self.state, 0)
        server.start()
        self.addCleanup(server.stop)
        url = f"http://127.0.0.1:{server.port}{path}"
        try:
            with urllib.request.urlopen(url) as resp:
                return (resp.status, resp.headers.get("Content-Type"),
                        resp.headers.get("Content-Disposition"),
                        resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, None, None, exc.read()

    def test_get_learning_report_downloads_it(self):
        self.give_lessons()
        self.state = self.make_state()
        self.state.update(
            present={"bearded_dragon": True},
            confidence={"bearded_dragon": 0.9}, camera_ok=True)
        code, ctype, disp, body = self.get("/api/learning-report")
        self.assertEqual(code, 200)
        self.assertIn("text/plain", ctype)
        self.assertIn("attachment", disp)
        self.assertIn("learning-report", disp)
        # The report carries a generation timestamp, so two
        # calls a moment apart differ on that one line —
        # compare with it stripped.
        def _without_generated(text):
            return "\n".join(
                ln for ln in text.splitlines()
                if not ln.startswith("Generated: "))
        self.assertEqual(
            _without_generated(body.decode("utf-8")),
            _without_generated(self.state.learning_report()))


class TestLearningSectionHtml(unittest.TestCase):
    def test_page_has_learning_progress_section_and_download(self):
        # v1.12.34: the Learning progress heading stays in
        # Teach; its per-report download button is gone.
        # The logging consolidation then moved the bundle
        # controls into Settings → Help & support (Copy
        # support report). The endpoint stays server-side.
        # v1.12.77 (owner's amendment): the phone app's
        # Progress design REPLACED that section — the old
        # "Learning progress" heading and readout are gone,
        # and exactly one Progress section stands in Teach.
        self.assertNotIn("Learning progress", _PAGE_HTML)
        self.assertIn("<h2>Progress</h2>", _PAGE_HTML)
        self.assertNotIn("learningreport", _PAGE_HTML)
        self.assertIn("support-copy", _PAGE_HTML)
        # Endpoint stays server-side (in webui.py, not page HTML):
        # the bundle assembler calls learning_report() itself.
        src = open(os.path.join(os.path.dirname(__file__), "..", "app",
                                "webui.py"), encoding="utf-8").read()
        self.assertIn('"/api/learning-report"', src)

    def test_download_button_cannot_overlap_the_readout(self):
        # The download is an <a>, not a <button>: an anchor
        # is display:inline by default, so the .savebtn
        # vertical padding painted over the readout lines
        # above it instead of pushing them apart — on the
        # owner's phone 2026-10-24 it covered "frames
        # waiting for your answer: 14". The button must be
        # inline-block so its padding takes up layout space,
        # and its row must lay button and hint out as flex
        # items so the hint cannot crowd under the button
        # on a narrow phone.
        style = _PAGE_HTML.split("<style>", 1)[1].split("</style>", 1)[0]

        def _rule(selector):
            start = style.index(selector)
            return style[start:style.index("}", start)]

        self.assertIn("display: inline-block", _rule(".savebtn {"))
        self.assertIn("display: flex", _rule(".reportrow {"))


if __name__ == "__main__":
    unittest.main()
