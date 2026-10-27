"""Diagnostics wording for the audio check (v1.12.62).

Before v1.12.62 the audio diagnostics check had branches for
listening / error / no_url and a fall-through that said "no
audio has arrived yet" for EVERY other status — including
"silent", where an audio track IS arriving and being
measured (it is just near-silence), and "no_audio" with a
recorded error (e.g. the stream has no audio track at all).
On a real install the panel and the diagnostics bundle then
contradicted each other in the same breath: the panel said
"receiving near-silence, not a missing track" while the
bundle said "no audio has arrived yet".

These tests pin the wording per status: silent says a track
is arriving but near-silent (with the measured RMS), a
no_audio with a recorded error quotes the error, and a
no_audio without one keeps the honest "still connecting"
line.
"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from diagnostics import run_checks  # noqa: E402


def audio_check(state):
    checks = run_checks(state)
    by_id = {c["id"]: c for c in checks}
    return by_id["audio"]


class AudioDiagnosticsWordingTests(unittest.TestCase):
    def test_silent_says_track_arriving_but_near_silence(self):
        check = audio_check({
            "audio_enabled": True, "audio_status": "silent",
            "audio_last_rms": 0.0002, "audio_windows": 238,
            "audio_ffmpeg_alive": True})
        self.assertEqual(check["status"], "warn")
        self.assertIn("near-silence", check["detail"])
        self.assertIn("0.0002", check["detail"])
        self.assertNotIn("no audio has arrived yet", check["detail"])

    def test_silent_names_the_track_when_hunted(self):
        check = audio_check({
            "audio_enabled": True, "audio_status": "silent",
            "audio_last_rms": 0.0002, "audio_stream_index": 2})
        self.assertIn("audio track 3", check["detail"])

    def test_no_audio_with_error_quotes_the_error(self):
        check = audio_check({
            "audio_enabled": True, "audio_status": "no_audio",
            "audio_error": "camera stream has no audio track — "
                           "video only, handling noises cannot "
                           "be heard"})
        self.assertEqual(check["status"], "warn")
        self.assertIn("no audio track", check["detail"])
        self.assertNotIn("no audio has arrived yet", check["detail"])

    def test_no_audio_without_error_still_says_connecting(self):
        check = audio_check({
            "audio_enabled": True, "audio_status": "no_audio"})
        self.assertEqual(check["status"], "warn")
        self.assertIn("no audio has arrived yet", check["detail"])

    def test_listening_stays_ok(self):
        check = audio_check({
            "audio_enabled": True, "audio_status": "listening",
            "audio_last_rms": 0.02})
        self.assertEqual(check["status"], "ok")


if __name__ == "__main__":
    unittest.main()
