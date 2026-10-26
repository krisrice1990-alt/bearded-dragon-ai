"""Live view through Home Assistant — no stream address to type.

v1.8.0, on the owner's ruling: "you shouldn't have to put in a
URL. The video should already be there. We have access to the
camera." He is right: the detector already fetches its scan
frames from the configured camera through Home Assistant
(the HA client module, camera proxy with the Supervisor
token). So the panel's live view now opens Home Assistant's
MJPEG stream for that SAME camera — through the pinned stream
method on that same client — and the
panel (app/webui.py, GET /live.mjpg) proxies it to the browser
inside the existing Ingress-only panel server.

Hard rules:

- View-only, exactly like app/liveview.py: detection never
  touches this module or the stream; detection keeps running on
  the frames fetched through camera_proxy in main.py.
- No new anything: no new host, no new credential, no new
  listening surface, no service calls. The only network act is
  one GET of the pinned stream path for the configured camera,
  authenticated with the Supervisor token the app already holds.
- Viewer-gated. The upstream stream runs ONLY while a panel
  viewer is watching: acquire() (first viewer) starts it,
  release() (last viewer gone) stops it and closes the upstream
  response. Concurrent viewers share ONE upstream connection.
  The app never holds the stream open for a page nobody has open.
- Latest frame only, bounded buffers: the reader thread keeps
  the newest JPEG frame and drops intermediates; its byte buffer
  is capped and resynchronises on the next JPEG start marker, so
  a malformed or endless part can never grow memory without
  limit. This is a view, not a recorder.
- Failure is honest and sticky for a cooldown: if the stream
  request fails (the camera entity can't stream), stalls (no
  frame inside the stall window), or ends, the source marks
  itself failed, clears its frame, and the panel falls back to
  auto-refreshing stills and SAYS so ("Snapshots — the camera's
  stream didn't answer..."). After the cooldown the panel may
  offer the stream again, so a recovered camera comes back on
  its own while someone is watching.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("animal_detector.hastream")

# A frame counts as "live" if one arrived within this window
# (the same freshness rule as app/liveview.py).
_FRESH_SECONDS = 10.0

_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"

#: Upper bound on the reader's unparsed byte buffer. One JPEG
#: frame from a home camera is far below this; anything larger
#: without a complete frame in it is dropped and resynchronised.
_MAX_BUFFER = 4 * 1024 * 1024

_CHUNK = 16384


class HaCameraStream:
    """Viewer-gated shared MJPEG source with a LiveView-shaped face.

    Duck-type compatible with app/liveview.LiveView for the panel:
    ``latest()`` -> (newest JPEG bytes, sequence) and ``ok()``.
    Plus the viewer gate: ``acquire()`` / ``release()``.

    ``opener`` maps the entity id to a response object with
    ``read(n) -> bytes`` and ``close()`` — in production that is
    HomeAssistantAPI.open_camera_stream (bound method passed by
    main.py); tests inject fakes, so no network is ever needed.
    ``clock`` is injectable for the same reason.
    """

    #: The panel reads this to label the live source in status().
    source_kind = "ha"

    def __init__(self, entity_id, opener, stall_seconds=20.0,
                 retry_after=30.0, clock=time.monotonic):
        self._entity = str(entity_id or "")
        self._opener = opener
        self._stall_seconds = float(stall_seconds)
        self._retry_after = float(retry_after)
        self._clock = clock
        self._cond = threading.Condition()
        self._frame: bytes | None = None
        self._seq = 0
        self._last_frame_at = 0.0  # monotonic (self._clock)
        self._viewers = 0
        self._failed = False
        self._failed_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._resp = None

    # -- viewer gate --------------------------------------------------

    def acquire(self) -> bool:
        """Register one viewer; start the upstream on the first.

        Returns False (and starts nothing) while a recent failure
        is still inside its cooldown — the caller (the panel's
        stream endpoint) then answers with the honest fallback
        instead of hammering a camera that just refused.
        """
        with self._cond:
            if self._failed and \
                    (self._clock() - self._failed_at) < self._retry_after:
                return False
            self._viewers += 1
            if self._thread is not None and self._thread.is_alive():
                return True
            self._thread = None  # a finished (failed/ended) reader
            self._failed = False
            self._stop.clear()
            self._thread = threading.Thread(
                target=self._run, name="ha-camera-stream", daemon=True)
            self._thread.start()
            return True

    def release(self) -> None:
        """Unregister one viewer; the last one stops the upstream."""
        thread = None
        with self._cond:
            if self._viewers > 0:
                self._viewers -= 1
            if self._viewers == 0 and self._thread is not None:
                self._stop.set()
                thread = self._thread
                self._thread = None
                resp, self._resp = self._resp, None
            else:
                resp = None
        if resp is not None:
            try:
                resp.close()
            except Exception:
                pass
        if thread is not None:
            thread.join(timeout=1.0)

    def stop(self) -> None:
        """Stop everything, whatever the viewer count (shutdown)."""
        with self._cond:
            self._viewers = 0
        # release() with viewers forced to 0 tears the thread down.
        self.release()

    def viewers(self) -> int:
        with self._cond:
            return self._viewers

    # -- reads (panel side) -------------------------------------------

    def latest(self) -> tuple[bytes | None, int]:
        with self._cond:
            return self._frame, self._seq

    def ok(self) -> bool:
        """True while frames are actually arriving (fresh window)."""
        with self._cond:
            return (
                self._frame is not None
                and not self._failed
                and (self._clock() - self._last_frame_at) <= _FRESH_SECONDS
            )

    def failed(self) -> bool:
        with self._cond:
            return self._failed

    def available(self) -> bool:
        """Should the panel offer the stream right now?

        True when streaming or not yet tried, and again once a
        failure's cooldown has passed (so the page re-offers the
        stream and a recovered camera returns). False while a
        fresh failure stands — the panel shows labelled stills.
        """
        with self._cond:
            if not self._failed:
                return True
            return (self._clock() - self._failed_at) >= self._retry_after

    # -- reader thread --------------------------------------------------

    def _mark_failed(self, reason: str) -> None:
        with self._cond:
            already = self._failed
            self._failed = True
            self._failed_at = self._clock()
            # A failed stream has no live frame: freeze-frame and
            # canvas callers must fall back to the newest snapshot,
            # never to a frame from a stream that has died.
            self._frame = None
            self._cond.notify_all()
        if not already:
            log.warning("live view through Home Assistant: %s", reason)

    def _run(self) -> None:
        resp = None
        try:
            resp = self._opener(self._entity)
        except Exception:
            # The reason may name the entity but never a credential
            # (the Supervisor token is a header, never in the URL).
            self._mark_failed("the camera's stream didn't answer")
            return
        with self._cond:
            if self._stop.is_set():
                try:
                    resp.close()
                except Exception:
                    pass
                return
            self._resp = resp
        buffer = bytearray()
        last_frame_clock = self._clock()
        try:
            while not self._stop.is_set():
                try:
                    chunk = resp.read(_CHUNK)
                except Exception:
                    if not self._stop.is_set():
                        self._mark_failed(
                            "the camera's stream stopped answering")
                    return
                if not chunk:
                    if not self._stop.is_set():
                        self._mark_failed("the camera's stream ended")
                    return
                buffer += chunk
                if len(buffer) > _MAX_BUFFER:
                    # Bounded buffers: keep only from the newest
                    # JPEG start marker; if there is none, drop all.
                    idx = buffer.rfind(_JPEG_SOI)
                    if idx < 0:
                        buffer.clear()
                    else:
                        del buffer[:idx]
                while True:
                    frame, rest = _extract_jpeg(bytes(buffer))
                    if frame is None:
                        break
                    buffer = bytearray(rest)
                    last_frame_clock = self._clock()
                    with self._cond:
                        self._frame = frame
                        self._seq += 1
                        self._last_frame_at = last_frame_clock
                        self._cond.notify_all()
                if (self._clock() - last_frame_clock) > self._stall_seconds:
                    self._mark_failed(
                        "the camera's stream stalled (no new picture)")
                    return
        finally:
            try:
                resp.close()
            except Exception:
                pass
            with self._cond:
                if self._resp is resp:
                    self._resp = None


def _extract_jpeg(buffer: bytes):
    """(jpeg_bytes, rest) for the first complete JPEG in buffer.

    Returns (None, buffer) when no complete frame is present yet.
    Anything before the start marker is stream framing (multipart
    headers/boundaries) and is discarded with the frame.
    """
    start = buffer.find(_JPEG_SOI)
    if start < 0:
        return None, buffer
    end = buffer.find(_JPEG_EOI, start + 2)
    if end < 0:
        return None, buffer
    return buffer[start:end + 2], buffer[end + 2:]
