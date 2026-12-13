"""Wall-clock playback and the optional audio player. No display, no audio."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fa.playback import AudioPlayer, PlaybackClock


class ClockTests(unittest.TestCase):
    def test_positions_and_frames_follow_wall_time(self):
        clock = PlaybackClock(duration=10)
        clock.start(2.0, monotonic_now=100.0)
        self.assertAlmostEqual(clock.position(now=101.5), 3.5)
        self.assertEqual(clock.frame(10, 100, now=101.5), 35)
        self.assertEqual(clock.frame(10, 100, now=100.05), 20)

    def test_loop_wraps_at_the_duration(self):
        clock = PlaybackClock(duration=10)
        clock.start(9.0, monotonic_now=0.0)
        self.assertAlmostEqual(clock.position(now=2.0), 1.0)
        self.assertEqual(clock.frame(10, 100, now=12.0), 10)
        clock.set_duration(5.0)
        self.assertLess(clock.position(now=2.0), 5.0)

    def test_stop_holds_and_seek_moves_the_playhead(self):
        clock = PlaybackClock(duration=10)
        clock.start(1.0, monotonic_now=time.monotonic())
        clock.stop()
        held = clock.position()
        self.assertFalse(clock.running)
        self.assertAlmostEqual(clock.position(now=time.monotonic() + 5), held)
        self.assertAlmostEqual(clock.seek(-3), 0.0)
        self.assertAlmostEqual(clock.seek(4.5), 4.5)
        self.assertAlmostEqual(clock.frame(10, 100), 45)

    def test_start_resumes_from_a_new_position(self):
        clock = PlaybackClock(duration=10)
        clock.start(4.0, monotonic_now=50.0)
        self.assertAlmostEqual(clock.position(now=51.0), 5.0)
        clock.start(8.0, monotonic_now=51.0)
        self.assertAlmostEqual(clock.position(now=53.0), 0.0)

    def test_bad_fps_count_and_times_are_documented(self):
        clock = PlaybackClock(duration=10)
        for fps in (0, -1, 121, float("nan")):
            with self.subTest(fps=fps):
                with self.assertRaises(ValueError):
                    clock.frame(fps, 100)
        for count in (0, -5):
            with self.subTest(count=count):
                with self.assertRaises(ValueError):
                    clock.frame(30, count)
        clock.start(-4, monotonic_now=0)
        self.assertGreaterEqual(clock.position(now=0), 0.0)


class AudioPlayerTests(unittest.TestCase):
    def test_offscreen_has_no_player_and_safe_no_ops(self):
        player = AudioPlayer()
        self.assertFalse(player.available())
        self.assertTrue(player.status)
        player.play(3.0)
        player.pause()
        player.stop()
        player.set_volume(4)
        player.set_volume("bad")
        player.set_muted(True)
        self.assertTrue(player.status)

    def test_missing_track_does_not_raise(self):
        player = AudioPlayer()
        with tempfile.TemporaryDirectory() as work:
            self.assertFalse(player.load(Path(work) / "gone.wav"))
        self.assertIn("not found", player.status.lower())
        self.assertFalse(player.load(None))

    def test_volume_and_mute_are_clamped_without_a_player(self):
        player = AudioPlayer()
        player.set_volume(-2)
        self.assertEqual(player._volume, 0.0)
        player.set_volume(9)
        self.assertEqual(player._volume, 2.0)
        player.set_muted(1)
        self.assertTrue(player._muted)


if __name__ == "__main__":
    unittest.main()
