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
"""The dialog that starts a cut from a script."""
from __future__ import annotations

from pathlib import Path

from PySide6 import QtWidgets

from ._new_cut import SCRIPT_EXTENSIONS, create_cut, next_sequence_name, read_script
from ._script import Script, cut_from_script
from ._timeline import frames_to_timecode

__all__ = ['NewCutDialog']

_FRAME_RATES = (23.976, 24.0, 25.0, 29.97, 30.0, 48.0, 50.0, 60.0)
_SCRIPTS = f'Scripts ({" ".join("*" + ext for ext in SCRIPT_EXTENSIONS)})'
_SIZES = ((1920, 1080), (2048, 858), (3840, 2160), (1080, 1920))


class NewCutDialog(QtWidgets.QDialog):
    """Ask for a script, project folder, sequence, frame rate and size, and save the rough cut.

    It shows how many shots the script gives before anything is written. After it is accepted, :attr:`path` is the
    saved cut. A problem is shown in the dialog, which stays open.
    """

    def __init__(self, project_root: Path | None, parent: QtWidgets.QWidget | None = None) -> None:
        """Build the dialog.

        Args:
            project_root: The project to start in, or ``None`` to let the artist choose a folder.
            parent: The window that opens it.
        """
        super().__init__(parent)
        self.path: Path | None = None
        self._script: Script | None = None
        self._suggested = ''
        self.setWindowTitle('New cut from script')
        self.setMinimumWidth(560)
        form = QtWidgets.QFormLayout()
        self.script = QtWidgets.QLineEdit()
        self.script.editingFinished.connect(self._read)
        form.addRow('Script', self._with_browse(self.script, 'Choose script', self._choose_script))
        self.root = QtWidgets.QLineEdit()
        self.root.editingFinished.connect(self._suggest_name)
        form.addRow('Project folder', self._with_browse(self.root, 'Choose project folder', self._choose_root))
        self.sequence = QtWidgets.QLineEdit()
        self.sequence.textChanged.connect(self._refresh)
        form.addRow('Sequence', self.sequence)
        self.fps = QtWidgets.QComboBox()
        for rate in _FRAME_RATES:
            self.fps.addItem(f'{rate:g} fps', rate)
        self.fps.setCurrentIndex(_FRAME_RATES.index(24.0))
        self.fps.currentIndexChanged.connect(self._refresh)
        form.addRow('Frame rate', self.fps)
        self.size_box = QtWidgets.QComboBox()
        for width, height in _SIZES:
            self.size_box.addItem(f'{width} x {height}', (width, height))
        form.addRow('Frame size', self.size_box)
        self.summary = QtWidgets.QLabel()
        self.summary.setWordWrap(True)
        self.buttons = QtWidgets.QDialogButtonBox(QtWidgets.QDialogButtonBox.StandardButton.Cancel)
        self.create = self.buttons.addButton('Create cut', QtWidgets.QDialogButtonBox.ButtonRole.AcceptRole)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        column = QtWidgets.QVBoxLayout(self)
        column.addLayout(form)
        column.addWidget(self.summary)
        column.addWidget(self.buttons)
        if project_root is not None:
            self.root.setText(str(project_root))
        self._suggest_name()

    def accept(self) -> None:
        """Save the cut and close, or show why it could not be saved."""
        self._read()
        if self._script is None:
            return
        width, height = self.size_box.currentData()
        try:
            self.path = create_cut(self.root.text().strip(), self.sequence.text().strip(), self._script,
                                   self.fps.currentData(), width, height)
        except (OSError, ValueError) as err:
            self.summary.setText(str(err))
            return
        super().accept()

    def _choose_root(self) -> None:
        folder = QtWidgets.QFileDialog.getExistingDirectory(self, 'Project folder', self.root.text())
        if folder:
            self.root.setText(folder)
            self._suggest_name()

    def _choose_script(self) -> None:
        start = self.script.text() or self.root.text()
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Script', start, _SCRIPTS)
        if path:
            self.script.setText(path)
            self._read()

    def _read(self) -> None:
        """Read the script again, so the cut matches the file as it is now."""
        self._script = None
        path = self.script.text().strip()
        problem = ''
        if path:
            try:
                self._script = read_script(path)
            except (OSError, ValueError) as err:
                problem = str(err)
        self._refresh()
        if problem:
            self.summary.setText(problem)

    def _refresh(self) -> None:
        ready = self._script is not None and self.root.text().strip() and self.sequence.text().strip()
        self.create.setEnabled(bool(ready))
        if self._script is None:
            self.summary.setText('Choose a script in Fountain or plain text. Each scene becomes one shot.')
            return
        fps = self.fps.currentData()
        cut = cut_from_script(self._script, 'preview', fps)
        self.summary.setText(f'{len(cut.shots)} scene(s), one shot each, about '
                             f'{frames_to_timecode(cut.duration, fps)}. You can split and retime shots afterwards.')

    def _suggest_name(self) -> None:
        """Offer the next free sequence name, unless the artist typed one."""
        if self.root.text().strip() and self.sequence.text() == self._suggested:
            self._suggested = next_sequence_name(self.root.text().strip())
            self.sequence.setText(self._suggested)
        self._refresh()

    def _with_browse(self, field: QtWidgets.QLineEdit, name: str, slot) -> QtWidgets.QWidget:
        body = QtWidgets.QWidget()
        row = QtWidgets.QHBoxLayout(body)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(field, 1)
        button = QtWidgets.QPushButton('Browse...')
        button.setAccessibleName(name)
        # Otherwise Enter in a field would press it.
        button.setAutoDefault(False)
        button.clicked.connect(lambda _checked=False: slot())
        row.addWidget(button)
        return body
