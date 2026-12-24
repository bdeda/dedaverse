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
"""Decoding sound files in the background, once each."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import numpy as np
from PySide6 import QtCore

from ._audio import CHANNELS, SAMPLE_RATE, envelope
from ._multimedia import audio_format, load_multimedia
from ._store import resolve_media_path

if TYPE_CHECKING:
    from PySide6 import QtMultimedia

__all__ = ['SoundLibrary']

log = logging.getLogger(__name__)


class SoundLibrary(QtCore.QObject):
    """Decoded sounds of the open project, by project-relative path.

    Files are decoded one at a time, each by a new ``QAudioDecoder``, because a decoder returns nothing for a second
    file (seen with Qt 6.12). Decoders have no Qt parent and are released from the event loop. Deleting them with
    ``deleteLater`` crashed Qt when a project was closed while they were waiting to be deleted.

    Signals:
        ready: A file was decoded and is now in :attr:`sounds`.
        failed: A file could not be decoded: the file and why.
    """

    ready = QtCore.Signal(str)
    failed = QtCore.Signal(str, str)

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._root: Path | None = None
        #: Decoded sounds. Entries are added as files finish.
        self.sounds: dict[str, np.ndarray] = {}
        #: Waveform levels for the files in :attr:`sounds`.
        self.envelopes: dict[str, np.ndarray] = {}
        self._errors: dict[str, str] = {}
        self._queue: list[str] = []
        self._current: str | None = None
        self._parts: list[np.ndarray] = []
        self._decoder: QtMultimedia.QAudioDecoder | None = None

    def close(self) -> None:
        """Stop decoding and drop everything."""
        self._release()
        for known in (self.sounds, self.envelopes, self._errors, self._queue, self._parts):
            known.clear()
        self._root = None

    def open(self, project_root: str | Path) -> None:
        """Use another project. The sounds of the last one are dropped."""
        self.close()
        self._root = Path(project_root)

    def request(self, file: str) -> None:
        """Decode a file unless that is done, waiting or has failed before. Does nothing without a project."""
        if self._root is None or file in self.sounds or file in self._errors or file in self._queue \
                or file == self._current:
            return
        try:
            problem = '' if resolve_media_path(self._root, file).is_file() else 'the file is missing'
        except ValueError as err:
            problem = str(err)
        if not problem and load_multimedia() is None:
            problem = 'sound is not supported on this computer (QtMultimedia cannot be loaded)'
        if problem:
            self._fail(file, problem)
            return
        self._queue.append(file)
        self._start_next()

    def _fail(self, file: str, problem: str) -> None:
        log.error(f'Cannot read sound {file}: {problem}')
        self._errors[file] = problem
        self.failed.emit(file, problem)

    def _on_error(self) -> None:
        # Being queued, this can arrive after the library moved on to a decoder that has no error.
        if self._decoder is not None and self._decoder.error() != self._decoder.Error.NoError:
            file, problem = self._current, self._decoder.errorString() or 'it cannot be decoded'
            self._release()
            self._fail(file, problem)
            self._start_next()

    def _on_finished(self) -> None:
        self._read()
        file, parts = self._current, self._parts
        self._release()
        if parts:
            self.sounds[file] = np.concatenate(parts)
            self.envelopes[file] = envelope(self.sounds[file])
            self.ready.emit(file)
        else:
            self._fail(file, 'it holds no sound')
        self._start_next()

    def _read(self) -> None:
        while self._decoder.bufferAvailable():
            data = np.frombuffer(bytes(self._decoder.read().constData()), dtype=np.int16)
            self._parts.append(data.reshape(-1, CHANNELS))

    def _release(self) -> None:
        """Let go of the decoder. This may run inside one of its signals, so it is destroyed a little later."""
        decoder, self._decoder, self._current, self._parts = self._decoder, None, None, []
        if decoder is not None:
            decoder.blockSignals(True)
            decoder.stop()
            QtCore.QTimer.singleShot(0, lambda: decoder)

    def _start_next(self) -> None:
        if self._decoder is not None or not self._queue:
            return
        self._current = self._queue.pop(0)
        multimedia = load_multimedia()
        self._decoder = multimedia.QAudioDecoder()
        self._decoder.setAudioFormat(audio_format(multimedia, SAMPLE_RATE, CHANNELS))
        self._decoder.setSource(QtCore.QUrl.fromLocalFile(str(resolve_media_path(self._root, self._current))))
        self._decoder.bufferReady.connect(self._read)
        self._decoder.finished.connect(self._on_finished)
        # Queued, because a file that cannot be opened reports it from inside start().
        self._decoder.error.connect(lambda *_: self._on_error(), QtCore.Qt.ConnectionType.QueuedConnection)
        self._decoder.start()
