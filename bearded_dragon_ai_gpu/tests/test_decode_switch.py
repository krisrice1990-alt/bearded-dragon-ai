"""Automatic GPU decode switch (v1.12.16, GPU build only)."""
import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))
from decode_switch import DECODE_MODES, decode_message, resolve_decode_mode
from config import DEFAULTS, ConfigError, validate_config
from rtsp_source import RtspSource

GPU_CHECK = {"nodes": ["/dev/dri/renderD128"], "node": "/dev/dri/renderD128",
             "driver": "radeonsi", "h264_capable": True, "ffmpeg_vaapi": True,
             "usable": True, "status": "gpu",
             "message": "GPU found: /dev/dri/renderD128, driver radeonsi, H.264 VA-API yes — decoding on the GPU"}
NO_GPU = {"nodes": [], "node": None, "driver": None, "h264_capable": None,
          "ffmpeg_vaapi": False, "usable": False, "status": "no_gpu",
          "message": "GPU build installed but no GPU found — running on CPU, you can switch to the CPU build"}
NO_H264 = dict(GPU_CHECK, h264_capable=False, usable=False, status="gpu_no_h264",
               message="GPU found: /dev/dri/renderD128, driver radeonsi, but no H.264 VA-API profile — running on CPU")

class TestResolve(unittest.TestCase):
    def test_default_auto(self):
        self.assertEqual(resolve_decode_mode({}), "auto")
        self.assertEqual(DEFAULTS["decode_mode"], "auto")
        self.assertIn("auto", DECODE_MODES)
    def test_legacy_bool_mapping(self):
        self.assertEqual(resolve_decode_mode({"use_vaapi": True}), "on")
        self.assertEqual(resolve_decode_mode({"use_vaapi": False}), "off")
    def test_saved_mode_wins(self):
        self.assertEqual(resolve_decode_mode({"decode_mode": "off", "use_vaapi": True}), "off")
    def test_invalid_rejected(self):
        with self.assertRaises(ValueError):
            resolve_decode_mode({"decode_mode": "maybe"})
        with self.assertRaises(ConfigError):
            validate_config({**DEFAULTS, "decode_mode": "maybe"})

class TestAutoSwitch(unittest.TestCase):
    def _src(self, mode, check, codec=None):
        return RtspSource("rtsp://u:p@192.168.1.42:554/s", decode_mode=mode,
                          gpu_check=check, stream_codec=codec, audio_enabled=False)
    def test_auto_with_gpu(self):
        s = self._src("auto", GPU_CHECK, codec="h264")
        self.assertEqual(s.hwaccel, "vaapi"); self.assertEqual(s.decode_mode, "auto")
        self.assertIn("Decode: GPU (auto)", s.gpu_message)
    def test_auto_without_gpu(self):
        s = self._src("auto", NO_GPU)
        self.assertEqual(s.hwaccel, "cpu")
        self.assertIn("Decode: CPU (auto) — no GPU found, switched automatically", s.gpu_message)
    def test_auto_no_h264(self):
        s = self._src("auto", NO_H264)
        self.assertEqual(s.hwaccel, "cpu")
        self.assertIn("no H.264 VA-API profile", s.gpu_message)
    def test_off_skips_gpu(self):
        s = self._src("off", GPU_CHECK, codec="h264")
        self.assertEqual(s.hwaccel, "cpu"); self.assertIn("Decode: CPU (manual OFF)", s.gpu_message)
    def test_on_with_gpu(self):
        s = self._src("on", GPU_CHECK, codec="h264")
        self.assertEqual(s.hwaccel, "vaapi"); self.assertIn("Decode: GPU (manual ON)", s.gpu_message)
    def test_h265_auto_cpu(self):
        s = self._src("auto", GPU_CHECK, codec="hevc")
        self.assertEqual(s.hwaccel, "cpu"); self.assertTrue(s.codec_gate_cpu)
        self.assertIn("not H.264", s.gpu_message)
    def test_message_helper_fallback(self):
        m = decode_message("auto", "cpu", NO_GPU, fallback=True)
        self.assertIn("fell back", m)

if __name__ == "__main__":
    unittest.main()

class TestOnFailureFallback(unittest.TestCase):
    def test_on_failure_falls_back_once_to_cpu(self):
        import io, time
        from rtsp_source import RtspSource
        cmds = []
        class ExitProc:
            stdout = io.BytesIO(b"")
            stderr = io.BytesIO(b"vaapi: device creation failed\n")
            def poll(self): return 0
            def kill(self): pass
            def wait(self, timeout=None): return 0
        class LiveProc:
            def __init__(self):
                self.stdout = io.BytesIO(b"\xff\xd8fake\xff\xd9")
                self.stderr = io.BytesIO(b"")
            def poll(self): return None
            def kill(self): pass
            def wait(self, timeout=None): return 0
        def spawn(cmd, fd):
            cmds.append(list(cmd))
            return ExitProc() if len(cmds) == 1 else LiveProc()
        src = RtspSource("rtsp://u:p@192.168.1.42:554/s", decode_mode="on",
                         gpu_check=GPU_CHECK, stream_codec="h264",
                         audio_enabled=False, reconnect_delay_s=0.05,
                         _spawn=spawn)
        self.assertTrue(src.start())
        try:
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline and not (src.vaapi_fallback and src.hwaccel == "cpu" and len(cmds) >= 2):
                time.sleep(0.05)
            self.assertTrue(src.vaapi_fallback)
            self.assertEqual(src.hwaccel, "cpu")
            self.assertIn("-hwaccel", cmds[0])
            self.assertTrue(any("-hwaccel" not in c for c in cmds[1:]),
                            "second spawn must be CPU")
            self.assertIn("fell back", src.gpu_message)
        finally:
            src.stop()
