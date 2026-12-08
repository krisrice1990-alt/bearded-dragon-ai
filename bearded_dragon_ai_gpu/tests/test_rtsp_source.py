"""The shared RTSP source (v1.11.0, RTSP-only) — tests written first.

One ffmpeg process opens the camera's RTSP stream once and
demuxes it into video frames (MJPEG on stdout) and audio (PCM
on a second pipe). The tests use REAL ffmpeg against generated
media files (no camera, no network): a video+audio file proves
frames + loudness spikes flow from one process, and a
video-only file proves the source falls back to video-only
instead of dying when the stream has no audio track.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from rtsp_source import (RtspSource, _extract_jpeg, build_rtsp_cmd,  # noqa: E402
                         vaapi_available)  # noqa: E402

FFMPEG = shutil.which("ffmpeg")


def make_media(path: str, with_audio: bool = True, seconds: int = 4):
    """Generate a small test file: moving picture + loud sine audio."""
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i",
           f"testsrc=duration={seconds}:size=320x240:rate=10"]
    if with_audio:
        cmd += ["-f", "lavfi", "-i",
                f"sine=frequency=440:duration={seconds}"]
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-shortest"]
    else:
        cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p"]
    cmd.append(path)
    subprocess.run(cmd, check=True, timeout=60)


class TestRtspCommand(unittest.TestCase):
    def test_rtsp_input_uses_tcp(self):
        cmd = build_rtsp_cmd("rtsp://user:pass@192.0.2.42:554/stream2",
                             audio_fd=3)
        self.assertIn("-rtsp_transport", cmd)
        self.assertIn("tcp", cmd)

    def test_video_is_mjpeg_on_stdout_audio_on_second_pipe(self):
        cmd = build_rtsp_cmd("rtsp://host/stream1", audio_fd=7)
        self.assertIn("pipe:1", cmd)
        self.assertIn("pipe:7", cmd)
        self.assertIn("image2pipe", cmd)
        self.assertIn("mjpeg", cmd)
        self.assertIn("pcm_f32le", cmd)

    def test_cpu_command_is_single_threaded(self):
        # Old hardware (2 cores, no AVX): ffmpeg decodes on
        # one thread — the decode is 2 fps at 640 wide, and
        # the other core stays free for detection + HA.
        cmd = build_rtsp_cmd("rtsp://host/stream1", audio_fd=3)
        self.assertIn("-threads", cmd)
        self.assertEqual(cmd[cmd.index("-threads") + 1], "1")
        self.assertNotIn("-hwaccel", cmd)

    def test_cpu_command_exact_when_no_node(self):
        # VA-API offload (v1.11.0): with no render node the
        # CPU command must be byte-identical to the command
        # the build shipped before VA-API — the fallback
        # changes nothing about the decode.
        cmd = build_rtsp_cmd("rtsp://host/stream1", audio_fd=3)
        self.assertEqual(cmd, [
            "ffmpeg", "-hide_banner", "-loglevel", "error",
            "-threads", "1",
            "-rtsp_transport", "tcp",
            "-i", "rtsp://host/stream1",
            "-map", "0:v:0",
            "-vf", "fps=2,scale=640:-1",
            "-f", "image2pipe",
            "-vcodec", "mjpeg",
            "-q:v", "5",
            "pipe:1",
            "-map", "0:a:0",
            "-vn",
            "-ac", "1",
            "-ar", "16000",
            "-f", "f32le",
            "-acodec", "pcm_f32le",
            "pipe:3",
        ])

    def test_vaapi_command_shape(self):
        cmd = build_rtsp_cmd("rtsp://host/stream1", audio_fd=7,
                             hwaccel=True)
        self.assertIn("-hwaccel", cmd)
        self.assertEqual(cmd[cmd.index("-hwaccel") + 1], "vaapi")
        self.assertIn("-hwaccel_output_format", cmd)
        self.assertEqual(
            cmd[cmd.index("-hwaccel_output_format") + 1], "vaapi")
        self.assertIn("-threads", cmd)
        self.assertEqual(cmd[cmd.index("-threads") + 1], "1")
        # Video is scaled on the GPU, downloaded to system
        # memory for the MJPEG encode — no CPU scale filter.
        vf = cmd[cmd.index("-vf") + 1]
        self.assertIn("scale_vaapi", vf)
        self.assertIn("hwdownload", vf)
        self.assertNotIn("fps=2,scale=", vf)
        # Audio is untouched by the hardware path.
        self.assertIn("pcm_f32le", cmd)
        self.assertIn("pipe:7", cmd)

    def test_no_url_in_command_text_ever(self):
        # The command list holds the URL (ffmpeg needs it), but
        # no log line may ever print it: the source's error path
        # masks it. This pins the builder's shape only.
        cmd = build_rtsp_cmd("rtsp://user:secret@host/stream1",
                             audio_fd=3)
        self.assertEqual(cmd.count("rtsp://user:secret@host/stream1"), 1)


class TestExtractJpeg(unittest.TestCase):
    def test_extracts_one_frame_and_keeps_rest(self):
        frame = b"\xff\xd8abc\xff\xd9"
        buf = b"junk" + frame + b"\xff\xd8def\xff\xd9"
        out, rest = _extract_jpeg(buf)
        self.assertEqual(out, frame)
        self.assertEqual(rest, b"\xff\xd8def\xff\xd9")

    def test_incomplete_returns_none(self):
        self.assertEqual(_extract_jpeg(b"\xff\xd8abc"), (None, b"\xff\xd8abc"))
        self.assertEqual(_extract_jpeg(b"nothing"), (None, b"nothing"))


class RtspSourceCase(unittest.TestCase):
    def setUp(self):
        if FFMPEG is None:
            self.skipTest("ffmpeg is not installed here")
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def wait_for(self, cond, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            if cond():
                return True
            time.sleep(0.1)
        return False

    def media(self, with_audio=True):
        path = os.path.join(
            self._tmp.name,
            "with_audio.mp4" if with_audio else "video_only.mp4")
        make_media(path, with_audio=with_audio)
        return path


class TestRtspSourceRealFfmpeg(RtspSourceCase):
    def test_video_and_audio_from_one_process(self):
        path = self.media(with_audio=True)
        src = RtspSource(path, threshold=0.08, audio_enabled=True,
                         reconnect_delay_s=0.05)
        self.assertTrue(src.start())
        self.addCleanup(src.stop)
        self.assertTrue(
            self.wait_for(lambda: src.ok()),
            "no frame arrived from the test file")
        frame, seq = src.latest()
        self.assertTrue(frame.startswith(b"\xff\xd8"))
        self.assertGreater(seq, 0)
        self.assertEqual(src.status, "listening")
        self.assertEqual(src.audio_status, "listening")
        self.assertTrue(
            self.wait_for(lambda: len(src.poll_audio()) > 0),
            "no loudness spike from the sine audio")
        spikes = src.poll_audio()
        # Sine at full amplitude is loud; RMS lands well above 0.08.
        for spike in spikes:
            self.assertGreater(spike["rms"], 0.08)
            self.assertLess(spike["rms"], 0.8)
        self.assertIsNotNone(src.last_rms)

    def test_video_only_file_falls_back_not_dies(self):
        path = self.media(with_audio=False)
        src = RtspSource(path, threshold=0.08, audio_enabled=True,
                         reconnect_delay_s=0.05)
        self.assertTrue(src.start())
        self.addCleanup(src.stop)
        self.assertTrue(
            self.wait_for(lambda: src.ok()),
            "no frame arrived from the video-only file")
        frame, _seq = src.latest()
        self.assertTrue(frame.startswith(b"\xff\xd8"))
        # Audio fell back to video-only instead of killing video.
        self.assertTrue(
            self.wait_for(lambda: src.audio_status == "no_audio"),
            "audio status never fell back to no_audio")
        self.assertEqual(src.poll_audio(), [])
        self.assertTrue(src.ok())

    def test_audio_disabled_is_video_only(self):
        path = self.media(with_audio=True)
        src = RtspSource(path, threshold=0.08, audio_enabled=False,
                         reconnect_delay_s=0.05)
        self.assertTrue(src.start())
        self.addCleanup(src.stop)
        self.assertTrue(self.wait_for(lambda: src.ok()))
        self.assertEqual(src.audio_status, "off")
        self.assertEqual(src.poll_audio(), [])

    def test_missing_input_reports_error_without_url(self):
        src = RtspSource("/nonexistent/camera.mp4",
                         reconnect_delay_s=0.05)
        self.assertTrue(src.start())
        self.addCleanup(src.stop)
        self.assertTrue(
            self.wait_for(lambda: src.last_error is not None),
            "no error reported for a missing input")
        self.assertNotIn("/nonexistent/camera.mp4",
                         src.last_error or "")
        frame, _seq = src.latest()
        self.assertIsNone(frame)
        self.assertFalse(src.ok())

    def test_blank_url_is_no_source(self):
        src = RtspSource("")
        self.assertFalse(src.start())
        self.assertEqual(src.status, "no_url")
        self.assertIsNone(src.latest()[0])

    def test_stop_is_off(self):
        path = self.media(with_audio=True)
        src = RtspSource(path, reconnect_delay_s=0.05)
        src.start()
        self.assertTrue(self.wait_for(lambda: src.ok()))
        src.stop()
        self.assertEqual(src.status, "off")


class TestVaapiProbe(unittest.TestCase):
    """VA-API detection: the render node + this ffmpeg's hwaccels."""

    def test_no_render_node_is_no_vaapi(self):
        self.assertFalse(vaapi_available(
            render_node="/nonexistent/renderD128",
            ffmpeg="definitely-not-a-real-ffmpeg"))

    def test_node_and_ffmpeg_listing_vaapi(self):
        with tempfile.TemporaryDirectory() as tmp:
            node = os.path.join(tmp, "renderD128")
            open(node, "wb").close()
            fake = os.path.join(tmp, "ffmpeg")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\n"
                         "echo 'Hardware acceleration methods:'\n"
                         "echo 'cuda vaapi vdpau'\n")
            os.chmod(fake, 0o755)
            self.assertTrue(vaapi_available(
                render_node=node, ffmpeg=fake))

    def test_node_but_ffmpeg_without_vaapi(self):
        with tempfile.TemporaryDirectory() as tmp:
            node = os.path.join(tmp, "renderD128")
            open(node, "wb").close()
            fake = os.path.join(tmp, "ffmpeg")
            with open(fake, "w") as fh:
                fh.write("#!/bin/sh\n"
                         "echo 'Hardware acceleration methods:'\n"
                         "echo 'cuda'\n")
            os.chmod(fake, 0o755)
            self.assertFalse(vaapi_available(
                render_node=node, ffmpeg=fake))


class TestVaapiFallback(RtspSourceCase):
    """A VA-API failure falls back to CPU decode once, then plays.

    The fake spawn hands the source a proc-like per call: the
    first (VA-API) command exits at once with a VA-API error
    on stderr; every later (CPU) command streams one JPEG.
    """

    def test_vaapi_error_falls_back_to_cpu_and_plays(self):
        import io

        jpeg = b"\xff\xd8fake-frame\xff\xd9"
        calls = []

        class FakeProc:
            def __init__(self, video=b"", err_lines=(), alive=False):
                self.stdout = io.BytesIO(video)
                self.stderr = io.BytesIO(
                    b"".join(l + b"\n" for l in err_lines))
                self._video = video
                self._alive = alive

            def poll(self):
                if self._alive:
                    return None
                # Exited once the video bytes have been read.
                return (None if self.stdout.tell() < len(self._video)
                        else 0)

            def kill(self):
                self._alive = False

            def wait(self, timeout=None):
                return 0

        def spawn(cmd, audio_w):
            calls.append(list(cmd))
            if "-hwaccel" in cmd:
                return FakeProc(
                    err_lines=[b"Failed to initialise VAAPI",
                               b"Cannot open /dev/dri/renderD128"])
            return FakeProc(video=jpeg, alive=True)

        src = RtspSource("rtsp://testcam:secretpass@192.0.2.42:554/stream2",
                         threshold=0.08, audio_enabled=False,
                         reconnect_delay_s=0.05, _spawn=spawn,
                         vaapi=True)
        self.assertTrue(src.start())
        self.addCleanup(src.stop)
        self.assertTrue(
            self.wait_for(lambda: src.ok(), timeout=8.0),
            "no frame after the CPU fallback")
        # The first spawn was the VA-API command, the retry
        # was CPU — and the source says so.
        self.assertGreaterEqual(len(calls), 2)
        self.assertIn("-hwaccel", calls[0])
        self.assertNotIn("-hwaccel", calls[1])
        self.assertEqual(src.hwaccel, "cpu")
        self.assertTrue(src.vaapi_fallback)
        frame, _seq = src.latest()
        self.assertEqual(frame, jpeg)

    def test_cpu_by_default_on_a_box_without_a_gpu(self):
        # This VM has no /dev/dri: the probe says no, so the
        # source is CPU from the start and never tries VA-API.
        with mock.patch("rtsp_source.find_render_nodes", return_value=[]), \
             mock.patch("rtsp_source.vaapi_available", return_value=False):
            src = RtspSource("rtsp://host/stream1", reconnect_delay_s=0.05)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertFalse(src.vaapi_fallback)


if __name__ == "__main__":
    unittest.main()
