"""the pet check-now (v1.12.47): one immediate scan, check + report only.

PanelState never runs the detector: it only calls the worker
runner the worker registers. The worker runs its normal
run_once() cycle (fresh frame, detector, presence publish,
tracker, panel update), so a found the pet is registered
exactly like a timed scan found him. No lesson is filed,
no Learn cycle starts, the model never changes here.

Reasons are only the ones the code can actually tell:
model_not_loaded, no_fresh_frame, below_threshold,
scan_busy, scan_failed, worker_not_running. Occlusion and
light change are never claimed as reasons.
"""
import io
import os
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import main as worker_main
from detector import Detection
from mqtt_pub import MqttPublisher
from uncertain import UncertainFrameCollector
from webui import PanelState, _PAGE_HTML

SETTINGS = {"host": "core-mosquitto", "port": 1883,
            "username": "addons", "password": "secret", "use_tls": False}
CFG = {"camera_entity": "camera.terrarium",
       "confidence_threshold": 0.45, "uncertainty_low": 0.20,
       "analysis_width": 640, "scan_interval": 3,
       "heartbeat_interval": 60}


def _jpeg():
    buf = io.BytesIO()
    from PIL import Image
    Image.new("RGB", (64, 48), (90, 90, 90)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeHA:
    def notify(self, service, title, message):
        pass


class FakeRtspSource:
    source_kind = "rtsp"

    def __init__(self, frame="ok"):
        self.frame = _jpeg() if frame == "ok" else None
        self._seq = 0

    def latest(self):
        if self.frame is None:
            return None, self._seq
        self._seq += 1
        return self.frame, self._seq

    def ok(self):
        return self.frame is not None

    def failed(self):
        return self.frame is None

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


class FakeClient:
    def __init__(self):
        self.published = []

    def username_pw_set(self, *a, **k):
        pass

    def will_set(self, *a, **k):
        pass

    def tls_set(self, *a, **k):
        pass

    def connect(self, *a, **k):
        pass

    def loop_start(self):
        pass

    def loop_stop(self):
        pass

    def disconnect(self):
        pass

    def publish(self, topic, payload, qos=0, retain=False):
        self.published.append((topic, payload, retain))


class ModelDetector:
    mode = "model"
    class_names = ("bearded_dragon",)

    def __init__(self, detections):
        self.detections = detections

    def detect(self, frame):
        return list(self.detections)


class MotionDetector:
    mode = "motion"
    class_names = ()

    def detect(self, frame):
        return []


def _worker(tmp, det, frame="ok"):
    client = FakeClient()
    pub = MqttPublisher(SETTINGS, "camera.terrarium",
                         ["bearded_dragon"], client=client)
    pub.connect()
    pub._on_connect(client, None, None, 0)
    collector = UncertainFrameCollector(os.path.join(tmp, "uncertain"), 10)
    cfg = dict(CFG, snapshot_dir=os.path.join(tmp, "snapshots"),
               live_stream_url="rtsp://x:secretpass@192.0.2.42:554/s",
               audio_enabled=False, audio_threshold=0.08)
    worker = worker_main.Worker(cfg, FakeHA(), det, pub, collector,
                                rtsp_source=FakeRtspSource(frame))
    client.published.clear()
    return worker, client


class PanelCheckNowCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        snaps = os.path.join(self._tmp.name, "snapshots")
        uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(snaps)
        os.makedirs(uncertain)
        self.state = PanelState("camera.terrarium", "model", snaps, uncertain)

    def test_no_runner_is_plain_reason(self):
        r = self.state.check_now()
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "worker_not_running")
        self.assertFalse(r["found"])

    def test_runner_result_passes_through(self):
        want = {"ok": True, "found": True, "reason": None,
                "message": "Found the pet", "box": [0.1, 0.2, 0.3, 0.4],
                "confidence": 0.9, "frame_at": "x", "present": True}
        self.state.attach_check_now_runner(lambda: want)
        self.assertEqual(self.state.check_now(), want)

    def test_runner_raising_is_scan_failed(self):
        def boom():
            raise RuntimeError("boom")
        self.state.attach_check_now_runner(boom)
        r = self.state.check_now()
        self.assertFalse(r["ok"])
        self.assertEqual(r["reason"], "scan_failed")


class WorkerCheckNowCase(unittest.TestCase):
    def test_found_registers_presence(self):
        with tempfile.TemporaryDirectory() as tmp:
            det = ModelDetector([Detection("bearded_dragon", 0.90,
                                            0.6, 0.3, 0.85, 0.6)])
            worker, client = _worker(tmp, det)
            r = worker.check_now()
            self.assertTrue(r["ok"])
            self.assertTrue(r["found"])
            self.assertTrue(r["present"])
            self.assertEqual(r["box"], [0.6, 0.3, 0.85, 0.6])
            self.assertAlmostEqual(r["confidence"], 0.90)
            self.assertIn("Found your pet", r["message"])
            states = [p for t, p, _ in client.published
                      if t.endswith("/bearded_dragon/state")]
            self.assertIn("ON", states)

    def test_below_threshold_reports_score_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            det = ModelDetector([Detection("bearded_dragon", 0.30,
                                            0.6, 0.3, 0.85, 0.6)])
            worker, client = _worker(tmp, det)
            r = worker.check_now()
            self.assertTrue(r["ok"])
            self.assertFalse(r["found"])
            self.assertEqual(r["reason"], "below_threshold")
            self.assertAlmostEqual(r["confidence"], 0.30)
            states = [p for t, p, _ in client.published
                      if t.endswith("/bearded_dragon/state")]
            self.assertNotIn("ON", states)

    def test_no_fresh_frame_is_plain_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            det = ModelDetector([Detection("bearded_dragon", 0.90,
                                            0.6, 0.3, 0.85, 0.6)])
            worker, _ = _worker(tmp, det, frame="none")
            r = worker.check_now()
            self.assertTrue(r["ok"])
            self.assertFalse(r["found"])
            self.assertEqual(r["reason"], "no_fresh_frame")

    def test_motion_only_does_not_claim_spike(self):
        with tempfile.TemporaryDirectory() as tmp:
            worker, client = _worker(tmp, MotionDetector())
            r = worker.check_now()
            self.assertFalse(r["ok"])
            self.assertFalse(r["found"])
            self.assertEqual(r["reason"], "model_not_loaded")
            self.assertEqual(client.published, [])

    def test_busy_cycle_is_plain_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            det = ModelDetector([Detection("bearded_dragon", 0.90,
                                            0.6, 0.3, 0.85, 0.6)])
            worker, _ = _worker(tmp, det)
            worker._cycle_lock.acquire()
            try:
                r = worker.check_now()
            finally:
                worker._cycle_lock.release()
            self.assertFalse(r["ok"])
            self.assertEqual(r["reason"], "scan_busy")


class CheckNowPanelWiringCase(unittest.TestCase):
    def test_button_and_endpoint_in_shipped_page(self):
        self.assertIn('id="checknow"', _PAGE_HTML)
        self.assertIn("__PET_NAME_CAP__ is in the cage now", _PAGE_HTML)
        self.assertIn("api/check-now", _PAGE_HTML)
        self.assertIn("checknowmsg", _PAGE_HTML)

    def test_js_node_check_clean(self):
        script = _PAGE_HTML.split("<script>", 1)[1].split("</script>", 1)[0]
        with tempfile.NamedTemporaryFile("w", suffix=".js",
                                         delete=False) as f:
            f.write(script)
            name = f.name
        try:
            r = subprocess.run(["node", "--check", name],
                               capture_output=True, text=True, timeout=30)
        finally:
            os.unlink(name)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
