"""Wall-clock playback and optional audio playback.

The clock is the part that matters for editing: it maps real elapsed time to a
project position, so a slow preview render drops frames instead of making the
shot play back in slow motion.  Audio is optional: QtMultimedia is imported
only when a player is needed, and every method is a safe no-op with a short
status string when no media backend or output device is available.

Only the standard library is imported at module load, so ``fa.playback`` is
safe to import in tests and on a machine without an audio device.
"""

from __future__ import annotations

import math
import os
import time
from pathlib import Path

MIN_FPS = 1.0
MAX_FPS = 120.0
MAX_VOLUME = 2.0


class PlaybackClock:
    """Map wall time to a looping project position.

    ``position`` is the authoritative value.  ``frame`` rounds that position
    to a frame index, so a slow render skips frames but keeps the shot length.
    """

    def __init__(self, duration: float = 10.0):
        self.duration = self._clean_duration(duration)
        self.running = False
        self._origin = 0.0
        self._started = 0.0
        self._paused = 0.0

    @staticmethod
    def _clean_duration(value) -> float:
        try:
            duration = float(value)
        except (TypeError, ValueError, OverflowError):
            return 10.0
        return duration if math.isfinite(duration) and duration > 0 else 10.0

    @classmethod
    def _clean_seconds(cls, value) -> float:
        try:
            seconds = float(value)
        except (TypeError, ValueError, OverflowError):
            return 0.0
        return seconds if math.isfinite(seconds) else 0.0

    def set_duration(self, duration) -> None:
        """Change the loop length, keeping the current position inside it."""
        self.duration = self._clean_duration(duration)
        if self.running:
            self.seek(self.position())

    def _wrap(self, seconds: float) -> float:
        if not math.isfinite(seconds):
            return 0.0
        position = max(0.0, seconds) % self.duration
        # A position of exactly one duration is the same as the start.
        return 0.0 if math.isclose(position, self.duration) else position

    def start(self, seconds=0.0, monotonic_now: float | None = None) -> float:
        """Start or resume playback at ``seconds`` and return that position."""
        now = time.monotonic() if monotonic_now is None else float(monotonic_now)
        self._origin = self._wrap(self._clean_seconds(seconds))
        self._started = now
        self._paused = self._origin
        self.running = True
        return self._origin

    def stop(self) -> float:
        """Pause playback at the current position and return it."""
        position = self.position()
        self.running = False
        self._paused = position
        return position

    def seek(self, seconds) -> float:
        """Move the playhead without changing the running state."""
        position = self._wrap(self._clean_seconds(seconds))
        self._paused = position
        if self.running:
            self._origin = position
            self._started = time.monotonic()
        return position

    def position(self, now: float | None = None) -> float:
        """Return the project position in seconds."""
        if not self.running:
            return self._paused
        current = time.monotonic() if now is None else float(now)
        elapsed = max(0.0, current - self._started)
        return self._wrap(self._origin + elapsed)

    def frame(self, fps, count, now: float | None = None) -> int:
        """Return the frame index at ``now`` for a shot of ``count`` frames."""
        rate = self._clean_fps(fps)
        total = self._clean_count(count)
        return int(self.position(now) * rate) % total

    @staticmethod
    def _clean_fps(value) -> float:
        try:
            rate = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Frame rate must be a number.") from exc
        if not math.isfinite(rate) or not MIN_FPS <= rate <= MAX_FPS:
            raise ValueError(f"Frame rate must be between {MIN_FPS:g} and {MAX_FPS:g}.")
        return rate

    @staticmethod
    def _clean_count(value) -> int:
        try:
            count = int(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("Frame count must be a whole number.") from exc
        if count <= 0:
            raise ValueError("Frame count must be greater than zero.")
        return count


class AudioPlayer:
    """Optional QtMultimedia player for the project's audio bed.

    Every public method is safe to call when no media backend exists.  Check
    :meth:`available` and show :attr:`status` when it is False.
    """

    def __init__(self):
        self.status = "Audio off"
        self.path: Path | None = None
        self._available = False
        self._volume = 1.0
        self._muted = False
        self._player = None
        self._output = None
        self._sources = None
        self._detect()

    def _detect(self) -> None:
        try:
            from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer  # noqa: F401
        except Exception:  # ImportError or a broken optional package
            self.status = "QtMultimedia is not installed"
            return
        if os.environ.get("QT_QPA_PLATFORM", "").split(":")[0] == "offscreen":
            self.status = "No audio device"
            return
        try:
            from PySide6.QtGui import QGuiApplication
            from PySide6.QtMultimedia import QMediaDevices

            if QGuiApplication.instance() is None:
                # No application yet; the device list cannot be queried, so
                # defer the decision until a player is created.
                self._sources = (QAudioOutput, QMediaPlayer, QMediaDevices)
                self._available = True
                self.status = "Audio ready"
                return
            if QMediaDevices.defaultAudioOutput().isNull():
                self.status = "No audio device"
                return
        except Exception:
            self.status = "No audio device"
            return
        self._sources = (QAudioOutput, QMediaPlayer, QMediaDevices)
        self._available = True
        self.status = "Audio ready"

    def available(self) -> bool:
        return self._available

    def _ensure_player(self) -> bool:
        if self._player is not None:
            return True
        if not self._available or self._sources is None:
            return False
        try:
            from PySide6.QtCore import QCoreApplication

            if QCoreApplication.instance() is None:
                self.status = "No Qt application"
                return False
            QAudioOutput, QMediaPlayer, _ = self._sources
            self._output = QAudioOutput()
            self._output.setVolume(min(1.0, self._volume))
            self._output.setMuted(self._muted)
            self._player = QMediaPlayer()
            self._player.setAudioOutput(self._output)
        except Exception as exc:  # a broken backend must not stop playback
            self.status = f"Audio unavailable: {exc}"
            self._player = self._output = None
            self._available = False
            return False
        return True

    def load(self, path) -> bool:
        """Load a local track; returns False and sets status on a bad file."""
        if not path:
            self.path = None
            self.status = "No audio track"
            return False
        source = Path(str(path)).expanduser()
        if not source.is_file():
            self.path = None
            self.status = "Track not found"
            return False
        self.path = source
        if not self._available:
            self.status = self.status or "Audio unavailable"
            return False
        if not self._ensure_player():
            return False
        try:
            from PySide6.QtCore import QUrl

            self._player.setSource(QUrl.fromLocalFile(str(source)))
        except Exception as exc:
            self.status = f"Could not load audio: {exc}"
            return False
        self.status = "Audio ready"
        return True

    def play(self, seconds=0.0) -> None:
        """Play from a project time; clamps bad times and never blocks."""
        if not self._available:
            return
        if self.path is None:
            self.status = "No audio track"
            return
        if not self._ensure_player():
            return
        try:
            position = PlaybackClock._clean_seconds(seconds)
            self._player.setPosition(int(max(0.0, position) * 1000))
            self._player.play()
        except Exception as exc:
            self.status = f"Playback failed: {exc}"

    def pause(self) -> None:
        if self._player is not None:
            try:
                self._player.pause()
            except Exception as exc:
                self.status = f"Pause failed: {exc}"

    def stop(self) -> None:
        if self._player is not None:
            try:
                self._player.stop()
            except Exception as exc:
                self.status = f"Stop failed: {exc}"

    def set_volume(self, value) -> None:
        try:
            volume = float(value)
        except (TypeError, ValueError, OverflowError):
            return
        if not math.isfinite(volume):
            return
        self._volume = min(MAX_VOLUME, max(0.0, volume))
        if self._output is not None:
            try:
                # QAudioOutput accepts 0..1; a louder project value is capped.
                self._output.setVolume(min(1.0, self._volume))
            except Exception as exc:
                self.status = f"Volume failed: {exc}"

    def set_muted(self, muted) -> None:
        self._muted = bool(muted)
        if self._output is not None:
            try:
                self._output.setMuted(self._muted)
            except Exception as exc:
                self.status = f"Mute failed: {exc}"

