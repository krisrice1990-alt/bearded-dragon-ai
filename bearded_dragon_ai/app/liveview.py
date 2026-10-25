"""View-only RTSP live view for the sidebar panel.

Owner decision (2026-10-24): true live video on the panel, via a
user-supplied RTSP URL. The URL — camera credentials included —
lives in the add-on as ONE masked option (``live_stream_url``).
This module is the only place it is used, and only to decode frames
for the panel's MJPEG stream (app/webui.py, GET /live.mjpg).

Hard rules:

- View-only. Detection never touches this module or the stream —
  detection keeps running on the frames fetched through Home
  Assistant's authenticated camera proxy in main.py. Nothing here
  is imported by the detection path.
- The URL is a credential. It is never logged and never appears in
  any string this module exposes; log lines say "live view" only.
- Latest frame only. The grabber thread keeps the newest encoded
  frame and drops intermediates — this is a view, not a recorder.
- cv2 is imported lazily, inside the production factory/encoder,
  so importing this module never fails when OpenCV is absent
  (armv7 images ship without it: there is no wheel). Without cv2
  the thread logs one clear error and exits; ok() stays False and
  the panel falls back to the latest-frame view.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("animal_detector.liveview")

# A frame counts as "live" if one arrived within this window.
_FRESH_SECONDS = 10.0


def _cv2_capture_factory(url):
    """Production capture factory: opens the RTSP stream with cv2.

    The import is deliberately inside the factory so that merely
    importing this module (or constructing LiveView) never requires
    OpenCV to be installed.
    """
    import cv2

    return cv2.VideoCapture(url)


def _cv2_encoder(max_width: int):
    """Production encoder factory: frame -> JPEG bytes via cv2.

    Resizes to max_width when the frame is wider (aspect preserved)
    and encodes at JPEG quality 72. Returns None when encoding
    fails. cv2 is imported inside the closure, on first use.
    """

    def encode(frame):
        import cv2

        height, width = frame.shape[:2]
        if max_width and width > max_width:
            new_height = max(1, round(height * max_width / width))
            frame = cv2.resize(frame, (max_width, new_height))
        ok, buf = cv2.imencode(
            ".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 72])
        if not ok:
            return None
        return buf.tobytes()

    return encode


class LiveView:
    """Background RTSP frame grabber: newest JPEG frame + sequence.

    ``capture_factory`` maps the stream URL to a capture object with
    ``read() -> (ok, frame)`` and ``release()`` (cv2.VideoCapture in
    production). ``encoder`` maps a frame to JPEG bytes (or None).
    Both are injectable so tests never need OpenCV or a camera.
    """

    def __init__(self, url, capture_factory=None, encoder=None,
                 max_width=960, backoff_steps=(2.0, 5.0, 10.0)):
        # The URL is a credential: stored for the factory only,
        # never logged, never repr'd.
        self._url = url
        self._capture_factory = capture_factory or _cv2_capture_factory
        self._encoder = (
            encoder if encoder is not None else _cv2_encoder(int(max_width)))
        steps = tuple(float(s) for s in backoff_steps if float(s) > 0)
        self._backoff = steps or (10.0,)
        self._cond = threading.Condition()
        self._frame: bytes | None = None
        self._seq = 0
        self._last_frame_at = 0.0  # monotonic clock
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # -- lifecycle ----------------------------------------------------

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="liveview", daemon=True)
        self._thread.start()
        log.info("live view started")

    def stop(self) -> None:
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
        self._thread = None

    # -- reads (panel side) -------------------------------------------

    def latest(self) -> tuple[bytes | None, int]:
        """(newest JPEG bytes, sequence number); (None, 0) until the
        first frame arrives. The sequence grows with every frame, so
        streamers can poll it to notice new frames."""
        with self._cond:
            return self._frame, self._seq

    def ok(self) -> bool:
        """True while frames are actually arriving (one within the
        freshness window). False before the first frame, after the
        stream dies, and when OpenCV is unavailable."""
        with self._cond:
            return (
                self._frame is not None
                and (time.monotonic() - self._last_frame_at) <= _FRESH_SECONDS
            )

    # -- grabber thread -------------------------------------------------

    def _run(self) -> None:
        attempt = 0
        while not self._stop.is_set():
            capture = None
            try:
                capture = self._capture_factory(self._url)
            except ImportError:
                # No OpenCV in this image (e.g. armv7): one clear
                # line, then the thread exits — the app runs on and
                # the panel keeps its latest-frame view.
                log.error(
                    "live view unavailable: opencv is not installed "
                    "in this image")
                return
            except Exception:
                log.warning(
                    "live view: could not open the stream; will retry")
            if capture is not None:
                attempt = 0
                try:
                    while not self._stop.is_set():
                        read_ok, frame = capture.read()
                        if not read_ok or frame is None:
                            break
                        try:
                            jpeg = self._encoder(frame)
                        except ImportError:
                            log.error(
                                "live view unavailable: opencv is not "
                                "installed in this image")
                            return
                        if jpeg:
                            with self._cond:
                                self._frame = jpeg
                                self._seq += 1
                                self._last_frame_at = time.monotonic()
                                self._cond.notify_all()
                            attempt = 0
                except Exception:
                    log.warning(
                        "live view: stream read failed; will reconnect")
                finally:
                    try:
                        capture.release()
                    except Exception:
                        pass
            if self._stop.is_set():
                break
            delay = self._backoff[min(attempt, len(self._backoff) - 1)]
            attempt += 1
            if self._stop.wait(delay):
                break
