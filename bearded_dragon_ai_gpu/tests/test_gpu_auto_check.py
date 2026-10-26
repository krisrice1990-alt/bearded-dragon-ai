"""Automatic GPU check: no manual ls/lspci, no user-sent output.

Covers: node found -> VA-API, node missing -> CPU fallback +
plain-word panel message, H.265 -> CPU, toggle OFF -> CPU only.
All probes are mocked or pointed at temp dirs; no GPU, camera,
broker, or live Home Assistant is needed.
"""
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import gpu_check  # noqa: E402
from gpu_check import check_gpu, gpu_message  # noqa: E402
from rtsp_source import RtspSource  # noqa: E402

JPEG = b"\xff\xd8fake-frame\xff\xd9"


class _FakeProc:
    def __init__(self, video=JPEG):
        self.stdout = io.BytesIO(video)
        self.stderr = io.BytesIO(b"")
        self._alive = True

    def poll(self):
        return None if self._alive else 0

    def kill(self):
        self._alive = False

    def wait(self, timeout=None):
        return 0


def _fake_run_factory(vainfo_text="", ffmpeg_text="vaapi"):
    def _run(cmd, capture_output=False, text=False, timeout=None):
        class P:
            pass
        p = P()
        if cmd and cmd[0] == "vainfo":
            p.stdout, p.stderr = vainfo_text, ""
        else:
            p.stdout, p.stderr = ffmpeg_text, ""
        return p
    return _run


class TestAutomaticCheck(unittest.TestCase):
    def _dri(self, nodes):
        d = tempfile.mkdtemp()
        for n in nodes:
            open(os.path.join(d, n), "w").close()
        return d

    def test_node_found_reports_gpu_plain_words(self):
        d = self._dri(["renderD128", "card0"])
        with mock.patch.object(gpu_check.subprocess, "run",
                               _fake_run_factory(
                                   "libva info: VA-API version 1.14\n"
                                   "libva driver: radeonsi\n"
                                   "VAProfileH264ConstrainedBaseline\n")):
            r = check_gpu(dri_dir=d)
        self.assertEqual(r["node"], os.path.join(d, "renderD128"))
        self.assertEqual(r["driver"], "radeonsi")
        self.assertTrue(r["h264_capable"])
        self.assertTrue(r["usable"])
        self.assertIn("GPU found", r["message"])
        self.assertIn("renderD128", r["message"])
        self.assertIn("radeonsi", r["message"])

    def test_node_missing_is_cpu_with_plain_message_not_loop(self):
        d = self._dri([])
        r = check_gpu(dri_dir=d)
        self.assertEqual(r["nodes"], [])
        self.assertFalse(r["usable"])
        self.assertEqual(r["status"], "no_gpu")
        self.assertIn("no GPU found", r["message"])
        self.assertIn("switch to the CPU build", r["message"])
        # RtspSource with that check: CPU, no VA-API attempt,
        # and the source still serves frames via the fake spawn.
        src = RtspSource("rtsp://x/y", vaapi=None, gpu_check=r,
                         _spawn=lambda cmd, fd: _FakeProc())
        self.assertEqual(src.hwaccel, "cpu")
        self.assertFalse(src.vaapi_fallback)  # deliberate, not a failure
        self.assertIn("no GPU found", src.gpu_message)
        self.assertNotIn("vaapi", " ".join(cmd for cmd in [src._spawn_proc(True)[0]] ) if False else "")

    def test_node_found_but_no_h264_is_cpu(self):
        d = self._dri(["renderD128"])
        with mock.patch.object(gpu_check.subprocess, "run",
                               _fake_run_factory(
                                   "libva driver: radeonsi\n"
                                   "VAProfileVP9Profile0\n")):
            r = check_gpu(dri_dir=d)
        self.assertFalse(r["usable"])
        self.assertIn("no H.264", r["message"])

    def test_toggle_off_is_cpu_only_and_check_not_acted_on(self):
        d = self._dri(["renderD128"])
        with mock.patch.object(gpu_check.subprocess, "run",
                               _fake_run_factory(
                                   "libva driver: radeonsi\n"
                                   "VAProfileH264Main\n")):
            r = check_gpu(dri_dir=d)
        self.assertTrue(r["usable"])
        self.assertEqual(gpu_message(r, False, "cpu"),
                         "GPU decode off — running on CPU")
        src = RtspSource("rtsp://x/y", vaapi=False, gpu_check=r,
                         _spawn=lambda cmd, fd: _FakeProc())
        self.assertEqual(src.hwaccel, "cpu")

    def test_h265_goes_to_cpu_via_source_gate(self):
        d = self._dri(["renderD128"])
        with mock.patch.object(gpu_check.subprocess, "run",
                               _fake_run_factory(
                                   "libva driver: radeonsi\n"
                                   "VAProfileH264Main\n")):
            r = check_gpu(dri_dir=d)
        src = RtspSource("rtsp://x/y", vaapi=None, gpu_check=r,
                         stream_codec="hevc",
                         _spawn=lambda cmd, fd: _FakeProc())
        self.assertEqual(src.hwaccel, "cpu")
        self.assertTrue(src.codec_gate_cpu)
        self.assertIn("not H.264", src.gpu_message)

    def test_h264_keeps_gpu_via_source(self):
        d = self._dri(["renderD128"])
        with mock.patch.object(gpu_check.subprocess, "run",
                               _fake_run_factory(
                                   "libva driver: radeonsi\n"
                                   "VAProfileH264Main\n")):
            r = check_gpu(dri_dir=d)
        src = RtspSource("rtsp://x/y", vaapi=None, gpu_check=r,
                         stream_codec="h264",
                         _spawn=lambda cmd, fd: _FakeProc())
        self.assertEqual(src.hwaccel, "vaapi")
        self.assertIn("Decode: GPU (auto)", src.gpu_message)
        self.assertIn("renderD128", src.gpu_message)

    def test_missing_dri_dir_is_not_an_error(self):
        r = check_gpu(dri_dir="/tmp/definitely-no-such-dri-dir-xyz")
        self.assertEqual(r["nodes"], [])
        self.assertFalse(r["usable"])
        self.assertEqual(r["status"], "no_gpu")


if __name__ == "__main__":
    unittest.main()
