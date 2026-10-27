"""Hear the room through the camera's microphone (v1.11.0).

Audio path — verified by research, not guessed (2026-10-25):

- Home Assistant's camera_proxy / camera_proxy_stream are MJPEG
  video only. There is no Home Assistant API that hands an add-on
  audio samples, and the Tapo integration exposes no audio-sample
  API either (its sound-detection option is a firmware threshold,
  not raw audio). So the add-on cannot hear anything through Home
  Assistant at all.
- RTSP-only (v1.11.0): the app uses ONLY the live stream URL
  (``live_stream_url``) — one shared ffmpeg RTSP session
  (app/rtsp_source.py) delivers detection frames, the panel live
  view, AND the audio. The audio rides the same RTSP stream as
  the picture: no second session, so the camera still has one
  stream slot free (the C200 allows two). The URL carries the
  Tapo camera-account login (a SEPARATE credential created in
  the Tapo app, Advanced Settings > Camera Account — not the
  TP-Link login), and the add-on holds no camera credentials of
  its own: the owner pastes the full RTSP URL into
  ``live_stream_url`` (password field, never logged or shown).
- ffmpeg must be in the image (Dockerfile installs it via apt).
- Honest caveat: whether the C200 counts one RTSP session as
  one stream slot is the design's assumption — a real handling
  has not been heard by this code yet, and if video 500s come
  back while the add-on runs, the RTSP session is the first
  suspect. That is the live test still to do.

Privacy: this module measures loudness and discards the samples.
It computes one RMS number per 0.5s window and throws the audio
away — nothing is recorded, stored, or sent anywhere. There is
no recording buffer, no file, no upload. The panel says so.
"""
from __future__ import annotations

import math
import struct
from collections import deque
from datetime import datetime, timezone

SAMPLE_RATE = 16000
# Near-silent floor (v1.12.50): a window counts as silent when
# RMS < 0.005, not only when RMS is exactly 0.0. The panel used
# to show RMS to 2 decimals, so a real 0.001-0.004 displayed as
# 0.00 yet reset the exact-zero silent counter forever, so a
# near-silent track never reached 60 silent windows and never
# flipped listening -> silent. 0.005 is 16x below the 0.08 spike
# threshold, so it can never create a handling spike by itself.
SILENT_RMS_FLOOR = 0.005
WINDOW_SECONDS = 0.5
WINDOW_SAMPLES = int(SAMPLE_RATE * WINDOW_SECONDS)
WINDOW_BYTES = WINDOW_SAMPLES * 4  # float32 mono


def rms_level(samples) -> float:
    """Root-mean-square loudness of float32 samples (0..~1).

    Accepts a sequence of floats or float32 little-endian bytes.
    Empty input is silence (0.0). Pure Python: 8000 samples per
    window is cheap, and it keeps this module free of numpy.
    """
    if isinstance(samples, (bytes, bytearray)):
        if not samples:
            return 0.0
        values = struct.unpack(f"<{len(samples) // 4}f", bytes(samples))
    else:
        values = samples
    total = 0.0
    count = 0
    for value in values:
        total += float(value) * float(value)
        count += 1
    if count == 0:
        return 0.0
    return math.sqrt(total / count)


def valid_rtsp_url(url) -> bool:
    """True for an empty (unset) URL or a usable rtsp:// URL.

    Only rtsp:// is supported: the camera's stream is RTSP, and
    an http/file path here would be a misconfiguration, not a
    source. The URL itself is never logged — validation only
    looks at its shape.
    """
    if url is None:
        return True
    text = str(url).strip()
    if text == "":
        return True
    if not text.startswith("rtsp://"):
        return False
    rest = text[len("rtsp://"):]
    if not rest or any(ch.isspace() for ch in text):
        return False
    return True


# Backwards-compatible name (the first draft of this module
# validated the audio URL separately; RTSP-only has one URL).
valid_audio_url = valid_rtsp_url


class LoudnessMeter:
    """RMS per 0.5s window, samples discarded, spikes queued.

    Feed raw float32-LE PCM bytes with ``_feed_bytes``; it
    measures each complete window, keeps the newest loudness in
    ``last_rms``, and queues windows at/above ``threshold`` as
    spikes (``poll()`` drains them). ``_pending_audio`` holds
    only the unfinished tail of the current window (under 0.5s),
    never a recording.
    """

    def __init__(self, threshold: float = 0.08):
        self.threshold = float(threshold)
        self.last_rms: float | None = None
        self.silent_windows: int = 0
        self.windows_total: int = 0
        self.last_spike_at: str | None = None
        self._pending_audio = bytearray()
        self._spikes: deque = deque(maxlen=200)

    def poll(self) -> list[dict]:
        """Loudness spikes since the last poll (drained)."""
        spikes = list(self._spikes)
        self._spikes.clear()
        return spikes

    def reset_silence(self) -> None:
        """Forget the current run of silent windows.

        The audio listener calls this when it switches to
        another audio track of the same stream: silence on the
        old track says nothing about the new one. The windows
        total, the last RMS and any queued spikes are kept.
        """
        self.silent_windows = 0

    def _feed_bytes(self, data: bytes) -> list[dict]:
        """Measure complete 0.5s windows in `data`; return spikes."""
        self._pending_audio.extend(data)
        spikes: list[dict] = []
        while len(self._pending_audio) >= WINDOW_BYTES:
            window = bytes(self._pending_audio[:WINDOW_BYTES])
            del self._pending_audio[:WINDOW_BYTES]
            rms = rms_level(window)
            self.last_rms = rms
            self.windows_total += 1
            self.silent_windows = (self.silent_windows + 1 if rms < SILENT_RMS_FLOOR else 0)
            if rms >= self.threshold:
                spike = {"at": datetime.now(timezone.utc), "rms": rms}
                self._spikes.append(spike)
                self.last_spike_at = spike["at"].isoformat()
                spikes.append(spike)
        return spikes
