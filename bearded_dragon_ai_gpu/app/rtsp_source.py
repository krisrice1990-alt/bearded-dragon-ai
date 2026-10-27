"""One shared RTSP session for everything (v1.11.0, RTSP-only).

The owner picked "everything from the stream URL": the app uses
ONLY ``live_stream_url`` for detection frames, the panel live
view, AND the audio (app/audio_listener.py measures the loudness
of the same stream's audio track). There is no Home Assistant
camera_proxy / MJPEG fallback any more — a silent fallback
would hide a broken stream — and no second session: one ffmpeg
process opens the camera's RTSP stream once and demuxes it
into video frames (MJPEG on stdout) and audio (PCM on a second
pipe), so the camera pays exactly one of its two stream slots
and the other stays free for the Tapo app / dashboard.

Video: 2 fps, scaled to 640 wide — detection downscales to
``analysis_width`` (192) anyway, and the panel hero is fine at
640. Audio: 16 kHz mono float32, measured per 0.5s window by
LoudnessMeter and discarded (see audio_listener.py).

Failure is honest and retried with backoff: the source reports
its status ("connecting" / "listening" / "error") and last
error in plain words, the worker counts a missing frame as a
camera failure exactly as before, and a blank URL means no
source at all — the panel says so and detection waits.

If the camera's stream has NO audio track, ffmpeg's audio
output fails the whole command; the source then retries
video-only (audio_status "no_audio") instead of dying — video
is the job, audio is the bonus.

Old hardware (v1.11.0, toggle v1.12.4): the owner's HA
box is a 2-core Core 2 Duo with no AVX and an AMD R7 240 GPU
whose VA-API H.264 decode works on the host — but the
container cannot see it (no /dev/dri), so every restart
wasted 10–20s on a VA-API attempt that could never work
before falling back to CPU. The ``use_vaapi`` option
(default OFF) decides: OFF means CPU decode only, the
probe is skipped entirely and no device is ever created;
ON means the old behaviour (probe once, VA-API first,
CPU on failure) for hosts whose container CAN see the GPU
(/dev/dri/renderD128). Either way the decode runs on one
thread (-threads 1): 2 fps at 640 wide needs no more.
"""
from __future__ import annotations

#: VA-API render node inside the container (the GPU build's
#: config.yaml maps the host's /dev/dri through; the CPU build
#: declares no device, so no node is visible there). No node,
#: no hardware decode. This is a legacy fallback name only:
#: the probe below enumerates renderD* nodes and never assumes
#: renderD128 is the only (or the right) node.
VAAPI_RENDER_NODE = "/dev/dri/renderD128"

#: Codecs the R7 240-class VA-API path is allowed to decode.
#: H.264 only: the host card has no H.265/HEVC hardware
#: decode, so anything else must stay on CPU decode.
VAAPI_SUPPORTED_CODECS = frozenset({"h264"})

#: Substrings (lowercase) in ffmpeg's stderr that mean the
#: VA-API attempt itself failed, rather than the stream.
_VAAPI_ERROR_MARKERS = ("vaapi", "hwaccel", "/dev/dri", "render node")


def find_render_nodes(dri_dir: str = "/dev/dri") -> list[str]:
    """All render nodes in a DRI directory, in stable order.

    Returns e.g. ["/dev/dri/renderD128", "/dev/dri/renderD129"].
    card* entries are diagnostics only and are not returned.
    A missing directory is not an error: it means no GPU is
    visible to this container, which is the normal CPU-build
    case. Never raises for a missing/unreadable directory.
    """
    try:
        names = os.listdir(dri_dir)
    except Exception:
        return []

    def _num(name: str) -> int:
        try:
            return int(name[len("renderD"):])
        except Exception:
            return 1 << 30

    nodes = [n for n in names if n.startswith("renderD")
             and n[len("renderD"):].isdigit()]
    nodes.sort(key=_num)
    return [os.path.join(dri_dir, n) for n in nodes]


def _vainfo_driver_and_h264(vainfo: str, render_node: str):
    """Parse vainfo output, or (None, None) when unavailable.

    Returns (driver_name_or_None, h264_capable_or_None).
    h264_capable is True only when vainfo lists an H.264
    decode profile; False when vainfo ran but lists none;
    None when vainfo is absent/unusable (capability is then
    *unknown*, not proven false — the ffmpeg attempt, with
    its once-only CPU fallback, remains the arbiter).
    """
    try:
        proc = subprocess.run(
            [vainfo, "--display", "drm", "--device", render_node],
            capture_output=True, text=True, timeout=10)
    except Exception:
        return None, None
    text = proc.stdout + proc.stderr
    driver = None
    for line in text.splitlines():
        low = line.lower()
        if "libva driver" in low or "driver version" in low:
            # e.g. "libva info: VA-API version 1.14.0" is not
            # the driver; the driver line names radeonsi etc.
            if "radeonsi" in low:
                driver = "radeonsi"
            elif "i965" in low or "iHD" in line:
                driver = line.strip()
            break
    if "VAProfileH264" in text:
        return driver, True
    if "VAProfile" in text:
        return driver, False
    return driver, None


def vaapi_probe(dri_dir: str = "/dev/dri", ffmpeg: str = "ffmpeg",
                vainfo: str = "vainfo"):
    """Probe VA-API capability once. Returns a dict or None.

    The dict is {"node", "driver", "h264_capable"} where
    h264_capable may be None (unknown, vainfo absent). None
    means "no usable VA-API path found": no render node, or
    ffmpeg has no vaapi hwaccel, or vainfo proves no H.264
    profile. This never raises and never logs a URL.
    """
    nodes = find_render_nodes(dri_dir)
    if not nodes:
        return None
    node = nodes[0]
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-hwaccels"],
            capture_output=True, text=True, timeout=10)
    except Exception:
        return None
    if "vaapi" not in (proc.stdout + proc.stderr).lower():
        return None
    driver, h264 = _vainfo_driver_and_h264(vainfo, node)
    if h264 is False:
        return None
    return {"node": node, "driver": driver, "h264_capable": h264}


def vaapi_available(render_node: str = VAAPI_RENDER_NODE,
                    ffmpeg: str = "ffmpeg") -> bool:
    """True when the VA-API render node exists and this ffmpeg
    can use it. Cheap and silent: no node, no subprocess.
    Kept for backward compatibility: callers that pass an
    explicit node keep the old check. New code should prefer
    vaapi_probe(), which enumerates nodes and (when vainfo
    is present) checks the H.264 profile."""
    if not os.path.exists(render_node):
        return False
    try:
        proc = subprocess.run(
            [ffmpeg, "-hide_banner", "-hwaccels"],
            capture_output=True, text=True, timeout=10)
    except Exception:
        return False
    return "vaapi" in (proc.stdout + proc.stderr).lower()


def probe_stream_codec(url: str, ffprobe: str = "ffprobe",
                       timeout: float = 5.0):
    """The video codec of a stream, or None when unknown.

    Uses ffprobe on the first video stream only. Any failure
    (no binary, unreachable URL, timeout, unparsable output)
    returns None — unknown must never break the feed, and
    the caller decides whether unknown means "attempt VA-API
    with fallback" (this code's choice) or CPU. The URL is a
    credential: it is passed to ffprobe only, never logged
    and never included in any returned value or error.
    """
    if not url:
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name",
             "-of", "default=noprint_wrappers=1:nokey=1", str(url)],
            capture_output=True, text=True, timeout=timeout)
    except Exception:
        return None
    codec = (proc.stdout or "").strip().splitlines()
    if not codec or not codec[0].strip():
        return None
    return codec[0].strip().lower()


import logging
import os
import shutil
import subprocess
import threading
import time

from audio_listener import SAMPLE_RATE, LoudnessMeter

log = logging.getLogger("animal_detector.rtsp")

_FRESH_SECONDS = 10.0
_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"
_MAX_BUFFER = 4 * 1024 * 1024
_CHUNK = 65536
_AUDIO_CHUNK = 4096
# No frame at all for this long after a frame had arrived: stalled.
STALL_SECONDS = 20.0
# No frame at all this long after starting: the stream is not
# delivering, reconnect.
CONNECT_TIMEOUT_S = 30.0


def build_rtsp_cmd(input_url: str, audio_fd: int | None,
                   sample_rate: int = SAMPLE_RATE,
                   max_width: int = 640,
                   hwaccel: bool = False,
                   hwaccel_device: str | None = None) -> list[str]:
    """ffmpeg command: one input, video MJPEG on stdout + audio PCM.

    ``audio_fd`` is the write end of the audio pipe (as seen by
    the child — pass_fds preserves its number); None means
    video-only. ``-rtsp_transport tcp`` is added only for rtsp://
    inputs, so a local file input (tests) takes the same path
    without it. ``-threads 1``: the decode is 2 fps at 640 wide
    and the host has 2 cores — one decode thread is enough and
    leaves the other core for detection + HA. ``hwaccel`` uses
    VA-API decode (scale on the GPU, download for the MJPEG
    encode); the audio track is decoded on the CPU either way.
    """
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error",
           "-threads", "1"]
    if hwaccel:
        cmd += ["-hwaccel", "vaapi",
                "-hwaccel_output_format", "vaapi"]
        if hwaccel_device:
            # Pin ffmpeg to the enumerated render node, not
            # to whatever default device it would pick.
            cmd += ["-hwaccel_device", str(hwaccel_device)]
    if str(input_url).startswith("rtsp://"):
        cmd += ["-rtsp_transport", "tcp"]
    cmd += ["-i", str(input_url)]
    if hwaccel:
        video_filter = (f"scale_vaapi=w={int(max_width)}:h=-1,"
                        "hwdownload,format=nv12,fps=2")
    else:
        video_filter = f"fps=2,scale={int(max_width)}:-1"
    cmd += [
        "-map", "0:v:0",
        "-vf", video_filter,
        "-f", "image2pipe",
        "-vcodec", "mjpeg",
        "-q:v", "5",
        "pipe:1",
    ]
    if audio_fd is not None:
        cmd += [
            "-map", "0:a:0",
            "-vn",
            "-ac", "1",
            "-ar", str(sample_rate),
            "-f", "f32le",
            "-acodec", "pcm_f32le",
            f"pipe:{int(audio_fd)}",
        ]
    return cmd


def _extract_jpeg(buffer: bytes):
    """(jpeg_bytes, rest) for the first complete JPEG in buffer.

    Returns (None, buffer) when no complete frame is present yet.
    Anything before the start marker is stream framing and is
    discarded with the frame.
    """
    start = buffer.find(_JPEG_SOI)
    if start < 0:
        return None, buffer
    end = buffer.find(_JPEG_EOI, start + 2)
    if end < 0:
        return None, buffer
    return buffer[start:end + 2], buffer[end + 2:]


def _safe_error(text: str, url: str) -> str:
    """An error string that can never contain the stream URL."""
    if url and url in text:
        text = text.replace(url, "[stream url]")
    return text.strip() or "unknown error"


def rtsp_host(url: str) -> str:
    """The host of an RTSP URL, for display only — never the
    full URL, never credentials. "" when there is no URL.
    The panel, reports and diagnostics show this host, so the
    owner can tell which camera the stream is while the
    credential in the URL stays out of every display."""
    text = str(url or "").strip()
    if not text:
        return ""
    try:
        from urllib.parse import urlparse

        return urlparse(text).hostname or ""
    except Exception:
        return ""


class RtspSource:
    """Shared RTSP source: latest JPEG frame + audio loudness spikes.

    ``latest()`` -> (newest JPEG bytes, sequence) and ``ok()``
    match the panel's live-source face (app/liveview.py's old
    one); ``acquire()`` / ``release()`` are no-ops — this source
    is always on for detection, never viewer-gated. ``poll_audio()``
    drains loudness spikes since the last poll (same shape as the
    old audio listener: [{"at": datetime, "rms": float}]).

    ``_spawn`` is a test hook: callable(cmd, audio_write_fd) ->
    proc-like with ``stdout`` / ``poll()`` / ``kill()`` /
    ``wait()`` and optional ``stderr`` / ``audio_stdout``. The
    production path spawns ffmpeg directly.
    """

    #: The panel reads this to label the live source in status().
    source_kind = "rtsp"

    def __init__(self, url: str, threshold: float = 0.08,
                 audio_enabled: bool = True,
                 sample_rate: int = SAMPLE_RATE,
                 max_width: int = 640, clock=None, _spawn=None,
                 reconnect_delay_s: float = 5.0,
                 vaapi: bool | None = None,
                 dri_dir: str = "/dev/dri",
                 gpu_check: dict | None = None,
                 decode_mode: str | None = None,
                 stream_codec: str | None = None,
                 codec_probe=None):
        # The URL is a credential: stored for ffmpeg only, never
        # logged, never repr'd, never in an error string.
        self._url = str(url or "").strip()
        self._threshold = float(threshold)
        self.audio_enabled = bool(audio_enabled)
        self._sample_rate = int(sample_rate)
        self._max_width = int(max_width)
        # VA-API decode (v1.12.4 toggle, GPU-variant
        # enumeration + codec gate): vaapi=False means CPU
        # only — no probe of any kind runs, no device is
        # ever created. vaapi=True forces VA-API (tests).
        # vaapi=None (toggle ON) probes once here: enumerate
        # renderD* nodes, check ffmpeg VA-API support, and
        # (when vainfo is present) the H.264 profile; a
        # legacy renderD128 check is kept as a fallback so
        # a node that enumeration somehow missed is not
        # silently ignored. A failed VA-API attempt falls
        # back to CPU once in _run. The codec gate below
        # runs only when VA-API was selected: a known
        # non-H.264 codec (e.g. hevc/h265) disables VA-API
        # deliberately — that is not a failure, so
        # vaapi_fallback stays False and codec_gate_cpu
        # records the reason. An unknown codec (probe
        # failed/absent) keeps the VA-API attempt, because
        # the once-only fallback still protects the feed.
        self.render_node: str | None = None
        self.vaapi_driver: str | None = None
        self.stream_codec: str | None = None
        self.codec_gate_cpu = False
        self.vaapi_probe_reason: str | None = None
        # Automatic startup check (app/gpu_check.py, run by
        # main at startup and passed in here): when it says
        # no GPU, that is final — no legacy renderD128
        # attempt, no wasted VA-API spawn, no loop. When no
        # check was passed (old callers/tests), the previous
        # probe behaviour is kept unchanged.
        self.gpu_check: dict | None = gpu_check
        # Decode switch (v1.12.16): decode_mode wins over the
        # legacy vaapi bool. auto = gpu_check decides, no
        # attempt when it says no GPU. off = CPU only, probes
        # skipped, check reported not acted on. on = force
        # VA-API, fall back once on failure. None = legacy
        # vaapi behaviour, for old callers/tests.
        if decode_mode is not None:
            self.decode_mode = str(decode_mode).strip().lower()
            if self.decode_mode == "off":
                self._use_vaapi = False
            elif self.decode_mode == "on":
                if gpu_check is not None and gpu_check.get("usable"):
                    self._use_vaapi = True
                    self.render_node = gpu_check.get("node")
                    self.vaapi_driver = gpu_check.get("driver")
                else:
                    self._use_vaapi = True
                    nodes = find_render_nodes(dri_dir)
                    self.render_node = nodes[0] if nodes else VAAPI_RENDER_NODE
            elif self.decode_mode == "auto":
                if gpu_check is not None:
                    if gpu_check.get("usable"):
                        self._use_vaapi = True
                        self.render_node = gpu_check.get("node")
                        self.vaapi_driver = gpu_check.get("driver")
                    else:
                        self._use_vaapi = False
                        self.vaapi_probe_reason = (
                            gpu_check.get("message")
                            or "no VA-API render node found")
                else:
                    probe = vaapi_probe(dri_dir)
                    if probe is not None:
                        self._use_vaapi = True
                        self.render_node = probe["node"]
                        self.vaapi_driver = probe["driver"]
                    elif vaapi_available():
                        self._use_vaapi = True
                        self.render_node = VAAPI_RENDER_NODE
                    else:
                        self._use_vaapi = False
                        self.vaapi_probe_reason = "no VA-API render node found"
            else:
                self.decode_mode = "auto"
                self._use_vaapi = False
        elif vaapi is False:
            self.decode_mode = "off"
            self._use_vaapi = False
        elif vaapi is True:
            self.decode_mode = "on"
            self._use_vaapi = True
            nodes = find_render_nodes(dri_dir)
            self.render_node = nodes[0] if nodes else VAAPI_RENDER_NODE
        elif gpu_check is not None:
            self.decode_mode = "auto"
            if gpu_check.get("usable"):
                self._use_vaapi = True
                self.render_node = gpu_check.get("node")
                self.vaapi_driver = gpu_check.get("driver")
            else:
                self._use_vaapi = False
                self.vaapi_probe_reason = (
                    gpu_check.get("message")
                    or "no VA-API render node found")
        else:
            self.decode_mode = "auto"
            probe = vaapi_probe(dri_dir)
            if probe is not None:
                self._use_vaapi = True
                self.render_node = probe["node"]
                self.vaapi_driver = probe["driver"]
            elif vaapi_available():
                # Legacy fallback (renderD128 only).
                self._use_vaapi = True
                self.render_node = VAAPI_RENDER_NODE
            else:
                self._use_vaapi = False
                self.vaapi_probe_reason = "no VA-API render node found"
        if self._use_vaapi:
            codec = None
            if stream_codec is not None:
                codec = str(stream_codec).strip().lower() or None
            elif codec_probe is not None:
                try:
                    got = codec_probe(self._url)
                    codec = (str(got).strip().lower()
                             if got else None)
                except Exception:
                    codec = None
            self.stream_codec = codec
            if codec is not None and codec not in VAAPI_SUPPORTED_CODECS:
                self._use_vaapi = False
                self.codec_gate_cpu = True
                log.warning(
                    "Stream codec %s is not H.264 — using CPU "
                    "decode (this GPU has no hardware decode "
                    "for that codec)", codec)
            elif self._use_vaapi:
                log.info(
                    "Video decode: VA-API (GPU) on %s driver=%s "
                    "codec=%s",
                    self.render_node, self.vaapi_driver,
                    self.stream_codec or "unknown")
        self.vaapi_fallback = False
        self._clock = clock or time.monotonic
        self._spawn = _spawn
        self._reconnect_delay_s = float(reconnect_delay_s)
        self.status = "off"
        self.audio_status = "off" if not self.audio_enabled else "no_audio"
        self.last_error: str | None = None
        self._meter = LoudnessMeter(self._threshold)
        self._cond = threading.Condition()
        self._frame: bytes | None = None
        self._seq = 0
        self._last_frame_at = 0.0  # monotonic (self._clock)
        self._last_audio_at = 0.0
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._proc = None
        self._audio_file = None
        self._audio_available: bool | None = None  # None = unknown yet
        self._consec_failures = 0
        # Reconnects (v1.12.0, review's RTSP checklist): how many
        # times the supervisor respawned ffmpeg after the first
        # start — tracked here, surfaced in diagnostics. A
        # reconnect is a respawn, not a failure count: the
        # stream can reconnect and still be healthy.
        self.reconnects = 0

    # -- properties ----------------------------------------------------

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

    @property
    def hwaccel(self) -> str:
        """Which decode is in use: "vaapi" (GPU) or "cpu"."""
        return "vaapi" if self._use_vaapi else "cpu"

    @property
    def gpu_message(self) -> str:
        """Plain-word GPU line for panel/diagnostics.

        Falls back to the startup check's message, so a
        GPU build with no GPU visible says so in words,
        instead of a bare "CPU".
        """
        try:
            from decode_switch import decode_message as _dm
            return _dm(
                getattr(self, "decode_mode", "auto"), self.hwaccel,
                self.gpu_check, fallback=self.vaapi_fallback,
                codec_gate_cpu=self.codec_gate_cpu,
                stream_codec=self.stream_codec)
        except Exception:
            if self.vaapi_fallback:
                return "VA-API failed, fell back to CPU"
            if self.gpu_check is not None:
                return str(self.gpu_check.get("message") or "CPU decode")
            return "VA-API (GPU)" if self._use_vaapi else "CPU decode"

    # -- lifecycle ------------------------------------------------------

    def start(self) -> bool:
        """Start the shared stream in a daemon thread."""
        if self._thread is not None and self._thread.is_alive():
            return True
        if not self._url:
            self.status = "no_url"
            self.last_error = (
                "no live stream URL set — paste the camera's RTSP "
                "URL in Settings (Camera & scanning)")
            return False
        if self._spawn is None and shutil.which("ffmpeg") is None:
            self.status = "error"
            self.last_error = (
                "ffmpeg is not installed in the add-on image, so "
                "the RTSP stream cannot be read")
            return False
        self._stop.clear()
        self.status = "connecting"
        self._thread = threading.Thread(
            target=self._run, name="rtsp-source", daemon=True)
        self._thread.start()
        return True

    def stop(self) -> None:
        """Stop the stream and release ffmpeg."""
        self._stop.set()
        proc = self._proc
        if proc is not None:
            try:
                proc.kill()
            except Exception:
                pass
        audio_file = self._audio_file
        if audio_file is not None:
            try:
                audio_file.close()
            except Exception:
                pass
        thread = self._thread
        if thread is not None:
            thread.join(timeout=3.0)
        self._thread = None
        self._proc = None
        self.status = "off"

    # -- reads (detection + panel side) ---------------------------------

    def latest(self) -> tuple[bytes | None, int]:
        with self._cond:
            return self._frame, self._seq

    def ok(self) -> bool:
        """True while frames are actually arriving (fresh window)."""
        with self._cond:
            return (
                self._frame is not None
                and (self._clock() - self._last_frame_at) <= _FRESH_SECONDS
            )

    def failed(self) -> bool:
        """True only for a terminal failure (no ffmpeg / no URL)."""
        return self.status == "error"

    def acquire(self) -> bool:
        """Always-on source: viewers never start or stop anything."""
        return True

    def release(self) -> None:
        return None

    def poll_audio(self) -> list[dict]:
        """Loudness spikes since the last poll (drained)."""
        if not self.audio_enabled:
            return []
        return self._meter.poll()

    # -- process management ----------------------------------------------

    def _spawn_proc(self, with_audio: bool):
        audio_r = audio_w = None
        if with_audio:
            audio_r, audio_w = os.pipe()
        cmd = build_rtsp_cmd(
            self._url,
            audio_w if with_audio else None,
            sample_rate=self._sample_rate,
            max_width=self._max_width,
            hwaccel=self._use_vaapi,
            hwaccel_device=self.render_node if self._use_vaapi else None)
        if self._spawn is not None:
            proc = self._spawn(cmd, audio_w)
            # The test fake owns its audio stream; the parent
            # closes its write end so EOF propagates on death.
            if audio_w is not None:
                try:
                    os.close(audio_w)
                except OSError:
                    pass
            return proc, audio_r
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            stdin=subprocess.DEVNULL,
            pass_fds=(audio_w,) if audio_w is not None else (),
            bufsize=0,
        )
        if audio_w is not None:
            try:
                os.close(audio_w)
            except OSError:
                pass
        return proc, audio_r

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

    # -- reader threads ---------------------------------------------------

    def _video_reader(self, proc) -> None:
        buffer = bytearray()
        try:
            while not self._stop.is_set():
                try:
                    chunk = proc.stdout.read(_CHUNK)
                except Exception:
                    return
                if not chunk:
                    return  # EOF: ffmpeg exited
                buffer += chunk
                if len(buffer) > _MAX_BUFFER:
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
                    now = self._clock()
                    with self._cond:
                        self._frame = frame
                        self._seq += 1
                        self._last_frame_at = now
                        self._cond.notify_all()
                    if self.status != "listening":
                        self.status = "listening"
        finally:
            pass

    def _audio_reader(self, audio_file) -> None:
        try:
            while not self._stop.is_set():
                try:
                    chunk = audio_file.read(_AUDIO_CHUNK)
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

    # -- supervisor thread -------------------------------------------------

    def _run(self) -> None:
        try:
            _first_spawn = True
            while not self._stop.is_set():
                if not _first_spawn:
                    # The supervisor is respawning ffmpeg after
                    # a stall / exit — count it.
                    self.reconnects += 1
                _first_spawn = False
                with_audio = bool(
                    self.audio_enabled and self._audio_available is not False)
                try:
                    proc, audio_r = self._spawn_proc(with_audio)
                except Exception as exc:
                    self.status = "error"
                    self.last_error = _safe_error(str(exc), self._url)
                    return
                self._proc = proc
                self._audio_file = None
                stderr_lines: list[str] = []
                threads: list[threading.Thread] = []
                try:
                    video_thread = threading.Thread(
                        target=self._video_reader, args=(proc,),
                        name="rtsp-video", daemon=True)
                    video_thread.start()
                    threads.append(video_thread)
                    if audio_r is not None:
                        try:
                            self._audio_file = os.fdopen(
                                audio_r, "rb", buffering=0)
                        except Exception:
                            self._audio_file = None
                        if self._audio_file is not None:
                            audio_thread = threading.Thread(
                                target=self._audio_reader,
                                args=(self._audio_file,),
                                name="rtsp-audio", daemon=True)
                            audio_thread.start()
                            threads.append(audio_thread)
                    if getattr(proc, "stderr", None) is not None:
                        err_thread = threading.Thread(
                            target=self._stderr_drain,
                            args=(proc, stderr_lines),
                            name="rtsp-stderr", daemon=True)
                        err_thread.start()
                        threads.append(err_thread)
                    started = self._clock()
                    had_frame_at_start = self._last_frame_at
                    while not self._stop.is_set():
                        alive = proc.poll() is None
                        now = self._clock()
                        if self._frame is not None and (
                                now - self._last_frame_at) > STALL_SECONDS:
                            break  # frames stalled: reconnect
                        if not alive:
                            break  # ffmpeg exited: reconnect
                        if (self._last_frame_at == had_frame_at_start
                                and self._frame is None
                                and (now - started) > CONNECT_TIMEOUT_S):
                            break  # never delivered: reconnect
                        if self.audio_enabled and with_audio \
                                and self._last_audio_at \
                                and (now - self._last_audio_at) > STALL_SECONDS \
                                and self.audio_status in ("listening", "silent"):
                            self.audio_status = "no_audio"
                        if (self.audio_enabled and with_audio
                                and self.audio_status == "listening"
                                and getattr(self._meter, "silent_windows", 0) >= 60):
                            self.audio_status = "silent"
                        self._stop.wait(0.5)
                finally:
                    self._kill_proc(proc)
                    audio_file, self._audio_file = self._audio_file, None
                    if audio_file is not None:
                        try:
                            audio_file.close()
                        except Exception:
                            pass
                    for thread in threads:
                        thread.join(timeout=1.0)
                if self._stop.is_set():
                    break
                self._consec_failures += 1
                err_text = " ".join(stderr_lines[-3:])
                if with_audio and (
                        "matches no streams" in err_text
                        or "Failed to set value '0:a:0'" in err_text):
                    # The camera's stream has no audio track:
                    # ffmpeg refuses the audio map (ffmpeg 8
                    # says "Failed to set value '0:a:0' ...",
                    # older ffmpeg says "matches no streams").
                    # Video-only from now on, not a death loop.
                    self._audio_available = False
                    self.audio_status = "no_audio"
                    self.last_error = (
                        "camera stream has no audio track — "
                        "video only, handling noises cannot be heard")
                    self._consec_failures = 0
                    continue
                if self._frame is None and self._last_frame_at == 0.0:
                    if self._use_vaapi and any(
                            mark in err_text.lower()
                            for mark in _VAAPI_ERROR_MARKERS):
                        # The GPU path itself failed (no device
                        # mapping, no driver in the container):
                        # fall back to CPU decode once and keep
                        # going. The CPU retry is what tells us
                        # whether the stream itself is dead — a
                        # dead camera does NOT trigger this, its
                        # error says nothing about VA-API.
                        self._use_vaapi = False
                        self.vaapi_fallback = True
                        log.warning(
                            "VA-API decode failed, falling back "
                            "to CPU decode: %s",
                            _safe_error(err_text, self._url))
                    self.status = "connecting"
                    self.last_error = _safe_error(
                        err_text or "RTSP stream ended before the "
                        "first frame", self._url)
                else:
                    self.last_error = _safe_error(
                        err_text or "RTSP stream ended", self._url)
                delay = min(
                    60.0,
                    self._reconnect_delay_s
                    * (2 ** min(self._consec_failures - 1, 4)))
                self._stop.wait(delay)
        except Exception as exc:  # never let the thread die silently
            self.status = "error"
            self.last_error = _safe_error(str(exc), self._url)
