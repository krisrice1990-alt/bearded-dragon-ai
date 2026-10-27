"""Audio-only RTSP listener, for HTTP-JPEG video mode.

Why a separate module: in direct_rtsp mode the shared RTSP source
(app/rtsp_source.py) demuxes one stream into video frames AND audio
PCM. In http_jpeg mode video comes from go2rtc JPEG polls
(app/http_jpeg_source.py), which carry no audio at all, so the
shared source is never built and the AI hears nothing — even
though the camera still serves an RTSP audio track on
``live_stream_url``.

This module opens that track and nothing else: one ffmpeg
process, audio-only, 16 kHz mono float32, fed to the existing
``LoudnessMeter`` (app/audio_listener.py). Samples are measured
per 0.5 s window and discarded — nothing is recorded, stored,
sent anywhere, or played back. The panel gets only plain state:
off / listening / no_audio / error, last RMS, last spike time,
last error. Video detection is untouched: this listener never
produces a frame, never gates presence, and a failure here never
breaks a scan cycle — audio is the bonus, video is the job.

CPU note (the legacy test PC, 2-core, no AVX): audio-only decode is one
ffmpeg thread, no video decode, no scaling. It runs only when
``audio_enabled`` is on; off means no process at all.

Which track (v1.12.62): a feed can carry more than one audio
track, and the first is not always the microphone — a silent
placeholder can sit in front of the real mic track, and the
old listener decoded track 0 forever and reported "silent"
while the sound was on the next track. Now a track that
produces nothing but near-silence for a full minute (and has
never produced anything louder) is abandoned for the next
track, up to track 3, then the listener settles back on
track 0 and stops hunting. A track that ever produces a
non-silent window is locked in and never abandoned.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import threading
import time

from audio_listener import SAMPLE_RATE, LoudnessMeter

log = logging.getLogger("animal_detector.rtsp_audio")

#: Substrings in ffmpeg stderr that mean the stream has no
#: audio track (same markers rtsp_source.py uses for its
#: video-only fallback).
_NO_AUDIO_MARKERS = ("matches no streams",
                     "failed to set value '0:a:0'")

#: Highest audio-track index the listener will try when the
#: track it is on proves silent (v1.12.62). Some feeds carry
#: more than one audio track and the first is not always the
#: microphone — a silent placeholder can sit in front of the
#: real mic track. Four tracks is generous for a camera feed.
MAX_AUDIO_STREAM_INDEX = 3

#: Consecutive near-silent windows (0.5s each, so 120 = 60s)
#: on one track before the listener tries the next track.
#: Twice the 60 windows that flip the status to "silent", so
#: a track is only abandoned once it is proven silent, never
#: on a quiet minute in a genuinely quiet room — and a track
#: that ever produces a non-silent window is kept for good.
HUNT_AFTER_SILENT_WINDOWS = 120


def build_audio_cmd(input_url: str,
                    sample_rate: int = SAMPLE_RATE,
                    stream_index: int = 0) -> list[str]:
    """ffmpeg command: audio-only, PCM float32 on stdout.

    ``-vn`` + ``-map 0:a:N`` means no video decode at all.
    ``-threads 1`` keeps it to one CPU thread on a 2-core box.
    ``-rtsp_transport tcp`` is added only for rtsp:// inputs,
    so a local file input (tests) takes the same path.
    """
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
           "-threads", "1"]
    if str(input_url).startswith("rtsp://"):
        cmd += ["-rtsp_transport", "tcp"]
    cmd += ["-i", str(input_url),
            "-map", f"0:a:{int(stream_index)}",
            "-vn",
            "-ac", "1",
            "-ar", str(sample_rate),
            "-f", "f32le",
            "-acodec", "pcm_f32le",
            "pipe:1"]
    return cmd


def _safe_error(text: str, url: str) -> str:
    """An error string that can never contain the stream URL."""
    if url and url in text:
        text = text.replace(url, "[stream url]")
    return text.strip() or "unknown error"


class RtspAudioSource:
    """Audio-only RTSP listener: loudness spikes, nothing else.

    Interface mirrors the audio half of RtspSource so the
    Worker can poll either source the same way:
    ``poll_audio()`` -> [{"at": datetime, "rms": float}],
    ``audio_status``, ``last_rms``, ``last_spike_at``,
    ``last_error``, ``start()`` / ``stop()``.

    ``_spawn`` is a test hook: callable(cmd) -> proc-like with
    ``stdout`` / ``stderr`` / ``poll()`` / ``kill()`` / ``wait()``.
    Production spawns ffmpeg directly.
    """

    def __init__(self, url: str, threshold: float = 0.08,
                 audio_enabled: bool = True,
                 sample_rate: int = SAMPLE_RATE,
                 clock=None, _spawn=None,
                 reconnect_delay_s: float = 5.0,
                 hunt_after_silent_windows: int =
                 HUNT_AFTER_SILENT_WINDOWS):
        self._url = str(url or "").strip()
        self._threshold = float(threshold)
        self.audio_enabled = bool(audio_enabled)
        self._sample_rate = int(sample_rate)
        self._clock = clock or time.monotonic
        self._spawn = _spawn
        self._reconnect_delay_s = float(reconnect_delay_s)
        self._hunt_after = max(1, int(hunt_after_silent_windows))
        self.audio_status = "off" if not self.audio_enabled else "no_audio"
        self.last_error: str | None = None
        self._meter = LoudnessMeter(self._threshold)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc = None
        self._last_audio_at = 0.0
        self._no_track = False
        self.reconnects = 0
        # Audio-track hunt (v1.12.62): which of the stream's
        # audio tracks is being decoded, and whether it has
        # proven itself by producing a non-silent window. A
        # track that has only ever produced near-silence is
        # abandoned for the next one (see _run); a proven
        # track is never abandoned.
        self.audio_stream_index = 0
        self.audio_stream_locked = False
        self._hunt_exhausted = False
        # Meter windows total at the moment the current track
        # was spawned: (windows since then) vs the consecutive
        # silent count tells whether THIS track ever produced
        # a non-silent window (see the lock check in _run).
        self._windows_at_track_start = 0

    @property
    def last_rms(self):
        return self._meter.last_rms

    @property
    def last_spike_at(self):
        return self._meter.last_spike_at

    @property
    def audio_windows(self):
        return int(getattr(self._meter, "windows_total", 0))

    @property
    def ffmpeg_alive(self):
        proc = self._proc
        if proc is None:
            return False
        try:
            return proc.poll() is None
        except Exception:
            return False

    def poll_audio(self) -> list[dict]:
        """Loudness spikes since the last poll (drained)."""
        if not self.audio_enabled:
            return []
        return self._meter.poll()

    def start(self) -> bool:
        """Start the audio listener in a daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            return True
        if not self.audio_enabled:
            self.audio_status = "off"
            return False
        if not self._url:
            self.audio_status = "error"
            self.last_error = (
                "no live stream URL set — paste the camera's RTSP "
                "URL in Settings (Camera & scanning)")
            return False
        if self._spawn is None and shutil.which("ffmpeg") is None:
            self.audio_status = "error"
            self.last_error = (
                "ffmpeg is not installed in the add-on image, so "
                "the RTSP audio stream cannot be read")
            return False
        self._stop.clear()
        self._no_track = False
        self.audio_stream_index = 0
        self.audio_stream_locked = False
        self._hunt_exhausted = False
        self.audio_status = "no_audio"
        self._thread = threading.Thread(
            target=self._run, name="rtsp-audio-only", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop the listener and release ffmpeg."""
        self._stop.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3.0)
        self._thread = None
        self._proc = None
        self.audio_status = "off"

    # -- internals ----------------------------------------------------

    def _spawn_proc(self):
        self._windows_at_track_start = self._meter.windows_total
        cmd = build_audio_cmd(self._url, sample_rate=self._sample_rate,
                              stream_index=self.audio_stream_index)
        if self._spawn is not None:
            return self._spawn(cmd)
        return subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL, bufsize=0)

    def _kill_proc(self, proc) -> None:
        if proc is None:
            return
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        if self._proc is proc:
            self._proc = None

    def _audio_reader(self, proc) -> None:
        try:
            while not self._stop.is_set():
                try:
                    chunk = proc.stdout.read(8192)
                except Exception:
                    return
                if not chunk:
                    return  # EOF: ffmpeg exited
                self._last_audio_at = self._clock()
                self._meter._feed_bytes(chunk)
                # First chunk proves a track exists: no_audio ->
                # listening on any chunk, even silence.
                # After that, only a NON-silent window may
                # bring "silent" back to "listening";
                # silent chunks must not re-claim it.
                if self.audio_status == "no_audio":
                    self.audio_status = "listening"
                elif (self.audio_status == "silent"
                        and self._meter.silent_windows == 0):
                    self.audio_status = "listening"
        finally:
            pass

    def _stderr_drain(self, proc, lines: list) -> None:
        try:
            while not self._stop.is_set():
                line = proc.stderr.readline()
                if not line:
                    return
                try:
                    text = line.decode("utf-8", "replace").strip()
                except Exception:
                    text = ""
                if text:
                    lines.append(text)
                    del lines[:-20]
        except Exception:
            return

    def _run(self) -> None:
        first = True
        while not self._stop.is_set():
            if not first:
                self.reconnects += 1
            first = False
            try:
                proc = self._spawn_proc()
            except Exception as exc:
                self.audio_status = "error"
                self.last_error = _safe_error(str(exc), self._url)
                return
            self._proc = proc
            stderr_lines: list = []
            threads: list = []
            hunt_switch = False
            try:
                reader = threading.Thread(
                    target=self._audio_reader, args=(proc,),
                    name="rtsp-audio-reader", daemon=True)
                reader.start()
                threads.append(reader)
                if getattr(proc, "stderr", None) is not None:
                    err_thread = threading.Thread(
                        target=self._stderr_drain,
                        args=(proc, stderr_lines),
                        name="rtsp-audio-stderr", daemon=True)
                    err_thread.start()
                    threads.append(err_thread)
                while not self._stop.is_set():
                    alive = proc.poll() is None
                    if not alive:
                        break
                    if (self._last_audio_at
                            and (self._clock() - self._last_audio_at) > 30.0
                            and self.audio_status in ("listening", "silent")):
                        self.audio_status = "no_audio"
                    if (self.audio_status == "listening"
                            and self._meter.silent_windows >= 60):
                        self.audio_status = "silent"
                        log.warning("rtsp audio silent: 30s of near-silent RMS (< 0.005) while chunks keep arriving (proc alive, reconnects=%s, no_track=%s, last_error=%s)", self.reconnects, self._no_track, self.last_error)
                    # Track proof (v1.12.62): a track that has
                    # produced even one non-silent window is the
                    # microphone — lock it in and never hunt
                    # away from it. Windows on this track vs
                    # the consecutive-silent count: if any
                    # window since this track spawned was
                    # non-silent, the counts differ. (The
                    # silent count alone cannot say this — a
                    # track switch resets it to 0 with no loud
                    # window involved.)
                    if (not self.audio_stream_locked
                            and (self._meter.windows_total
                                 - self._windows_at_track_start)
                            > self._meter.silent_windows):
                        self.audio_stream_locked = True
                    # Track hunt (v1.12.62): this track has
                    # produced nothing but near-silence for a
                    # full hunt window and never anything
                    # louder — on a multi-track feed the real
                    # microphone may be another track. Kill the
                    # process and respawn on the next track;
                    # after the last track, settle back on the
                    # first one and stop hunting.
                    if (not self.audio_stream_locked
                            and not self._hunt_exhausted
                            and self._meter.silent_windows
                            >= self._hunt_after):
                        if (self.audio_stream_index
                                < MAX_AUDIO_STREAM_INDEX):
                            self.audio_stream_index += 1
                        else:
                            self.audio_stream_index = 0
                            self._hunt_exhausted = True
                        log.warning(
                            "rtsp audio: track silent for %s "
                            "windows; moving to audio track %s "
                            "(reconnects=%s)",
                            self._meter.silent_windows,
                            self.audio_stream_index,
                            self.reconnects)
                        self._meter.reset_silence()
                        hunt_switch = True
                        break
                    self._stop.wait(0.5)
            finally:
                self._kill_proc(proc)
                for thread in threads:
                    thread.join(timeout=1.0)
            if self._stop.is_set():
                break
            if hunt_switch:
                # Our own kill for a track switch, not a
                # stream failure: the killed ffmpeg's stderr
                # says nothing about tracks, so skip the
                # marker verdict and respawn on the new track
                # after the usual short delay.
                if self._stop.wait(self._reconnect_delay_s):
                    break
                continue
            err_text = " ".join(stderr_lines[-3:]).lower()
            if any(mark in err_text for mark in _NO_AUDIO_MARKERS):
                if self.audio_stream_index > 0:
                    # The track the hunt moved to does not
                    # exist. Fall back to the first track and
                    # stop hunting — whether THAT track exists
                    # is decided by the next cycle, by the same
                    # verdict as before the hunt existed.
                    log.warning(
                        "rtsp audio: no audio track %s in the "
                        "stream; back to track 0",
                        self.audio_stream_index)
                    self.audio_stream_index = 0
                    self._hunt_exhausted = True
                    self._meter.reset_silence()
                    if self._stop.wait(self._reconnect_delay_s):
                        break
                    continue
                # Stream has no audio track: report it plainly
                # and stop — video (HTTP-JPEG) keeps working,
                # and respawning forever would not create audio.
                self._no_track = True
                self.audio_status = "no_audio"
                self.last_error = (
                    "camera stream has no audio track — "
                    "video only, handling noises cannot be heard")
                return
            # Transient exit: reconnect after a delay, unless
            # the listener was stopped while waiting.
            if self._stop.wait(self._reconnect_delay_s):
                break
