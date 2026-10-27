"""Audio round 2 (v1.12.50): near-silent floor, unrounded RMS, diagnostics.

Live evidence on 1.12.48 (bundle 2026-10-26 21:48 NDT): status
"listening" + RMS 0.00 after a full minute, no handling. The 1.12.48
silent rule only counted a window when RMS was exactly 0.0, but the
panel showed RMS to 2 decimals — a real 0.001-0.004 displayed as
0.00 yet reset the silent counter forever, so it never reached
60 windows and never flipped listening -> silent, and never
reached the 0.08 spike threshold either.

Fix: a window counts as silent when RMS < 0.005 (16x below the
0.08 spike threshold, so it can never create a handling spike).
Panel + full report show RMS to 4 decimals, so tiny vs truly
zero is visible. Diagnostics surface windows measured and
ffmpeg alive, so a live bundle can prove deaf vs silent-track
vs no-track. the noise-spike threshold stays 0.08 — NOT silently lowered:
no live evidence shows a real cage noise peaking below 0.08,
and lowering it to 0.01 would false-trigger on noise floor.
Samples are still discarded, nothing recorded.
"""
import math
import os
import struct
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from audio_listener import (  # noqa: E402
    SAMPLE_RATE,
    SILENT_RMS_FLOOR,
    LoudnessMeter,
)
from rtsp_audio_source import RtspAudioSource  # noqa: E402


def pcm_bytes(level, seconds=0.5):
    n = int(SAMPLE_RATE * seconds)
    return struct.pack(f"<{n}f", *([level] * n))


class FakeProc:
    def __init__(self, alive=True):
        self._alive = alive

    def poll(self):
        return None if self._alive else 0


class TestNearSilentFloor(unittest.TestCase):
    def test_floor_value(self):
        # Covers the whole displayed-0.00 range (0.001-0.004)
        # and stays well below the 0.08 spike threshold.
        self.assertEqual(SILENT_RMS_FLOOR, 0.005)
        self.assertLess(SILENT_RMS_FLOOR, 0.08)

    def test_displayed_zero_counts_silent(self):
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.004, seconds=0.5))
        self.assertEqual(meter.silent_windows, 1)
        self.assertEqual(meter.windows_total, 1)

    def test_exact_zero_still_counts_silent(self):
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.0, seconds=0.5))
        self.assertEqual(meter.silent_windows, 1)

    def test_sixty_near_silent_windows_reach_silent_gate(self):
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.003, seconds=30.0))
        self.assertEqual(meter.silent_windows, 60)
        self.assertEqual(meter.windows_total, 60)

    def test_above_floor_resets_silent_counter(self):
        # 0.006 is safely above the 0.005 floor (exact-floor
        # float32 rounding makes 0.005 itself unreliable as a
        # boundary probe); anything >= floor must reset.
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.003, seconds=0.5))
        self.assertEqual(meter.silent_windows, 1)
        meter._feed_bytes(pcm_bytes(0.006, seconds=0.5))
        self.assertEqual(meter.silent_windows, 0)

    def test_loud_window_resets_and_bar_moves(self):
        # Non-silent (>= floor) must give a non-zero bar pct:
        # JS audioNoisePct is sqrt-scaled (v1.12.51), so 0.02 -> 14%; the Python meter value below is unscaled.
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.02, seconds=0.5))
        self.assertEqual(meter.silent_windows, 0)
        self.assertEqual(round(meter.last_rms * 100), 2)

    def test_near_silent_is_not_a_spike(self):
        meter = LoudnessMeter(threshold=0.08)
        spikes = meter._feed_bytes(pcm_bytes(0.004, seconds=1.0))
        self.assertEqual(spikes, [])

    def test_spike_threshold_unchanged(self):
        meter = LoudnessMeter(threshold=0.08)
        self.assertEqual(meter._feed_bytes(pcm_bytes(0.07)), [])
        self.assertEqual(len(meter._feed_bytes(pcm_bytes(0.09))), 1)

    def test_samples_still_discarded(self):
        meter = LoudnessMeter(threshold=0.08)
        meter._feed_bytes(pcm_bytes(0.30, seconds=1.0))
        self.assertEqual(len(meter._pending_audio), 0)
        self.assertFalse(hasattr(meter, "_recorded"))


class TestAudioSourceVerifiability(unittest.TestCase):
    def test_ffmpeg_alive_false_without_proc(self):
        src = RtspAudioSource("rtsp://x/stream", audio_enabled=True)
        self.assertFalse(src.ffmpeg_alive)
        self.assertEqual(src.audio_windows, 0)

    def test_ffmpeg_alive_with_fake_proc(self):
        src = RtspAudioSource("rtsp://x/stream", audio_enabled=True)
        src._proc = FakeProc(alive=True)
        self.assertTrue(src.ffmpeg_alive)
        src._proc = FakeProc(alive=False)
        self.assertFalse(src.ffmpeg_alive)


class TestPanelRmsDisplay(unittest.TestCase):
    def test_panel_shows_four_decimals_and_silent_wording(self):
        here = os.path.dirname(__file__)
        webui = open(os.path.join(here, "..", "app", "webui.py"),
                     encoding="utf-8").read()
        self.assertIn("Number(a.last_rms).toFixed(4)", webui)
        self.assertIn("RMS below 0.005", webui)
        self.assertNotIn("receiving silence (RMS 0.00)", webui)
        # Full report + diagnostics report carry the proof fields.
        self.assertIn("Audio windows measured:", webui)
        self.assertIn("Audio ffmpeg alive:", webui)
        self.assertIn("windows ", webui)


if __name__ == "__main__":
    unittest.main()
