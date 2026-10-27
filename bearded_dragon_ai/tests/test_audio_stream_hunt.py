"""Audio-track hunt (v1.12.62): the silent first track.

A camera feed can carry more than one audio track, and the
first is not always the microphone — a silent placeholder can
sit in front of the real mic track. Before v1.12.62 the
audio-only listener decoded track 0 (``-map 0:a:0``) forever:
on such a feed it reported "silent" for good, even though the
sound was right there on the next track (proven against the
shipped command + RMS math with a synthetic two-track file:
track 0 measured RMS 0.0000, track 1 measured 0.0884).

These tests pin the hunt with fake processes only — no
camera, no network, no real ffmpeg:

- a track that produces nothing but near-silence for the
  whole hunt window (and never anything louder) is abandoned
  for the next track, up to track 3;
- after the last track the listener settles back on track 0
  and stops hunting (bounded — no respawn loop);
- a hunted-to track that does not exist (ffmpeg's "matches
  no streams") falls back to track 0 WITHOUT recording the
  no-track error — that verdict belongs to track 0's cycle;
- a track that produces even one non-silent window is
  locked in and never abandoned.

Privacy is unchanged: samples are measured and discarded;
nothing here records, stores or plays audio.
"""
import io
import os
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "app"))

from rtsp_audio_source import RtspAudioSource, build_audio_cmd  # noqa: E402

RTSP_URL = "rtsp://user:pass@192.0.2.3:554/stream"


def silent_pcm(seconds=1):
    """float32-LE PCM of pure silence."""
    return struct.pack("<8000f", *([0.0] * 8000 * seconds))


def loud_pcm(seconds=1):
    """float32-LE PCM at RMS 0.5, well above the 0.08 threshold."""
    return struct.pack("<8000f", *([0.5] * 8000 * seconds))


class _ThrottleReader:
    """File-like: hands out one chunk per delay until killed."""

    def __init__(self, proc, chunk, delay):
        self._proc = proc
        self._chunk = chunk
        self._delay = delay

    def read(self, size=-1):
        if self._proc.killed:
            return b""
        time.sleep(self._delay)
        if self._proc.killed:
            return b""
        return self._chunk


class StreamProc:
    """Proc-like that streams the same PCM chunk until killed."""

    def __init__(self, chunk, delay=0.005):
        self.killed = False
        self.stdout = _ThrottleReader(self, chunk, delay)
        self.stderr = io.BytesIO(b"")

    def poll(self):
        return 0 if self.killed else None

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


class ExitProc:
    """Proc-like that has already exited, with canned stderr."""

    def __init__(self, stderr_bytes=b""):
        self.stdout = io.BytesIO(b"")
        self.stderr = io.BytesIO(stderr_bytes)
        self.killed = False

    def poll(self):
        return 0

    def kill(self):
        self.killed = True

    def wait(self, timeout=None):
        return 0


def cmd_track_index(cmd):
    for i, part in enumerate(cmd):
        if part == "-map" and i + 1 < len(cmd):
            spec = cmd[i + 1]
            if spec.startswith("0:a:"):
                return int(spec.split(":")[2])
    return None


class SpawnLog:
    """_spawn hook: builds a proc per audio-track index."""

    def __init__(self, makers, default=None):
        self.cmds = []
        self.makers = makers
        self.default = default

    def __call__(self, cmd):
        self.cmds.append(list(cmd))
        index = cmd_track_index(cmd)
        maker = self.makers.get(index, self.default)
        if maker is None:
            raise AssertionError(f"no fake proc for track {index}")
        return maker()

    def indexes(self):
        return [cmd_track_index(c) for c in self.cmds]


def wait_until(pred, timeout=20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


class BuildCmdTrackTests(unittest.TestCase):
    def test_default_maps_first_track(self):
        self.assertIn("0:a:0", build_audio_cmd(RTSP_URL))

    def test_stream_index_maps_that_track(self):
        cmd = build_audio_cmd(RTSP_URL, stream_index=2)
        self.assertIn("0:a:2", cmd)
        self.assertNotIn("0:a:0", cmd)


class HuntTests(unittest.TestCase):
    def make_source(self, spawn):
        return RtspAudioSource(
            RTSP_URL, _spawn=spawn, reconnect_delay_s=0.05,
            hunt_after_silent_windows=4)

    def test_hunts_from_silent_track_to_loud_track(self):
        spawn = SpawnLog({
            0: lambda: StreamProc(silent_pcm(1)),
            1: lambda: StreamProc(loud_pcm(1)),
        })
        src = self.make_source(spawn)
        self.assertTrue(src.start())
        try:
            self.assertTrue(
                wait_until(lambda: src.audio_stream_index == 1),
                "listener never moved to track 1")
            self.assertTrue(
                wait_until(lambda: src.audio_stream_locked),
                "loud track was never locked in")
            self.assertTrue(
                wait_until(lambda: src.poll_audio()),
                "no spike was measured on the loud track")
            self.assertEqual(spawn.indexes(), [0, 1])
            self.assertEqual(src.audio_status, "listening")
        finally:
            src.stop()

    def test_all_tracks_silent_settles_back_on_first(self):
        spawn = SpawnLog({}, default=lambda: StreamProc(silent_pcm(1)))
        src = self.make_source(spawn)
        self.assertTrue(src.start())
        try:
            self.assertTrue(
                wait_until(lambda: src._hunt_exhausted
                           and src.audio_stream_index == 0),
                "hunt never exhausted back onto track 0")
            self.assertTrue(
                wait_until(lambda: spawn.indexes() == [0, 1, 2, 3, 0]),
                "listener never respawned on track 0")
            count = len(spawn.cmds)
            time.sleep(1.5)
            self.assertEqual(len(spawn.cmds), count,
                             "listener kept respawning after the hunt")
            self.assertTrue(
                wait_until(lambda: src.audio_status == "silent"),
                "settled listener never reached the silent status")
        finally:
            src.stop()

    def test_missing_hunted_track_falls_back_without_error(self):
        spawn = SpawnLog({
            0: lambda: StreamProc(silent_pcm(1)),
            1: lambda: ExitProc(
                b"Stream map '0:a:1' matches no streams\n"),
        })
        src = self.make_source(spawn)
        self.assertTrue(src.start())
        try:
            self.assertTrue(
                wait_until(lambda: src._hunt_exhausted
                           and src.audio_stream_index == 0),
                "listener never fell back to track 0")
            self.assertTrue(
                wait_until(lambda: spawn.indexes() == [0, 1, 0]),
                "listener never respawned on track 0")
            self.assertFalse(src._no_track)
            self.assertIsNone(src.last_error)
        finally:
            src.stop()

    def test_loud_first_track_is_never_abandoned(self):
        spawn = SpawnLog({}, default=lambda: StreamProc(loud_pcm(1)))
        src = self.make_source(spawn)
        self.assertTrue(src.start())
        try:
            self.assertTrue(
                wait_until(lambda: src.audio_stream_locked),
                "loud first track was never locked in")
            time.sleep(1.5)
            self.assertEqual(spawn.indexes(), [0])
            self.assertEqual(src.audio_stream_index, 0)
        finally:
            src.stop()


if __name__ == "__main__":
    unittest.main()
