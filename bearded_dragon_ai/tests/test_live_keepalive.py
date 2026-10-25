"""Live MJPEG stream stays up (v1.12.5): keep it live, stop it dropping out.

The owner's call: the live stream stays — he explicitly
rejected switching the live picture to refreshing stills.
What dropped was the panel picture (/live.mjpg through
Ingress) on his phone, in and out, over and over, while the
detector feed itself was steady (frames fresh, 1 reconnect
this run). Two defects in the code, both fixed here:

- the server went completely silent during any frame gap
  (RTSP reconnect: backoff up to 60s plus the connect wait),
  so an idle connection was free to be killed by a proxy or
  the phone browser — now a gap longer than _LIVE_KEEPALIVE_S
  re-sends the last frame, so bytes keep flowing;
- the page tore its own live img down on any tick where
  live flickered false (ok() goes false 10s into a gap), and
  rebuilt it when frames resumed — the stream was killed
  from the browser side on every transient gap. The page fix
  is covered by the node driver in tests/test_tabs.py; these
  tests cover the server half.

Also: a stalled viewer no longer wedges its handler thread
forever (send timeout), and a source that truly fails still
ends the stream at once — honest failure, never a fake feed.
"""

import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

sys.path.insert(
    0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "app")))

import webui  # noqa: E402
from webui import PanelServer, PanelState  # noqa: E402

FRAME_A = b"\xff\xd8" + b"A" * 64 + b"\xff\xd9"
FRAME_B = b"\xff\xd8" + b"B" * 64 + b"\xff\xd9"
BIG_FRAME = b"\xff\xd8" + b"Z" * (2 * 1024 * 1024) + b"\xff\xd9"


class StallingLiveSource:
    """A live source whose frames the test drives by hand.

    latest() mirrors the real RtspSource: it returns the
    newest frame and only advances the sequence when a NEW
    frame arrives — a stalled source keeps returning the
    last frame with the same sequence, ok() goes false
    (stale), but failed() stays false: the source is not
    dead, it is reconnecting. die() is the terminal case.
    """

    source_kind = "rtsp"

    def __init__(self):
        self._lock = threading.Lock()
        self._frame = None
        self._seq = 0
        self._ok = True
        self._dead = False
        self.released = False

    def serve(self, frame):
        with self._lock:
            self._frame = frame
            self._seq += 1
            self._ok = True

    def stall(self):
        with self._lock:
            self._ok = False

    def die(self):
        with self._lock:
            self._dead = True

    def latest(self):
        with self._lock:
            return self._frame, self._seq

    def ok(self):
        with self._lock:
            return self._ok

    def failed(self):
        with self._lock:
            return self._dead

    def acquire(self):
        return True

    def release(self):
        self.released = True


def _read_until(sock, marker, count=1, deadline_s=10.0):
    """Read until marker appears count times, or EOF/deadline.

    Returns (buf, eof) — eof True only when the server closed
    the connection before the marker count was reached.
    """
    buf = b""
    deadline = time.monotonic() + deadline_s
    sock.settimeout(max(0.1, deadline - time.monotonic()))
    while buf.count(marker) < count and time.monotonic() < deadline:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            return buf, True
        buf += chunk
    return buf, False


def _wait_for_eof(sock, deadline_s=5.0):
    """True when the server closes the connection before the deadline."""
    deadline = time.monotonic() + deadline_s
    sock.settimeout(max(0.1, deadline - time.monotonic()))
    while time.monotonic() < deadline:
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            return False
        if not chunk:
            return True
    return False


def _assert_still_open(sock):
    """The connection is still up: a read returns bytes (the
    stream keeps flowing) or times out — never EOF."""
    sock.settimeout(1.0)
    try:
        chunk = sock.recv(4096)
    except socket.timeout:
        return
    assert chunk != b"", "stream closed (EOF) while it should stay up"


class LiveKeepaliveCase(unittest.TestCase):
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
        self.source = StallingLiveSource()
        self.state.attach_live(self.source)

    def _open_stream(self):
        sock = socket.create_connection(
            ("127.0.0.1", self.server.port), timeout=5)
        self.addCleanup(sock.close)
        sock.sendall(
            b"GET /live.mjpg HTTP/1.1\r\nHost: localhost\r\n\r\n")
        return sock

    def test_keepalive_resends_last_frame_through_a_gap(self):
        # One frame, then a stall (reconnect gap): the stream
        # must keep delivering the last frame instead of
        # going silent — silence is what let a proxy kill it.
        self.source.serve(FRAME_A)
        with mock.patch.object(webui, "_LIVE_KEEPALIVE_S", 0.4):
            sock = self._open_stream()
            buf, eof = _read_until(sock, FRAME_A, count=2)
            self.assertFalse(eof, "stream closed during the gap")
            self.assertGreaterEqual(buf.count(FRAME_A), 2,
                "no keepalive re-send of the last frame")
            # And the connection is still open afterwards.
            _assert_still_open(sock)

    def test_stream_survives_a_stale_period_and_resumes(self):
        # The gap the owner saw: frames stop (ok() false,
        # failed() false), then resume. The stream must not
        # end, and the resumed frame must arrive on it.
        self.source.serve(FRAME_A)
        with mock.patch.object(webui, "_LIVE_KEEPALIVE_S", 0.4):
            sock = self._open_stream()
            buf, eof = _read_until(sock, FRAME_A, count=1)
            self.assertFalse(eof)
            self.source.stall()
            self.assertFalse(self.source.ok())
            self.assertFalse(self.source.failed())
            time.sleep(1.0)
            self.source.serve(FRAME_B)
            buf, eof = _read_until(sock, FRAME_B, count=1)
            self.assertFalse(eof, "stream ended during the stale period")
            self.assertIn(FRAME_B, buf,
                "resumed frame never arrived on the same stream")
            _assert_still_open(sock)

    def test_stream_ends_at_once_when_the_source_truly_fails(self):
        # Honest failure stays: a dead source ends the stream
        # (the page falls back to stills and says so), it is
        # never papered over with keepalives.
        self.source.serve(FRAME_A)
        sock = self._open_stream()
        buf, eof = _read_until(sock, FRAME_A, count=1)
        self.assertFalse(eof)
        self.source.die()
        self.assertTrue(_wait_for_eof(sock, deadline_s=5.0),
            "stream stayed open after the source died")

    def test_stalled_viewer_does_not_wedge_the_server(self):
        # A viewer that stops draining must not hold its
        # handler thread forever: the send timeout ends the
        # stream, and the server keeps answering other
        # requests.
        self.source.serve(BIG_FRAME)
        with mock.patch.object(webui, "_LIVE_KEEPALIVE_S", 0.1), \
                mock.patch.object(webui, "_LIVE_SEND_TIMEOUT_S", 0.5):
            sock = self._open_stream()
            # Do NOT read for a while: 2 MB parts every 0.1s
            # fill every buffer, the server's writes block,
            # the send timeout must fire and end the stream.
            # (Reading here would drain the buffers and the
            # server would never block — the test would prove
            # nothing.)
            time.sleep(3.0)
            self.assertTrue(
                _wait_for_eof(sock, deadline_s=10.0),
                "stalled viewer never timed out")
        # The server is still alive for everyone else.
        import urllib.request
        with urllib.request.urlopen(
                f"http://127.0.0.1:{self.server.port}/api/status",
                timeout=5) as resp:
            self.assertEqual(resp.status, 200)


if __name__ == "__main__":
    unittest.main()
