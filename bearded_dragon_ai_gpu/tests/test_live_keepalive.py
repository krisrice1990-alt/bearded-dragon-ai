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

Chunked (v1.12.9): the stream used to be close-delimited
(Connection: close, ends at EOF) — the only response-visible
change since the video streamed steadily, and the prime
suspect for live.mjpg never displaying through Ingress. It is
now Transfer-Encoding: chunked: each part is one chunk, and
a clean end is the terminating 0-chunk — the standard
HTTP/1.1 streaming format. Keep-alive stays on, so after a
clean end the connection is still usable for the next
request. The tests below read the raw stream, so they parse
the chunk framing themselves (see _dechunk) instead of
assuming bare multipart bytes.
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


def _read_headers(sock, deadline_s=5.0):
    """Read the response header block; return (headers, rest).

    headers is the decoded header text (status line included);
    rest is any body bytes that arrived with it.
    """
    buf = b""
    deadline = time.monotonic() + deadline_s
    sock.settimeout(max(0.1, deadline - time.monotonic()))
    while b"\r\n\r\n" not in buf and time.monotonic() < deadline:
        try:
            chunk = sock.recv(4096)
        except socket.timeout:
            break
        if not chunk:
            break
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    return head.decode("latin-1", "replace"), rest


def _dechunk(buf):
    """Parse chunked framing from raw bytes.

    Returns (payloads, terminated, rest): payloads is the list
    of chunk bodies in order; terminated is True once the
    0-chunk (plus its trailing CRLF) was seen; rest is any
    bytes past the parsed prefix (a partial chunk, or data
    after the terminator).
    """
    payloads = []
    i = 0
    while True:
        j = buf.find(b"\r\n", i)
        if j == -1:
            return payloads, False, buf[i:]
        try:
            size = int(buf[i:j].split(b";", 1)[0].strip(), 16)
        except ValueError:
            return payloads, False, buf[i:]
        start = j + 2
        if size == 0:
            return payloads, buf[start:start + 2] == b"\r\n", \
                buf[start + 2:]
        if len(buf) < start + size + 2:
            return payloads, False, buf[i:]
        payloads.append(buf[start:start + size])
        i = start + size + 2


def _read_until_terminated(sock, deadline_s=5.0):
    """Read until the chunked 0-chunk terminator, or EOF/deadline.

    Returns (buf, terminated, eof).
    """
    buf = b""
    deadline = time.monotonic() + deadline_s
    sock.settimeout(max(0.1, deadline - time.monotonic()))
    while time.monotonic() < deadline:
        _, terminated, _ = _dechunk(buf)
        if terminated:
            return buf, True, False
        try:
            chunk = sock.recv(65536)
        except socket.timeout:
            break
        if not chunk:
            return buf, False, True
        buf += chunk
    _, terminated, _ = _dechunk(buf)
    return buf, terminated, False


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

    def test_stream_sends_chunked_headers(self):
        # The stream is Transfer-Encoding: chunked (v1.12.9),
        # not the close-delimited form: no Connection: close,
        # no Content-Length on the stream response.
        self.source.serve(FRAME_A)
        sock = self._open_stream()
        head, _ = _read_headers(sock)
        lower = head.lower()
        self.assertIn("200", head.splitlines()[0],
                      "stream did not answer 200: %r" % head)
        self.assertIn("multipart/x-mixed-replace", lower)
        self.assertIn("transfer-encoding: chunked", lower,
                      "stream is not chunked: %r" % head)
        self.assertNotIn("connection: close", lower,
                         "close-delimited form survived: %r" % head)
        self.assertNotIn("content-length:", lower,
                         "a stream response must not carry "
                         "Content-Length: %r" % head)

    def test_chunk_framing_is_exact(self):
        # Each part goes out as exactly one chunk: the
        # declared size matches the part bytes, chunks are
        # CRLF-terminated, and every part is a well-formed
        # multipart part carrying the frame.
        self.source.serve(FRAME_A)
        with mock.patch.object(webui, "_LIVE_KEEPALIVE_S", 0.4):
            sock = self._open_stream()
            buf, eof = _read_until(sock, FRAME_A, count=2)
            self.assertFalse(eof, "stream closed during the gap")
            head, _, body = buf.partition(b"\r\n\r\n")
            payloads, terminated, _ = _dechunk(body)
            self.assertFalse(terminated,
                             "stream ended while it should flow")
            self.assertGreaterEqual(len(payloads), 2,
                "fewer than 2 chunks for 2 frames: %d" % len(payloads))
            for payload in payloads:
                self.assertTrue(payload.startswith(b"--frame\r\n"),
                                "chunk is not a multipart part: %r"
                                % payload[:40])
                self.assertTrue(payload.endswith(b"\r\n"),
                                "part missing its trailing CRLF")
                self.assertIn(
                    b"Content-Length: %d\r\n\r\n" % len(FRAME_A),
                    payload, "part Content-Length does not match "
                    "the frame: %r" % payload[:120])
                self.assertIn(FRAME_A, payload,
                              "chunk does not carry the frame")

    def test_stream_ends_with_terminating_chunk_when_the_source_truly_fails(self):
        # Honest failure stays: a dead source ends the stream
        # (the page falls back to stills and says so), it is
        # never papered over with keepalives. The end is now
        # the chunked 0-chunk — not EOF: keep-alive stays on,
        # so the same connection answers the next request.
        self.source.serve(FRAME_A)
        sock = self._open_stream()
        buf, eof = _read_until(sock, FRAME_A, count=1)
        self.assertFalse(eof)
        self.source.die()
        buf, terminated, eof = _read_until_terminated(
            sock, deadline_s=5.0)
        self.assertFalse(eof, "connection closed instead of "
                         "ending cleanly with the 0-chunk")
        self.assertTrue(terminated,
                        "stream did not end with the 0-chunk "
                        "after the source died")
        # The connection is still usable afterwards.
        sock.settimeout(5)
        sock.sendall(
            b"GET /api/status HTTP/1.1\r\nHost: localhost\r\n"
            b"Connection: close\r\n\r\n")
        head, _ = _read_headers(sock, deadline_s=5.0)
        self.assertIn("200", head.splitlines()[0],
                      "connection not reusable after the stream "
                      "ended: %r" % head)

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
