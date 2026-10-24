"""Live view through Home Assistant (v1.8.0): no URL to type.

The panel's live view now comes from the camera the app already
watches: app/ha_api.py opens Home Assistant's MJPEG stream for the
configured camera (GET /core/api/camera_proxy_stream/<entity>,
Supervisor token, the same base as camera_proxy), and
app/hastream.py is the viewer-gated shared source the panel
proxies: the upstream runs only while a viewer is watching,
concurrent viewers share one connection, buffers stay bounded,
and a failed/stalled/ended stream marks itself failed so the
panel falls back to labelled stills instead of faking a feed.

Everything runs on fakes — no network, no real camera. The pins:
the pinned stream path + guard in ha_api, bytes flowing through
the panel's /live.mjpg proxy with the right content type,
disconnect stopping the upstream, the fallback labelling in
status(), freeze-frame source selection in both modes, and the
RTSP override's precedence in main.make_live_source.
"""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import ha_api  # noqa: E402
import hastream  # noqa: E402
import main as worker_main  # noqa: E402
from ha_api import CameraError, CameraUnavailable, HomeAssistantAPI  # noqa: E402
from hastream import HaCameraStream  # noqa: E402
from liveview import LiveView  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

ENTITY = "camera.terrarium"
FRAME1 = b"\xff\xd8FRAME-ONE\xff\xd9"
FRAME2 = b"\xff\xd8FRAME-TWO\xff\xd9"
SNAP = "20261024_120510_bearded_dragon.jpg"


def mjpeg(*frames):
    out = b""
    for frame in frames:
        out += (b"--frame\r\nContent-Type: image/jpeg\r\n"
                b"Content-Length: " + str(len(frame)).encode("ascii")
                + b"\r\n\r\n" + frame + b"\r\n")
    return out


def wait_for(predicate, timeout=5.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class ChunkResponse:
    """Response stand-in: serves its chunks, then blocks until
    closed (a live stream with no new picture yet), then EOF."""

    def __init__(self, chunks=()):
        self._chunks = list(chunks)
        self.closed = False
        self._closed_event = threading.Event()

    def read(self, _n=-1):
        if self._chunks:
            return self._chunks.pop(0)
        self._closed_event.wait(timeout=2.0)
        return b""

    def close(self):
        self.closed = True
        self._closed_event.set()


class RepeatingResponse:
    """Response stand-in: a new frame every interval, forever,
    until closed — a healthy live stream."""

    def __init__(self, frame=FRAME1, interval=0.02):
        self._frame = frame
        self._interval = interval
        self.closed = False

    def read(self, _n=-1):
        if self.closed:
            return b""
        time.sleep(self._interval)
        return mjpeg(self._frame)

    def close(self):
        self.closed = True


class TestHaApiStreamGuard(unittest.TestCase):
    """The stream path is pinned in ha_api, in camera_proxy style."""

    def setUp(self):
        self.calls = []
        self.real_urlopen = ha_api.urllib.request.urlopen
        self.addCleanup(
            setattr, ha_api.urllib.request, "urlopen", self.real_urlopen)

    def install_urlopen(self, fn):
        ha_api.urllib.request.urlopen = fn

    def test_open_camera_stream_requests_the_pinned_path(self):
        api = HomeAssistantAPI(token="tok-123", base="http://supervisor")

        class Resp:
            status = 200

        def fake_urlopen(req, timeout=None):
            self.calls.append((req, timeout))
            return Resp()

        self.install_urlopen(fake_urlopen)
        resp = api.open_camera_stream(ENTITY)
        self.assertEqual(resp.status, 200)
        req, _timeout = self.calls[0]
        self.assertEqual(
            req.full_url,
            "http://supervisor/core/api/camera_proxy_stream/"
            "camera.terrarium")
        self.assertEqual(req.get_method(), "GET")
        self.assertEqual(req.get_header("Authorization"), "Bearer tok-123")

    def test_open_camera_stream_404_is_camera_unavailable(self):
        api = HomeAssistantAPI(token="x")

        def fake_urlopen(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 404, "not found", None, io.BytesIO(b""))

        self.install_urlopen(fake_urlopen)
        with self.assertRaises(CameraUnavailable):
            api.open_camera_stream(ENTITY)

    def test_open_camera_stream_500_is_camera_error(self):
        api = HomeAssistantAPI(token="x")

        def fake_urlopen(req, timeout=None):
            raise urllib.error.HTTPError(
                req.full_url, 500, "oops", None, io.BytesIO(b""))

        self.install_urlopen(fake_urlopen)
        with self.assertRaises(CameraError):
            api.open_camera_stream(ENTITY)

    def test_open_camera_stream_rejects_non_camera_entities(self):
        api = HomeAssistantAPI(token="x")
        self.install_urlopen(
            lambda req, timeout=None: self.fail("network must not run"))
        for bad in ("", "light.kitchen", "camera.a/b", "camera.a?x=1",
                    "../camera.x", "camera.a b", "camera..x"):
            with self.assertRaises(CameraError, msg=bad):
                api.open_camera_stream(bad)


class TestHaCameraStream(unittest.TestCase):
    def make_stream(self, opener, **kw):
        kw.setdefault("stall_seconds", 30.0)
        kw.setdefault("retry_after", 30.0)
        stream = HaCameraStream(ENTITY, opener, **kw)
        self.addCleanup(stream.stop)
        return stream

    def test_frames_flow_and_sequence_grows(self):
        resp = ChunkResponse([mjpeg(FRAME1), mjpeg(FRAME2)])
        stream = self.make_stream(lambda entity: resp)
        self.assertTrue(stream.acquire())
        self.assertTrue(wait_for(lambda: stream.latest()[1] >= 2))
        self.assertEqual(stream.latest(), (FRAME2, 2))
        self.assertTrue(stream.ok())
        self.assertFalse(stream.failed())

    def test_viewers_share_one_upstream_and_last_release_stops_it(self):
        calls = {"n": 0}
        resp = RepeatingResponse()

        def opener(entity):
            calls["n"] += 1
            self.assertEqual(entity, ENTITY)
            return resp

        stream = self.make_stream(opener)
        self.assertTrue(stream.acquire())
        self.assertTrue(stream.acquire())
        self.assertEqual(stream.viewers(), 2)
        self.assertTrue(wait_for(lambda: stream.latest()[1] >= 1))
        self.assertEqual(calls["n"], 1)  # one shared upstream
        stream.release()
        self.assertFalse(resp.closed)  # one viewer still watching
        stream.release()
        self.assertEqual(stream.viewers(), 0)
        self.assertTrue(resp.closed)  # last viewer stopped it

    def test_no_viewer_no_upstream(self):
        calls = {"n": 0}

        def opener(entity):
            calls["n"] += 1
            return ChunkResponse()

        stream = self.make_stream(opener)
        time.sleep(0.1)
        self.assertEqual(calls["n"], 0)  # viewer-gated: nothing runs
        self.assertEqual(stream.latest(), (None, 0))
        self.assertFalse(stream.ok())

    def test_failed_opener_marks_failed_and_cools_down(self):
        now = [1000.0]

        def opener(entity):
            raise CameraError("stream refused")

        stream = self.make_stream(
            opener, retry_after=30.0, clock=lambda: now[0])
        self.assertTrue(stream.available())  # not tried yet
        self.assertTrue(stream.acquire())
        self.assertTrue(wait_for(lambda: stream.failed()))
        self.assertFalse(stream.ok())
        self.assertEqual(stream.latest(), (None, 0))
        stream.release()
        # Inside the cooldown: not available, acquire refuses.
        self.assertFalse(stream.available())
        self.assertFalse(stream.acquire())
        # After the cooldown the panel may offer it again.
        now[0] += 31.0
        self.assertTrue(stream.available())

    def test_stream_ending_marks_failed(self):
        stream = self.make_stream(lambda entity: io.BytesIO(mjpeg(FRAME1)))
        self.assertTrue(stream.acquire())
        self.assertTrue(wait_for(lambda: stream.failed()))
        # The frame from a dead stream is cleared: freeze-frame
        # callers fall back to snapshots, never to a dead frame.
        self.assertIsNone(stream.latest()[0])

    def test_stalled_stream_marks_failed(self):
        class DripResponse:
            """One frame, then an endless slow drip of non-picture
            bytes: the stream is open but no picture ever arrives."""

            def __init__(self):
                self._first = True
                self.closed = False

            def read(self, _n=-1):
                if self._first:
                    self._first = False
                    return mjpeg(FRAME1)
                time.sleep(0.05)
                return b"not-a-picture"

            def close(self):
                self.closed = True

        stream = self.make_stream(
            lambda entity: DripResponse(), stall_seconds=0.25)
        self.assertTrue(stream.acquire())
        self.assertTrue(wait_for(lambda: stream.failed()))
        self.assertIsNone(stream.latest()[0])

    def test_extract_jpeg_discards_framing_and_waits_for_complete(self):
        frame, rest = hastream._extract_jpeg(
            b"--frame\r\nheaders\r\n\r\n" + FRAME1 + b"\r\n--frame")
        self.assertEqual(frame, FRAME1)
        self.assertEqual(rest, b"\r\n--frame")
        partial, rest = hastream._extract_jpeg(b"\xff\xd8half")
        self.assertIsNone(partial)
        self.assertEqual(rest, b"\xff\xd8half")


class PanelCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.snaps = os.path.join(self._tmp.name, "snapshots")
        self.uncertain = os.path.join(self._tmp.name, "uncertain")
        os.makedirs(self.snaps)
        os.makedirs(self.uncertain)
        self.state = PanelState(
            ENTITY, "model", self.snaps, self.uncertain)

    def write_snap(self, name=SNAP, body=b"\xff\xd8snap"):
        with open(os.path.join(self.snaps, name), "wb") as fh:
            fh.write(body)


class TestPanelHaMode(PanelCase):
    def test_status_labels_ha_live_then_snapshots_fallback(self):
        def opener(entity):
            raise CameraError("no stream")

        stream = HaCameraStream(ENTITY, opener, retry_after=300.0)
        self.addCleanup(stream.stop)
        self.state.attach_live(stream)
        status = self.state.status()
        self.assertEqual(status["live_source"], "ha")
        self.assertEqual(status["live_mode"], "live")
        self.assertTrue(status["live"])  # offered; page will try it
        # The stream fails: status flips to the labelled fallback.
        self.assertTrue(stream.acquire())
        self.assertTrue(wait_for(lambda: stream.failed()))
        stream.release()
        self.write_snap()
        status = self.state.status()
        self.assertEqual(status["live_source"], "ha")
        self.assertEqual(status["live_mode"], "snapshots")
        self.assertFalse(status["live"])
        self.assertFalse(status["live_ok"])
        # Zones canvas follows the same honesty: snapshot, not live.
        self.assertEqual(
            status["zones_canvas"], {"source": "snapshot", "snapshot": SNAP})

    def test_freeze_frame_uses_proxy_frame_in_stream_mode(self):
        resp = ChunkResponse([mjpeg(FRAME1)])
        stream = HaCameraStream(ENTITY, lambda entity: resp)
        self.addCleanup(stream.stop)
        self.state.attach_live(stream)
        # Before any viewer there is no proxy frame to freeze.
        self.assertEqual(self.state.freeze_live_frame(), (None, 0))
        self.assertTrue(stream.acquire())
        self.addCleanup(stream.release)
        self.assertTrue(wait_for(lambda: stream.latest()[0] == FRAME1))
        data, freeze_id = self.state.freeze_live_frame()
        self.assertEqual(data, FRAME1)
        self.assertGreater(freeze_id, 0)
        self.assertEqual(self.state.frozen_live_frame(freeze_id), FRAME1)
        status = self.state.status()
        self.assertEqual(status["live_mode"], "live")
        self.assertTrue(status["live_ok"])
        self.assertEqual(
            status["zones_canvas"], {"source": "live", "snapshot": None})

    def test_page_labels_the_modes(self):
        server = PanelServer(self.state, 0)
        server.start()
        self.addCleanup(server.stop)
        with urllib.request.urlopen(
                f"http://127.0.0.1:{server.port}/", timeout=5) as resp:
            text = resp.read().decode("utf-8")
        self.assertIn("Live through Home Assistant", text)
        self.assertIn(
            "Snapshots — the camera's stream didn't answer", text)
        self.assertIn("Optional — only for a smoother", text)


class TestPanelHaHttpProxy(PanelCase):
    def setUp(self):
        super().setUp()
        self.server = PanelServer(self.state, 0)
        self.server.start()
        self.addCleanup(self.server.stop)
        self.port = self.server.port

    def test_live_mjpg_proxies_ha_frames_and_disconnect_stops(self):
        resp = RepeatingResponse(frame=FRAME2)
        stream = HaCameraStream(ENTITY, lambda entity: resp)
        self.addCleanup(stream.stop)
        self.state.attach_live(stream)
        with socket.create_connection(
                ("127.0.0.1", self.port), timeout=5) as sock:
            sock.sendall(
                b"GET /live.mjpg HTTP/1.1\r\nHost: localhost\r\n\r\n")
            buf = b""
            while FRAME2 not in buf and len(buf) < 65536:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                buf += chunk
        self.assertIn(b"multipart/x-mixed-replace; boundary=frame", buf)
        self.assertIn(b"Content-Type: image/jpeg", buf)
        self.assertIn(FRAME2, buf)
        # The viewer is gone: the shared upstream must be stopped.
        self.assertTrue(
            wait_for(lambda: stream.viewers() == 0 and resp.closed),
            "upstream stream was not stopped after disconnect")

    def test_live_mjpg_503_when_the_camera_cannot_stream(self):
        def opener(entity):
            raise CameraError("no stream")

        stream = HaCameraStream(ENTITY, opener, retry_after=300.0)
        self.addCleanup(stream.stop)
        self.state.attach_live(stream)
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}/live.mjpg")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                code = resp.status
        except urllib.error.HTTPError as exc:
            code = exc.code
        self.assertEqual(code, 503)
        # And the panel status now labels the stills fallback.
        payload = json.loads(urllib.request.urlopen(
            f"http://127.0.0.1:{self.port}/api/status",
            timeout=5).read())
        self.assertEqual(payload["live_mode"], "snapshots")
        self.assertEqual(payload["live_source"], "ha")


class TestLiveSourcePrecedence(unittest.TestCase):
    """main.make_live_source: RTSP set -> RTSP wins; empty -> HA."""

    class FakeHa:
        def __init__(self):
            self.open_camera_stream = lambda entity: None

    def test_rtsp_url_set_wins(self):
        source = worker_main.make_live_source(
            {"live_stream_url": "rtsp://user:pw@192.0.2.10/stream",
             "camera_entity": ENTITY}, self.FakeHa())
        self.assertIsInstance(source, LiveView)

    def test_empty_url_uses_home_assistant(self):
        source = worker_main.make_live_source(
            {"live_stream_url": "", "camera_entity": ENTITY},
            self.FakeHa())
        self.assertIsInstance(source, HaCameraStream)
        self.assertEqual(source.source_kind, "ha")
        status_entity = source._entity
        self.assertEqual(status_entity, ENTITY)


if __name__ == "__main__":
    unittest.main()
