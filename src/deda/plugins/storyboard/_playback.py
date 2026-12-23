# ###################################################################################
#
# Copyright 2025 Ben Deda
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# ###################################################################################
"""Playing a cut: which frame is due, and keeping the sound in step with it.

The clock is the wall clock. The sound is written ahead in small pieces from the same position, so the picture may
skip frames when the computer is busy but never drifts away from the sound.
"""
from __future__ import annotations

import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np
from PySide6 import QtCore

from ._audio import CHANNELS, SAMPLE_RATE, mix_audio
from ._model import Cut
from ._multimedia import audio_format, load_multimedia

if TYPE_CHECKING:
    from PySide6 import QtMultimedia

__all__ = ['PlayRange', 'Player', 'open_audio_sink']

log = logging.getLogger(__name__)

#: Sound held ready by the device. Long enough to ride out a slow frame.
_BUFFER_SECONDS = 0.25
_SAMPLE_BYTES = CHANNELS * 2
#: Sound this far behind the clock (10 ms) means the device ran dry.
_LATE_SAMPLES = SAMPLE_RATE // 100


@dataclass(frozen=True)
class PlayRange:
    """The frames to play and where to begin.

    Attributes:
        first: First frame.
        end: Frame after the last one.
        start: Frame to begin on.
        fps: Frames per second.
        loop: Whether to continue from ``first`` after the last frame.
    """

    first: int
    end: int
    start: int
    fps: float
    loop: bool = False

    def __post_init__(self) -> None:
        if not 0 <= self.first <= self.start < self.end:
            raise ValueError(f'Nothing to play from {self.start} in {self.first} to {self.end}.')

    def frame_at(self, seconds: float) -> int | None:
        """Return the frame due after ``seconds`` of playing, or ``None`` once the range has finished."""
        frame = self.start + int(max(0.0, seconds) * self.fps + 1e-6)
        if frame < self.end:
            return frame
        return self.first + (frame - self.first) % (self.end - self.first) if self.loop else None

    def spans(self, position: int, count: int) -> list[tuple[int, int]]:
        """Return the pieces of the cut to play for the next ``count`` samples.

        Args:
            position: Samples already played since the start.
            count: Samples wanted.

        Returns:
            ``(first sample in the cut, number of samples)``. Shorter than ``count`` in total at the end of the range.
        """
        first, end = self._sample(self.first), self._sample(self.end)
        at = self._sample(self.start) + position
        pieces = []
        while count > 0:
            if at >= end:
                if not self.loop:
                    break
                at = first + (at - first) % (end - first)
            size = min(count, end - at)
            pieces.append((at, size))
            at += size
            count -= size
        return pieces

    def _sample(self, frame: int) -> int:
        return round(frame * SAMPLE_RATE / self.fps)


class Player(QtCore.QObject):
    """Plays a cut's frames in time, with its sound.

    Signals:
        frame_changed: Another frame is due.
        playing_changed: Playing started or stopped.
        message: Why there is no sound.
    """

    frame_changed = QtCore.Signal(int)
    playing_changed = QtCore.Signal(bool)
    message = QtCore.Signal(str)

    def __init__(self, parent: QtCore.QObject | None = None, clock: Callable[[], float] = time.perf_counter,
                 open_sink: Callable[[], QtMultimedia.QAudioSink | None] | None = None) -> None:
        """Create a player.

        Args:
            parent: Owner.
            clock: Returns the time in seconds.
            open_sink: Returns an audio device to write to, or ``None`` to play silently.
        """
        super().__init__(parent)
        self._clock = clock
        self._open_sink = open_sink or open_audio_sink
        self._range: PlayRange | None = None
        self._cut: Cut | None = None
        self._sounds: Mapping[str, np.ndarray] = {}
        self._sink: QtMultimedia.QAudioSink | None = None
        self._device: QtCore.QIODevice | None = None
        self._written = 0
        self._began = 0.0
        self._frame = -1
        self._timer = QtCore.QTimer(self)
        self._timer.setTimerType(QtCore.Qt.TimerType.PreciseTimer)
        self._timer.setInterval(5)
        self._timer.timeout.connect(self.tick)

    def play(self, cut: Cut, sounds: Mapping[str, np.ndarray], span: PlayRange) -> None:
        """Start playing.

        Args:
            cut: The cut. Do not change it while it plays; stop first.
            sounds: Decoded sounds by file. More may be added while playing.
            span: What to play.
        """
        self.stop()
        self._cut, self._sounds, self._range = cut, sounds, span
        self._written, self._frame = 0, -1
        if cut.audio:
            self._sink = self._open_sink()
            self._device = self._sink.start() if self._sink is not None else None
            if self._device is None:
                self._close_sink()
                self.message.emit('No audio output is available, so this plays without sound.')
        self._began = self._clock()
        self._timer.start()
        self.playing_changed.emit(True)
        self.tick()

    @property
    def playing(self) -> bool:
        """``True`` while playing."""
        return self._range is not None

    def stop(self) -> None:
        """Stop playing. Does nothing if already stopped."""
        if self._range is None:
            return
        self._timer.stop()
        self._range = self._cut = None
        self._sounds = {}
        self._close_sink()
        self.playing_changed.emit(False)

    def tick(self) -> None:
        """Send the sound that fits in the device's buffer and announce a new frame if one is due."""
        if self._range is None:
            return
        seconds = self._clock() - self._began
        self._feed(seconds)
        frame = self._range.frame_at(seconds)
        if frame is None:
            self.stop()
        elif frame != self._frame:
            self._frame = frame
            self.frame_changed.emit(frame)

    def _close_sink(self) -> None:
        if self._sink is not None:
            self._sink.stop()
        self._sink = self._device = None

    def _feed(self, seconds: float) -> None:
        if self._device is None:
            return
        # If the device ran dry, skip what should already have been heard instead of playing it late.
        due = int(seconds * SAMPLE_RATE)
        if due - self._written > _LATE_SAMPLES:
            self._written = due
        count = self._sink.bytesFree() // _SAMPLE_BYTES
        pieces = [mix_audio(self._cut, self._sounds, start, size)
                  for start, size in self._range.spans(self._written, count)]
        if pieces:
            sent = self._device.write(np.concatenate(pieces).tobytes())
            self._written += max(0, sent) // _SAMPLE_BYTES


def open_audio_sink() -> QtMultimedia.QAudioSink | None:
    """Return a sink on the default audio device, or ``None`` if there is none that takes our format."""
    multimedia = load_multimedia()
    if multimedia is None:
        return None
    device = multimedia.QMediaDevices.defaultAudioOutput()
    wanted = audio_format(multimedia, SAMPLE_RATE, CHANNELS)
    if device.isNull() or not device.isFormatSupported(wanted):
        log.warning('No usable audio output device')
        return None
    sink = multimedia.QAudioSink(device, wanted)
    sink.setBufferSize(int(_BUFFER_SECONDS * SAMPLE_RATE) * _SAMPLE_BYTES)
    return sink
