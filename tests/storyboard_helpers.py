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
"""Builders shared by the storyboard tests."""
import enum
import wave
from types import SimpleNamespace

import numpy as np
from PySide6 import QtCore

from deda.plugins.storyboard import Cut, Plate, ShotSpec, StageTake, Transition


def make_cut(durations=(48, 72, 24), transitions=None) -> Cut:
    """A cut of shots SH0010, SH0020 ... with one plate each at frame 0."""
    cut = Cut(sequence='SQ010', fps=24)
    for position, duration in enumerate(durations):
        shot_id = f'SH{(position + 1) * 10:04d}'
        shot = ShotSpec(id=shot_id, duration=duration)
        shot.plates.append(Plate(id=f'p{position}', file=f'Sequences/SQ010/{shot_id}/boards/{shot_id}_boards_a_v001.png'))
        cut.shots.append(shot)
    for index, transition in (transitions or {}).items():
        cut.shots[index].transition_in = transition
    return cut


def make_take(take_id='t1', stage='final', status='candidate', **kwargs) -> StageTake:
    return StageTake(id=take_id, stage=stage, file=f'Sequences/SQ010/SH0010/{stage}/{take_id}.mp4', status=status, **kwargs)


def dissolve(frames: int) -> Transition:
    return Transition(kind='dissolve', frames=frames)


def make_wav(path, seconds=1.0, level=8000, rate=48000):
    """Write a stereo WAV of constant level, so a mix can be checked by value."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.full((int(seconds * rate), 2), level, dtype='<i2').tobytes())
    return path


class FakeDecoder(QtCore.QObject):
    """Stands in for QAudioDecoder with 48 kHz stereo WAV files, so tests run where QtMultimedia cannot be loaded.

    Like the real one it reports a bad file from inside ``start()``, delivers sound in pieces, and works only once.
    """

    bufferReady = QtCore.Signal()
    finished = QtCore.Signal()
    error_signal = QtCore.Signal(int)
    Error = enum.Enum('Error', ['NoError', 'FormatError'])

    def __init__(self):
        super().__init__()
        self._pieces, self._error, self._path = [], self.Error.NoError, ''
        self.error = _CallableSignal(self.error_signal, lambda: self._error)
        self._timer = QtCore.QTimer(self)
        self._timer.timeout.connect(self._step)

    def setAudioFormat(self, _format):
        pass

    def setSource(self, url):
        self._path = url.toLocalFile()

    def errorString(self):
        return 'Could not open file'

    def start(self):
        try:
            with wave.open(self._path) as handle:
                data = handle.readframes(handle.getnframes())
        except (wave.Error, EOFError):
            self._error = self.Error.FormatError
            self.error_signal.emit(1)
            return
        self._waiting = [data[at:at + 40000] for at in range(0, len(data), 40000)]
        self._timer.start(0)

    def stop(self):
        self._timer.stop()

    def bufferAvailable(self):
        return bool(self._pieces)

    def read(self):
        piece = self._pieces.pop(0)
        return SimpleNamespace(constData=lambda: memoryview(piece))

    def _step(self):
        if self._waiting:
            self._pieces.append(self._waiting.pop(0))
            self.bufferReady.emit()
        else:
            self._timer.stop()
            self.finished.emit()


class _CallableSignal:
    """QAudioDecoder.error is both a signal and a method."""

    def __init__(self, signal, call):
        self._call, self.connect = call, signal.connect

    def __call__(self):
        return self._call()


def fake_multimedia(**changes):
    """A stand-in for the QtMultimedia module."""
    audio = type('QAudioFormat', (), {'SampleFormat': SimpleNamespace(Int16=1), 'setSampleRate': lambda *_: None,
                                      'setChannelCount': lambda *_: None, 'setSampleFormat': lambda *_: None})
    return SimpleNamespace(**{'QAudioDecoder': FakeDecoder, 'QAudioFormat': audio, **changes})
