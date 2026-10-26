"""GPU decode fix (local patch on v1.12.4): render-node
enumeration, VA-API H.264 capability probe, codec gate,
and once-only CPU fallback — without a GPU, camera, broker
or live Home Assistant. All device/codec probes are mocked
or pointed at temporary directories, except the tests that
explicitly assert the real /dev/dri on this machine is
absent (in which case they assert CPU, not VA-API).

Decode only: nothing here changes detection (CPU ONNX),
model handling, or the v1.12.4 use_vaapi toggle semantics
(OFF = CPU only, probe skipped).
"""

import io
import os
import stat
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

import rtsp_source  # noqa: E402
from rtsp_source import (  # noqa: E402
    RtspSource, build_rtsp_cmd, find_render_nodes,
    probe_stream_codec, vaapi_probe)

RTSP_URL = "rtsp://spikecam:secretpass@192.168.1.42:554/stream2"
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


def _wait_for(cond, timeout=8.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if cond():
            return True
        time.sleep(0.05)
    return False


def _spawned(vaapi=True, **kwargs):
    calls = []

    def spawn(cmd, audio_w):
        calls.append(list(cmd))
        return _FakeProc()

    kwargs.setdefault("audio_enabled", False)
    kwargs.setdefault("reconnect_delay_s", 0.05)
    kwargs["_spawn"] = spawn
    src = RtspSource(RTSP_URL, vaapi=vaapi, **kwargs)
    assert src.start()
    assert _wait_for(lambda: calls), "ffmpeg was never spawned"
    return src, calls[0]


class TestRenderNodeEnumeration(unittest.TestCase):
    def test_sorts_numeric_and_ignores_card_entries(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("card0", "renderD129", "renderD128",
                         "controlD64", "renderD130", "by-path"):
                path = os.path.join(tmp, name)
                if name == "by-path":
                    os.makedirs(path)
                else:
                    open(path, "wb").close()
            nodes = find_render_nodes(tmp)
        self.assertEqual(
            nodes,
            [os.path.join(tmp, "renderD128"),
             os.path.join(tmp, "renderD129"),
             os.path.join(tmp, "renderD130")])

    def test_missing_dri_dir_is_empty_not_an_error(self):
        self.assertEqual(find_render_nodes("/nonexistent/dri"), [])

    def test_does_not_assume_renderD128(self):
        with tempfile.TemporaryDirectory() as tmp:
            open(os.path.join(tmp, "renderD129"), "wb").close()
            nodes = find_render_nodes(tmp)
        self.assertEqual(nodes, [os.path.join(tmp, "renderD129")])


class TestVaapiProbe(unittest.TestCase):
    def _fake_ffmpeg(self, tmp, with_vaapi=True):
        # A fake ffmpeg that answers -hwaccels; the probe
        # calls it with exactly that flag.
        script = os.path.join(tmp, "ffmpeg")
        body = ("#!/bin/sh\n"
                + ("echo 'vaapi vdpau'\n" if with_vaapi
                   else "echo 'vdpau'\n"))
        with open(script, "w") as fh:
                fh.write(body)
        os.chmod(script, 0o755)
        return script

    def test_no_nodes_means_no_probe(self):
        self.assertIsNone(vaapi_probe("/nonexistent/dri"))

    def test_node_without_vaapi_hwaccel_means_no_probe(self):
        with tempfile.TemporaryDirectory() as tmp:
            dri = os.path.join(tmp, "dri")
            os.makedirs(dri)
            open(os.path.join(dri, "renderD128"), "wb").close()
            ffmpeg = self._fake_ffmpeg(tmp, with_vaapi=False)
            self.assertIsNone(
                vaapi_probe(dri, ffmpeg=ffmpeg, vainfo="/nonexistent/vainfo"))

    def test_node_with_vaapi_and_no_vainfo_is_unknown_not_false(self):
        with tempfile.TemporaryDirectory() as tmp:
            dri = os.path.join(tmp, "dri")
            os.makedirs(dri)
            open(os.path.join(dri, "renderD129"), "wb").close()
            ffmpeg = self._fake_ffmpeg(tmp, with_vaapi=True)
            probe = vaapi_probe(dri, ffmpeg=ffmpeg,
                                vainfo="/nonexistent/vainfo")
        self.assertIsNotNone(probe)
        self.assertTrue(probe["node"].endswith("renderD129"))
        self.assertIsNone(probe["driver"])
        self.assertIsNone(probe["h264_capable"])

    def test_vainfo_h264_profile_is_capable(self):
        with tempfile.TemporaryDirectory() as tmp:
            dri = os.path.join(tmp, "dri")
            os.makedirs(dri)
            open(os.path.join(dri, "renderD128"), "wb").close()
            ffmpeg = self._fake_ffmpeg(tmp, with_vaapi=True)
            vainfo = os.path.join(tmp, "vainfo")
            with open(vainfo, "w") as fh:
                fh.write(
                    "#!/bin/sh\n"
                    "echo 'libva info: VA-API version 1.14.0'\n"
                    "echo 'libva info: va_openDriver() returns 0'\n"
                    "echo 'vainfo: Driver version: Mesa Gallium driver 24.0 for radeonsi'\n"
                    "echo 'VAProfileH264ConstrainedBaseline: VAEntrypointVLD'\n")
            os.chmod(vainfo, 0o755)
            probe = vaapi_probe(dri, ffmpeg=ffmpeg, vainfo=vainfo)
        self.assertEqual(probe["driver"], "radeonsi")
        self.assertIs(probe["h264_capable"], True)

    def test_vainfo_without_h264_profile_is_not_capable(self):
        with tempfile.TemporaryDirectory() as tmp:
            dri = os.path.join(tmp, "dri")
            os.makedirs(dri)
            open(os.path.join(dri, "renderD128"), "wb").close()
            ffmpeg = self._fake_ffmpeg(tmp, with_vaapi=True)
            vainfo = os.path.join(tmp, "vainfo")
            with open(vainfo, "w") as fh:
                fh.write(
                    "#!/bin/sh\n"
                    "echo 'VAProfileMPEG2Simple: VAEntrypointVLD'\n")
            os.chmod(vainfo, 0o755)
            self.assertIsNone(
                vaapi_probe(dri, ffmpeg=ffmpeg, vainfo=vainfo))


class TestCodecGate(unittest.TestCase):
    def test_h264_keeps_vaapi(self):
        src, cmd = _spawned(vaapi=True, stream_codec="h264")
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "vaapi")
        self.assertIn("-hwaccel", cmd)
        self.assertFalse(src.codec_gate_cpu)

    def test_hevc_goes_to_cpu_and_is_not_a_failed_attempt(self):
        src, cmd = _spawned(vaapi=True, stream_codec="hevc")
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertTrue(src.codec_gate_cpu)
        self.assertFalse(src.vaapi_fallback)
        self.assertNotIn("-hwaccel", cmd)
        self.assertEqual(src.stream_codec, "hevc")

    def test_h265_alias_goes_to_cpu(self):
        src, _cmd = _spawned(vaapi=True, stream_codec="H265")
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertTrue(src.codec_gate_cpu)

    def test_codec_probe_hevc_goes_to_cpu(self):
        src, cmd = _spawned(
            vaapi=True, codec_probe=lambda url: "hevc")
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertTrue(src.codec_gate_cpu)
        self.assertNotIn("-hwaccel", cmd)

    def test_codec_probe_h264_keeps_vaapi(self):
        src, cmd = _spawned(
            vaapi=True, codec_probe=lambda url: "h264")
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "vaapi")
        self.assertIn("-hwaccel", cmd)

    def test_codec_probe_unknown_keeps_vaapi_attempt(self):
        # Unknown codec must not break the feed: the attempt
        # runs, and the once-only fallback still protects it.
        src, cmd = _spawned(
            vaapi=True, codec_probe=lambda url: None)
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "vaapi")
        self.assertIn("-hwaccel", cmd)
        self.assertIsNone(src.stream_codec)

    def test_off_skips_codec_probe_entirely(self):
        with mock.patch.object(
                rtsp_source, "probe_stream_codec",
                side_effect=AssertionError("probe ran while OFF")):
            src, cmd = _spawned(
                vaapi=False,
                codec_probe=lambda url: (_ for _ in ()).throw(
                    AssertionError("codec probe ran while OFF")))
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertNotIn("-hwaccel", cmd)

    def test_hwaccel_command_pins_enumerated_node(self):
        src, cmd = _spawned(vaapi=True, stream_codec="h264")
        self.addCleanup(src.stop)
        # vaapi=True (forced) keeps the legacy node when no
        # /dev/dri exists on this machine; the pinning itself
        # is what matters, not which node it is here.
        self.assertIn("-hwaccel_device", cmd)
        self.assertTrue(cmd[cmd.index("-hwaccel_device") + 1]
                        .startswith("/dev/dri/renderD"))


class TestMissingDeviceFallback(unittest.TestCase):
    def test_no_gpu_means_cpu_frames_still_flow(self):
        # Toggle ON, probe says no GPU: CPU command, frames
        # still arrive, and this is not a "failed attempt".
        with mock.patch.object(
                rtsp_source, "vaapi_probe", return_value=None), \
                mock.patch.object(
                    rtsp_source, "vaapi_available",
                    return_value=False):
            src, cmd = _spawned(vaapi=None)
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertFalse(src.vaapi_fallback)
        self.assertNotIn("-hwaccel", cmd)
        self.assertTrue(_wait_for(lambda: src.latest()[0] is not None))

    def test_cpu_build_still_starts_cleanly(self):
        src, cmd = _spawned(vaapi=False)
        self.addCleanup(src.stop)
        self.assertEqual(src.hwaccel, "cpu")
        self.assertNotIn("-hwaccel", cmd)
        self.assertTrue(_wait_for(lambda: src.latest()[0] is not None))


class TestProbeStreamCodecHelper(unittest.TestCase):
    def test_missing_ffprobe_returns_none_not_an_error(self):
        self.assertIsNone(
            probe_stream_codec("rtsp://host/stream",
                               ffprobe="/nonexistent/ffprobe"))

    def test_empty_url_returns_none(self):
        self.assertIsNone(probe_stream_codec(""))


if __name__ == "__main__":
    unittest.main()


class TestGpuManifestParity(unittest.TestCase):
    """GPU build vs CPU build (1.12.14): the CPU build is
    untouched v1.12.13; the GPU build adds the manifest
    (slug/name/devices/decode_mode) plus the GPU runtime in
    rtsp_source/main/webui only. (This test lives in the GPU
    tree only: it reads the sibling CPU folder.)"""

    def _config(self, folder):
        import yaml
        here = os.path.dirname(__file__)
        path = os.path.join(here, "..", "..", folder, "config.yaml")
        with open(path, encoding="utf-8") as fh:
            return yaml.safe_load(fh)

    def test_cpu_build_unchanged_as_default(self):
        cpu = self._config("bearded_dragon_ai")
        self.assertNotIn("devices", cpu)
        self.assertIs(cpu["options"].get("use_vaapi", False), False)
        self.assertEqual(cpu["slug"], "bearded_dragon_ai")

    def test_gpu_build_manifest(self):
        gpu = self._config("bearded_dragon_ai_gpu")
        self.assertEqual(gpu["devices"], ["/dev/dri:/dev/dri"])
        self.assertEqual(gpu["options"]["decode_mode"], "auto")
        self.assertEqual(gpu["slug"], "bearded_dragon_ai_gpu")
        self.assertNotIn("full_access", gpu)
        self.assertNotIn("privileged", gpu)

    def test_gpu_runtime_is_gpu_build_only(self):
        # 1.12.14 rebased push: the CPU build is intentionally
        # untouched (v1.12.13, Learn/live intact), so the GPU
        # runtime lives in the GPU build only. Assert the GPU
        # files carry the new functions and the CPU files do
        # not regress — not byte-identity across trees.
        here = os.path.dirname(__file__)
        gpu = os.path.join(here, "..", "app", "rtsp_source.py")
        with open(gpu, encoding="utf-8") as fh:
            gpu_text = fh.read()
        for name in ("find_render_nodes", "vaapi_probe",
                     "probe_stream_codec"):
            self.assertIn(name, gpu_text, name)
        cpu = os.path.join(here, "..", "..",
                           "bearded_dragon_ai", "app", "rtsp_source.py")
        with open(cpu, encoding="utf-8") as fh:
            cpu_text = fh.read()
        self.assertIn("VAAPI_RENDER_NODE", cpu_text)
