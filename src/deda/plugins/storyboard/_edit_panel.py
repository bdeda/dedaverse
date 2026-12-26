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
"""The panel that edits the selected shot or sound by value."""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from PySide6 import QtCore, QtWidgets

from ._audio import follow_shots, get_audio_clip, remove_audio_clip, update_audio_clip
from ._model import AUDIO_KINDS, CURVES, DURATIONAL_TRANSITIONS, TRANSITION_KINDS, Cut, Transition
from ._timeline import max_transition_frames, merge_shots, set_shot_duration, set_transition, shot_ranges, split_shot
from ._timeline_edit import free_shot_id

__all__ = ['EditPanel']

_DEFAULT_TRANSITION = 12


class EditPanel(QtWidgets.QWidget):
    """Length, transition, split and merge for a shot; level, kind and removal for a sound.

    Signals:
        edited: The edited cut and a short description.
        message: Why an edit was refused.
    """

    edited = QtCore.Signal(object, str)
    message = QtCore.Signal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.follow = True
        self._cut: Cut | None = None
        self._selection = ('', '')
        self._playhead = 0
        self._filling = False
        self._build_shot()
        self._build_sound()
        self._hint = QtWidgets.QLabel('Click a shot or a sound on the timeline to edit it.')
        self._hint.setWordWrap(True)
        column = QtWidgets.QVBoxLayout(self)
        for widget in (self._hint, self._shot_box, self._sound_box):
            column.addWidget(widget)
        column.addStretch(1)
        self.set_state(None, '', '', 0)

    def set_playhead(self, frame: int) -> None:
        """Tell the panel where a split would happen."""
        self._playhead = frame

    def set_state(self, cut: Cut | None, kind: str, item_id: str, playhead: int) -> None:
        """Show an item of a cut. A plate or take shows nothing to edit here."""
        self._cut, self._selection, self._playhead = cut, (kind, item_id), playhead
        shot = cut is not None and kind == 'shot'
        sound = cut is not None and kind == 'audio'
        self._shot_box.setVisible(shot)
        self._sound_box.setVisible(sound)
        self._hint.setVisible(not shot and not sound)
        self._filling = True
        if shot:
            self._fill_shot(item_id)
        elif sound:
            clip = get_audio_clip(cut, item_id)
            self._sound_box.setTitle(clip.file.rpartition('/')[2])
            self._gain.setValue(clip.gain_db)
            self._kind.setCurrentText(clip.kind)
        self._filling = False

    def _apply(self, change: Callable[[Cut], object], label: str) -> None:
        """Make a change to a copy of the cut and announce it, or say why it was refused."""
        if self._filling or self._cut is None:
            return
        after = self._cut.copy()
        try:
            change(after)
        except ValueError as err:
            self.message.emit(str(err))
            self.set_state(self._cut, *self._selection, self._playhead)
            return
        if self.follow and self._selection[0] == 'shot':
            follow_shots(self._cut, after)
        self.edited.emit(after, label)

    def _build_shot(self) -> None:
        self._shot_box = QtWidgets.QGroupBox()
        form = QtWidgets.QFormLayout(self._shot_box)
        self._length = _spin(1, 999999, ' fr')
        self._length.valueChanged.connect(
            lambda value: self._apply(lambda cut: set_shot_duration(cut, self._selection[1], value), 'Change length'))
        form.addRow('Length', self._length)
        self._transition = QtWidgets.QComboBox()
        self._transition.addItems(TRANSITION_KINDS)
        self._transition.currentTextChanged.connect(self._on_transition)
        form.addRow('Transition in', self._transition)
        self._frames = _spin(1, 999999, ' fr')
        self._frames.valueChanged.connect(lambda value: self._change_transition(frames=value))
        form.addRow('Over', self._frames)
        self._curve = QtWidgets.QComboBox()
        self._curve.addItems(CURVES)
        self._curve.currentTextChanged.connect(lambda curve: self._change_transition(curve=curve))
        form.addRow('Curve', self._curve)
        self._split = QtWidgets.QPushButton('Split at playhead')
        self._split.clicked.connect(self._on_split)
        form.addRow(self._split)
        self._merge = QtWidgets.QPushButton('Merge with next shot')
        self._merge.clicked.connect(self._on_merge)
        form.addRow(self._merge)

    def _build_sound(self) -> None:
        self._sound_box = QtWidgets.QGroupBox()
        form = QtWidgets.QFormLayout(self._sound_box)
        self._gain = QtWidgets.QDoubleSpinBox()
        self._gain.setRange(-60.0, 12.0)
        self._gain.setSuffix(' dB')
        self._gain.setKeyboardTracking(False)
        self._gain.valueChanged.connect(lambda value: self._apply(
            lambda cut: update_audio_clip(cut, self._selection[1], gain_db=value), 'Change level'))
        form.addRow('Level', self._gain)
        self._kind = QtWidgets.QComboBox()
        self._kind.addItems(AUDIO_KINDS)
        self._kind.currentTextChanged.connect(lambda kind: self._apply(
            lambda cut: update_audio_clip(cut, self._selection[1], kind=kind), 'Change kind'))
        form.addRow('Kind', self._kind)
        self._remove = QtWidgets.QPushButton('Remove from cut')
        self._remove.clicked.connect(lambda: self._apply(
            lambda cut: remove_audio_clip(cut, self._selection[1]), 'Remove sound'))
        form.addRow(self._remove)

    def _change_transition(self, **changes) -> None:
        self._apply(lambda cut: set_transition(
            cut, self._selection[1], replace(cut.get_shot(self._selection[1]).transition_in, **changes)),
            'Change transition')

    def _fill_shot(self, shot_id: str) -> None:
        shot, index = self._cut.get_shot(shot_id), self._cut.index_of(shot_id)
        transition, longest = shot.transition_in, max_transition_frames(self._cut, index)
        lasting = transition.kind in DURATIONAL_TRANSITIONS
        self._shot_box.setTitle(shot_id)
        self._length.setValue(shot.duration)
        self._transition.setEnabled(index > 0)
        self._transition.setCurrentText(transition.kind)
        self._frames.setEnabled(lasting)
        self._frames.setMaximum(max(1, longest))
        self._frames.setValue(max(1, transition.frames))
        self._curve.setEnabled(lasting)
        self._curve.setCurrentText(transition.curve)
        self._merge.setEnabled(index + 1 < len(self._cut.shots))

    def _on_merge(self) -> None:
        index = self._cut.index_of(self._selection[1])
        self._apply(lambda cut: merge_shots(cut, cut.shots[index].id, cut.shots[index + 1].id), 'Merge shots')

    def _on_split(self) -> None:
        shot_id = self._selection[1]
        start = next(covered.start for covered in shot_ranges(self._cut) if covered.shot.id == shot_id)
        self._apply(lambda cut: split_shot(cut, shot_id, self._playhead - start, free_shot_id(cut, shot_id)),
                    'Split shot')

    def _on_transition(self, kind: str) -> None:
        if self._filling:
            return
        shot_id = self._selection[1]
        frames = 0
        if kind in DURATIONAL_TRANSITIONS:
            now = self._cut.get_shot(shot_id).transition_in.frames
            longest = max_transition_frames(self._cut, self._cut.index_of(shot_id))
            frames = max(1, min(now or _DEFAULT_TRANSITION, longest))
        self._apply(lambda cut: set_transition(cut, shot_id, Transition(
            kind=kind, frames=frames, curve=cut.get_shot(shot_id).transition_in.curve)), 'Change transition')


def _spin(low: int, high: int, suffix: str) -> QtWidgets.QSpinBox:
    spin = QtWidgets.QSpinBox()
    spin.setRange(low, high)
    spin.setSuffix(suffix)
    # Only act on a finished number, not on every digit typed.
    spin.setKeyboardTracking(False)
    return spin
