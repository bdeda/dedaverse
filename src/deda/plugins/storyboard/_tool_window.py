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
"""The Storyboard Studio window: play and edit a cut with its sound, sketch over plates, and see what that affects."""
from __future__ import annotations

import logging
import re
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from deda.core import LayeredConfig

from . import _render
from ._audio import AUDIO_EXTENSIONS, add_audio_clip, import_sound, sound_frames
from ._edit_panel import EditPanel
from ._model import (AUDIO_KINDS, STAGE_BEST, STAGES, Cut, CutFormatError, Plate, ShotSpec, StageTake, new_id)
from ._new_cut import add_plates, import_plate
from ._new_cut_dialog import NewCutDialog
from ._playback import Player, PlayRange
from ._player_view import ClipReader, PlayerView
from ._revisions import (OutOfDate, import_board_image, keep_take, out_of_date, plate_sketch_path,
                         save_plate_version)
from ._sketch import (PlateSketch, SketchHistory, SketchLayer, add_layer, load_sketch, move_layer, new_sketch,
                      next_layer_name, remove_layer, replace_layer, scale_layer)
from ._sketch_canvas import TOOL_BRUSH, TOOL_ERASER, TOOL_MOVE, SketchCanvas
from ._sound_library import SoundLibrary
from ._store import load_cut, locate_cut, save_new_version
from ._timeline import EditHistory, frames_to_timecode, plate_at, plate_ranges, shot_at, shot_ranges
from ._timeline_view import TimelineView

__all__ = ['StoryboardWindow', 'describe_out_of_date']

log = logging.getLogger(__name__)

_ID = QtCore.Qt.ItemDataRole.UserRole
_SHOT = _ID + 1
_LOOPS = ('Play once', 'Loop shot', 'Loop cut')
_SOUNDS = f'Sounds ({" ".join("*" + ext for ext in AUDIO_EXTENSIONS)})'
_IMAGES = 'Images (*.png *.jpg *.jpeg *.webp *.bmp *.tif *.tiff)'


class StoryboardWindow(QtWidgets.QMainWindow):
    """Play and edit a cut, sketch over its plates and publish new plate versions.

    The picture is the centre of the window. It shows either the plate being drawn on or the frame at the playhead;
    undo and redo act on whichever is showing. The docks around it are hidden by "Focus on picture".
    """

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self._cut: Cut | None = None
        self._cut_history = EditHistory()
        self._cut_path: Path | None = None
        self._cut_changed = False
        self._root: Path | None = None
        self._sequence = ''
        self._load_image: _render.ImageLoader | None = None
        #: Sketches in progress, by plate id, so changing plates does not lose them.
        self._sketches: dict[str, SketchHistory] = {}
        self._plate_id = ''
        self._filling = False
        self._playhead = 0
        self._selection = ('', '')
        self._clips: ClipReader | None = None
        self._library = SoundLibrary(self)
        self._library.ready.connect(self._on_sound_ready)
        self._library.failed.connect(self._on_sound_failed)
        #: Sounds being decoded so they can be added to the cut: file to (start frame, kind).
        self._adding: dict[str, tuple[int, str]] = {}
        #: Flattened sketches in progress, so playing shows them: plate id to (sketch, image).
        self._flat: dict[str, tuple[PlateSketch, QtGui.QImage]] = {}

        self.canvas = SketchCanvas(self)
        self.canvas.changed.connect(self._on_sketch_changed)
        self.canvas.message.connect(self._say)
        self.view = PlayerView(self)
        self.player = Player(self)
        self.player.frame_changed.connect(self._on_player_frame)
        self.player.playing_changed.connect(lambda _on: self._refresh())
        self.player.message.connect(self._say)
        self._stack = QtWidgets.QStackedWidget()
        self._stack.addWidget(self.canvas)
        self._stack.addWidget(self.view)
        self.setCentralWidget(self._stack)
        self._build_toolbar()
        self._build_shots_dock()
        self._build_layers_dock()
        self._build_edit_dock()
        self._build_timeline_dock()
        self.resize(1440, 900)
        self._refresh()

    def apply_edit(self, cut: Cut, label: str = '') -> None:
        """Replace the cut with an edited copy, as one undo step, and show the frame at the playhead.

        Args:
            cut: The edited cut.
            label: What was done, to show the artist.
        """
        self.player.stop()
        self._cut_history.push(self._cut)
        self._replace_cut(cut)
        self.show_frame(self._playhead)
        if label:
            self._say(label)

    def closeEvent(self, event: QtGui.QCloseEvent) -> None:
        """Ask before closing with work that is not saved."""
        if self._may_discard():
            self._forget()
            event.accept()
        else:
            event.ignore()

    def new_cut(self) -> bool:
        """Ask for a script, make a rough cut from it and open it.

        Returns:
            ``False`` if it was cancelled or unsaved work was kept.
        """
        if not self._may_discard():
            return False
        dialog = NewCutDialog(self._root or _current_project_root(), self)
        if dialog.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return False
        # Unsaved work was already asked about, and the new cut is on disk.
        self._forget()
        return self.open_cut(dialog.path)

    def open_cut(self, path: str | Path) -> bool:
        """Open a cut file and show its first plate.

        Returns:
            ``False`` if the cut could not be opened (the reason is shown) or unsaved work was kept.
        """
        if not self._may_discard():
            return False
        try:
            cut = load_cut(path)
            root, sequence = locate_cut(path, _project_root_for(Path(path)))
        except (OSError, ValueError) as err:
            self._fail('Could not open the cut', err)
            return False
        self._forget()
        self._cut, self._cut_path, self._root, self._sequence = cut, Path(path), root, sequence
        self._load_image = _render.project_image_loader(root)
        self._clips = ClipReader(root)
        self._library.open(root)
        self.timeline.set_cut(cut)
        self.timeline.fit()
        for file in dict.fromkeys(clip.file for clip in cut.audio):
            self._library.request(file)
        self._fill_plates()
        first = next((plate for shot in cut.shots for plate in shot.plates), None)
        if first is not None:
            self.select_plate(first.id)
        else:
            self.show_frame(0)
        self._refresh()
        return True

    @property
    def drawing(self) -> bool:
        """``True`` while the plate being drawn on is showing, ``False`` while the cut is."""
        return self._stack.currentWidget() is self.canvas

    def redo(self) -> None:
        """Redo a stroke while drawing, or an edit of the cut otherwise."""
        if self.drawing:
            self.canvas.redo()
        else:
            self.redo_cut()

    def redo_cut(self) -> None:
        """Redo the last undone change to the cut."""
        if self._cut is not None and self._cut_history.can_redo:
            self._step_cut(self._cut_history.redo)

    def select_plate(self, plate_id: str) -> None:
        """Show a plate to draw on, with the sketch in progress on it if there is one."""
        if self._cut is None or self.canvas.busy:
            return
        self.player.stop()
        shot, plate = self._find(plate_id)
        self._plate_id = plate_id
        self._stack.setCurrentWidget(self.canvas)
        self._go_to_plate(shot, plate)
        history = self._sketches.get(plate_id)
        if history is None:
            try:
                image = self._load_image(plate.file)
                history = SketchHistory(new_sketch(plate.file, image.width(), image.height()))
            except ValueError as err:
                self.canvas.clear()
                self._refresh()
                self._say(str(err))
                return
            self._sketches[plate_id] = history
        self.canvas.set_history(history, self._load_image)

    def show_frame(self, frame: int) -> None:
        """Move the playhead and show that frame of the cut."""
        if self._cut is None or self.canvas.busy:
            return
        self._set_playhead(min(max(frame, 0), max(0, self._cut.duration - 1)))
        if self.drawing:
            self._stack.setCurrentWidget(self.view)
            self._refresh()
        self.view.show_frame(self._cut, self._playhead, self._stage.currentData(), self._plate_image, self._clips)

    def toggle_play(self) -> None:
        """Play from the playhead, or stop."""
        if self.player.playing:
            self.player.stop()
            return
        if self._cut is None or not self._cut.duration or self.canvas.busy:
            return
        first, end = 0, self._cut.duration
        mode = self._loop.currentIndex()
        if mode == 1:
            covered = shot_at(self._cut, self._playhead)
            first, end = covered.start, covered.end
        start = self._playhead if mode or self._playhead < end - 1 else first
        self.show_frame(start)
        self.player.play(self._cut, self._library.sounds, PlayRange(first, end, start, self._cut.fps, bool(mode)))

    def undo(self) -> None:
        """Undo a stroke while drawing, or an edit of the cut otherwise."""
        if self.drawing:
            self.canvas.undo()
        else:
            self.undo_cut()

    def _add_image(self) -> None:
        shot, _ = self._find(self._plate_id)
        source, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Add image layer', str(self._root), _IMAGES)
        if not source:
            return
        try:
            size = _render.read_image(source).size()
            file = import_board_image(self._root, self._sequence, shot.id, source)
        except (OSError, ValueError) as err:
            self._fail('Could not add the image', err)
            return
        sketch = self.canvas.sketch
        scale = min(0.7 * sketch.width / size.width(), 0.7 * sketch.height / size.height())
        layer = SketchLayer(id=new_id('layer'), name=Path(source).stem[:32], file=file, width=size.width(),
                            height=size.height(), scale=scale, x=(sketch.width - size.width() * scale) / 2,
                            y=(sketch.height - size.height() * scale) / 2)
        self._insert(layer)
        self._tools[TOOL_MOVE].trigger()

    def _add_plates(self) -> None:
        """Choose images and add them to the shot at the playhead, in the order of their names."""
        shot = shot_at(self._cut, self._playhead).shot
        sources, _ = QtWidgets.QFileDialog.getOpenFileNames(self, f'Add images to {shot.id}', str(self._root), _IMAGES)
        if not sources:
            return
        cut = self._cut.copy()
        try:
            # Check that there is room and that every image can be read before copying any of them.
            add_plates(self._cut.copy(), shot.id, sources)
            for source in sources:
                _render.read_image(source)
            files = [import_plate(self._root, self._sequence, shot.id, source)
                     for source in sorted(sources, key=_natural_order)]
            plates = add_plates(cut, shot.id, files)
        except (OSError, ValueError) as err:
            self._fail('Could not add the images', err)
            return
        self.apply_edit(cut, f'Added {len(plates)} plate(s) to {shot.id}')
        self.show_frame(next(item.start for item in shot_ranges(cut) if item.shot.id == shot.id) + plates[0].start)

    def _add_sound(self, kind: str) -> None:
        source, _ = QtWidgets.QFileDialog.getOpenFileName(self, f'Add {kind}', str(self._root), _SOUNDS)
        if not source:
            return
        try:
            file = import_sound(self._root, self._sequence, source)
        except (OSError, ValueError) as err:
            self._fail('Could not add the sound', err)
            return
        self._adding[file] = (self._playhead, kind)
        if file in self._library.sounds:
            self._on_sound_ready(file)
        else:
            self._library.request(file)

    def _add_sketch_layer(self) -> None:
        self._insert(SketchLayer(id=new_id('layer'), name=next_layer_name(self.canvas.sketch)))

    def _build_edit_dock(self) -> None:
        self._edit = EditPanel()
        self._edit.edited.connect(self._on_edited)
        self._edit.message.connect(self._say)
        self._edit_dock = self._dock('Edit', self._edit, QtCore.Qt.DockWidgetArea.RightDockWidgetArea)
        self.tabifyDockWidget(self._layers_dock, self._edit_dock)
        self._layers_dock.raise_()

    def _build_layers_dock(self) -> None:
        body = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(body)
        self._layers = QtWidgets.QListWidget()
        self._layers.currentItemChanged.connect(self._on_layer_selected)
        self._layers.itemChanged.connect(self._on_layer_item_changed)
        column.addWidget(self._layers, 1)

        self._opacity = _slider(0, 100, 'Layer opacity')
        self._opacity.valueChanged.connect(self._on_opacity)
        self._scale = _slider(5, 400, 'Layer size')
        self._scale.valueChanged.connect(self._on_scale)
        for slider in (self._opacity, self._scale):
            slider.sliderPressed.connect(self._end_merge)
            slider.sliderReleased.connect(self._end_merge)
        form = QtWidgets.QFormLayout()
        form.addRow('Opacity', self._opacity)
        form.addRow('Size', self._scale)
        column.addLayout(form)

        grid = QtWidgets.QGridLayout()
        self._add_sketch = _button('Add sketch', self._add_sketch_layer)
        self._add_image_button = _button('Add image...', self._add_image)
        self._up = _button('Move up', lambda: self._shift(1))
        self._down = _button('Move down', lambda: self._shift(-1))
        self._delete = _button('Delete layer', self._delete_layer)
        self._reopen = _button('Reopen layers', self._reopen_layers)
        self._reopen.setToolTip('Continue from the layers saved with this plate version')
        for index, button in enumerate((self._add_sketch, self._add_image_button, self._up, self._down, self._delete,
                                        self._reopen)):
            grid.addWidget(button, index // 2, index % 2)
        column.addLayout(grid)

        self._save_plate = _button('Save as new plate version', self.save_plate)
        column.addWidget(self._save_plate)
        self._status = QtWidgets.QLabel()
        self._status.setWordWrap(True)
        self._status.setTextFormat(QtCore.Qt.TextFormat.PlainText)
        column.addWidget(self._status)
        self._keep = _button('Keep as it is', self.keep_out_of_date)
        self._keep.setToolTip('Stop reporting these until something else changes')
        column.addWidget(self._keep)
        self._layers_dock = self._dock('Layers', body, QtCore.Qt.DockWidgetArea.RightDockWidgetArea)

    def _build_shots_dock(self) -> None:
        self._shots = QtWidgets.QTreeWidget()
        self._shots.setHeaderHidden(True)
        self._shots.currentItemChanged.connect(self._on_plate_selected)
        self._shots.itemClicked.connect(self._on_shot_clicked)
        self._add_plates_button = _button('Add images...', self._add_plates)
        self._add_plates_button.setToolTip('Add existing images as plates to the shot at the playhead')
        body = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(body)
        column.addWidget(self._shots, 1)
        column.addWidget(self._add_plates_button)
        self._shots_dock = self._dock('Shots and plates', body, QtCore.Qt.DockWidgetArea.LeftDockWidgetArea)

    def _build_timeline_dock(self) -> None:
        body = QtWidgets.QWidget()
        column = QtWidgets.QVBoxLayout(body)
        column.setContentsMargins(6, 4, 6, 4)
        row = QtWidgets.QHBoxLayout()
        self._play = _button('Play', self.toggle_play)
        self._play.setToolTip('Play or stop (Space)')
        row.addWidget(self._play)
        self._time = QtWidgets.QLabel()
        self._time.setFont(QtGui.QFontDatabase.systemFont(QtGui.QFontDatabase.SystemFont.FixedFont))
        row.addWidget(self._time)
        self._loop = QtWidgets.QComboBox()
        self._loop.addItems(_LOOPS)
        self._loop.setAccessibleName('Looping')
        self._loop.currentIndexChanged.connect(lambda _index: self.player.stop())
        row.addWidget(self._loop)
        self._stage = QtWidgets.QComboBox()
        self._stage.setAccessibleName('Stage to show')
        self._stage.addItem('Show best available', STAGE_BEST)
        for stage in reversed(STAGES):
            self._stage.addItem(f'Show {stage}', stage)
        self._stage.currentIndexChanged.connect(lambda _index: self.show_frame(self._playhead))
        row.addWidget(self._stage)
        row.addStretch(1)
        self._follow = QtWidgets.QCheckBox('Dialogue and effects follow shots')
        self._follow.setChecked(True)
        self._follow.toggled.connect(self._set_follow)
        row.addWidget(self._follow)
        self._add_sound_button = QtWidgets.QPushButton('Add sound')
        menu = QtWidgets.QMenu(self._add_sound_button)
        for kind in AUDIO_KINDS:
            action = menu.addAction(f'{kind.capitalize()}...')
            action.triggered.connect(lambda _=False, name=kind: self._add_sound(name))
        self._add_sound_button.setMenu(menu)
        row.addWidget(self._add_sound_button)
        self._fit = _button('Fit', lambda: self.timeline.fit())  # pylint: disable=unnecessary-lambda
        row.addWidget(self._fit)
        column.addLayout(row)
        self.timeline = TimelineView()
        self.timeline.scrubbed.connect(self._on_scrubbed)
        self.timeline.edited.connect(self._on_edited)
        self.timeline.selected.connect(self._on_selected)
        column.addWidget(self.timeline)
        self._timeline_dock = self._dock('Timeline', body, QtCore.Qt.DockWidgetArea.BottomDockWidgetArea)

    def _build_toolbar(self) -> None:
        toolbar = self.addToolBar('Storyboard')
        toolbar.setMovable(False)
        keys = QtGui.QKeySequence.StandardKey
        self._action(toolbar, 'New cut...', self.new_cut, keys.New).setToolTip('Start a cut from a script')
        self._action(toolbar, 'Open cut...', self._choose_cut, keys.Open)
        self._save_cut_action = self._action(toolbar, 'Save cut version', self.save_cut, keys.Save)
        self._undo_cut_action = self._action(toolbar, 'Undo cut change', self.undo_cut)
        toolbar.addSeparator()
        group = QtGui.QActionGroup(self)
        self._tools: dict[str, QtGui.QAction] = {}
        for tool, label, key in ((TOOL_BRUSH, 'Brush', 'B'), (TOOL_ERASER, 'Eraser', 'E'), (TOOL_MOVE, 'Move', 'V')):
            action = self._action(toolbar, label, lambda _=False, name=tool: self._choose_tool(name), key)
            action.setCheckable(True)
            group.addAction(action)
            self._tools[tool] = action
        self._tools[TOOL_BRUSH].setChecked(True)
        self._color_action = self._action(toolbar, 'Color...', self._choose_color)
        self._show_color()
        toolbar.addWidget(QtWidgets.QLabel(' Size '))
        self._size = QtWidgets.QSpinBox()
        self._size.setRange(1, 200)
        self._size.setValue(int(self.canvas.brush_size))
        self._size.setAccessibleName('Brush size')
        self._size.valueChanged.connect(lambda value: setattr(self.canvas, 'brush_size', float(value)))
        toolbar.addWidget(self._size)
        toolbar.addSeparator()
        self._undo_action = self._action(toolbar, 'Undo', self.undo, keys.Undo)
        self._redo_action = self._action(toolbar, 'Redo', self.redo, keys.Redo)
        toolbar.addSeparator()
        self._focus_action = self._action(toolbar, 'Focus on picture', self._set_focus_mode, 'F')
        self._focus_action.setCheckable(True)
        for key, slot in (('Space', self.toggle_play), (',', lambda: self._step(-1)), ('.', lambda: self._step(1)),
                          ('PgUp', lambda: self._step_shot(-1)), ('PgDown', lambda: self._step_shot(1))):
            action = QtGui.QAction(self)
            action.setShortcut(QtGui.QKeySequence(key))
            action.triggered.connect(lambda _=False, call=slot: call())
            self.addAction(action)

    def _action(self, toolbar: QtWidgets.QToolBar, text: str, slot, shortcut=None) -> QtGui.QAction:
        action = toolbar.addAction(text)
        action.triggered.connect(slot)
        if shortcut is not None:
            action.setShortcut(QtGui.QKeySequence(shortcut))
            action.setToolTip(f'{text} ({action.shortcut().toString()})')
        return action

    def _choose_color(self) -> None:
        color = QtWidgets.QColorDialog.getColor(QtGui.QColor(self.canvas.color), self, 'Brush color')
        if color.isValid():
            self.canvas.color = color.name()
            self._show_color()
            self._tools[TOOL_BRUSH].trigger()

    def _choose_cut(self) -> None:
        start = str(self._cut_path.parent) if self._cut_path else str(_current_project_root() or Path.home())
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, 'Open cut', start, 'Cuts (*.json)')
        if path:
            self.open_cut(path)

    def _choose_tool(self, tool: str) -> None:
        """Pick a drawing tool, and go to the plate at the playhead if the cut is showing."""
        self.canvas.tool = tool
        if self._cut is None or self.drawing:
            return
        covered = shot_at(self._cut, self._playhead)
        hold = plate_at(covered.shot, self._playhead - covered.start) if covered else None
        if hold is None:
            self._say('There is no plate here to draw on.')
            return
        self.select_plate(hold.plate.id)

    def _delete_layer(self) -> None:
        self.canvas.commit(remove_layer(self.canvas.sketch, self.canvas.active_layer))

    def _dock(self, title: str, body: QtWidgets.QWidget, area: QtCore.Qt.DockWidgetArea) -> QtWidgets.QDockWidget:
        dock = QtWidgets.QDockWidget(title, self)
        dock.setWidget(body)
        self.addDockWidget(area, dock)
        return dock

    def _end_merge(self) -> None:
        if self.canvas.history is not None:
            self.canvas.history.end_merge()

    def _fail(self, title: str, err: Exception) -> None:
        log.error(f'{title}: {err}')
        QtWidgets.QMessageBox.warning(self, title, str(err))

    def _fill_layers(self) -> None:
        self._filling = True
        self._layers.clear()
        sketch = self.canvas.sketch
        if sketch is not None:
            for layer in reversed(sketch.layers):
                item = QtWidgets.QListWidgetItem(layer.name)
                item.setData(_ID, layer.id)
                item.setFlags(item.flags() | QtCore.Qt.ItemFlag.ItemIsEditable | QtCore.Qt.ItemFlag.ItemIsUserCheckable)
                item.setCheckState(_check(layer.visible))
                self._layers.addItem(item)
                if layer.id == self.canvas.active_layer:
                    self._layers.setCurrentItem(item)
            plate = QtWidgets.QListWidgetItem('Plate (locked)')
            plate.setData(_ID, '')
            plate.setCheckState(_check(sketch.plate_visible))
            self._layers.addItem(plate)
            if self.canvas.active_layer is None:
                self._layers.setCurrentItem(plate)
        self._filling = False

    def _fill_plates(self) -> None:
        self._filling = True
        self._shots.clear()
        for shot in self._cut.shots if self._cut else []:
            stale = any(out_of_date(shot, take) for take in _takes(shot))
            top = QtWidgets.QTreeWidgetItem([shot.id + (' - out of date' if stale else '')])
            top.setFlags(QtCore.Qt.ItemFlag.ItemIsEnabled)
            top.setData(0, _SHOT, shot.id)
            top.setToolTip(0, shot.description)
            self._shots.addTopLevelItem(top)
            for number, plate in enumerate(sorted(shot.plates, key=lambda item: item.start), 1):
                edited = plate.id in self._sketches and self._sketches[plate.id].can_undo
                child = QtWidgets.QTreeWidgetItem([f'Plate {number}  v{plate.version:03d}'
                                                   + (' - sketch not saved' if edited else '')])
                child.setData(0, _ID, plate.id)
                child.setToolTip(0, plate.file)
                top.addChild(child)
                if plate.id == self._plate_id:
                    self._shots.setCurrentItem(child)
        self._shots.expandAll()
        self._filling = False

    def _find(self, plate_id: str) -> tuple[ShotSpec, Plate]:
        for shot in self._cut.shots:
            for plate in shot.plates:
                if plate.id == plate_id:
                    return shot, plate
        raise KeyError(f'No plate {plate_id!r} in the cut.')

    def _forget(self) -> None:
        self.player.stop()
        self.canvas.clear()
        self.view.clear()
        self._stack.setCurrentWidget(self.canvas)
        if self._clips is not None:
            self._clips.close()
        self._library.close()
        self._clips = None
        self._adding.clear()
        self._flat.clear()
        self._selection, self._playhead = ('', ''), 0
        self.timeline.set_cut(None)
        self.timeline.set_sounds({}, {})
        self._edit.set_state(None, '', '', 0)
        self._cut = self._cut_path = self._root = self._load_image = None
        self._cut_history = EditHistory()
        self._cut_changed = False
        self._sketches.clear()
        self._plate_id = ''
        self._fill_plates()
        self._refresh()

    def _go_to_plate(self, shot: ShotSpec, plate: Plate) -> None:
        """Move the playhead to a plate unless it is already on it."""
        start = next(covered.start for covered in shot_ranges(self._cut) if covered.shot is shot)
        hold = next((item for item in plate_ranges(shot) if item.plate is plate), None)
        if hold is not None and not start + hold.start <= self._playhead < start + hold.end:
            self._set_playhead(start + hold.start)
        else:
            self._set_playhead(self._playhead)

    def _insert(self, layer: SketchLayer) -> None:
        sketch = add_layer(self.canvas.sketch, layer, self.canvas.active_layer)
        self.canvas.active_layer = layer.id
        self.canvas.commit(sketch)

    def keep_out_of_date(self) -> None:
        """Keep the shot's out of date blockout and takes on purpose."""
        shot, _ = self._find(self._plate_id)
        self._cut_history.push(self._cut)
        for take in _takes(shot):
            keep_take(shot, take)
        self._replace_cut(self._cut)

    def _may_discard(self) -> bool:
        """Return ``True`` if nothing is unsaved, or the artist agrees to lose it."""
        sketches = sum(history.can_undo for history in self._sketches.values())
        unsaved = ([f'{sketches} sketch(es) not saved as a plate version'] if sketches else []) + (
            ['cut changes not saved as a cut version'] if self._cut_changed else [])
        if not unsaved:
            return True
        buttons = QtWidgets.QMessageBox.StandardButton
        answer = QtWidgets.QMessageBox.question(self, 'Unsaved work', f'Discard {" and ".join(unsaved)}?',
                                                buttons.Discard | buttons.Cancel, buttons.Cancel)
        return answer == buttons.Discard

    def _on_edited(self, cut: Cut, label: str) -> None:
        # The sender is still handling the event that caused this, and the edit rebuilds it.
        QtCore.QTimer.singleShot(0, lambda: self.apply_edit(cut, label) if self._cut is not None else None)

    def _on_layer_item_changed(self, item: QtWidgets.QListWidgetItem) -> None:
        sketch, layer_id = self.canvas.sketch, item.data(_ID)
        visible = item.checkState() == QtCore.Qt.CheckState.Checked
        if not layer_id:
            sketch = replace(sketch, plate_visible=visible)
        else:
            name = item.text().strip() or sketch.get_layer(layer_id).name
            sketch = replace_layer(sketch, layer_id, visible=visible, name=name)
        # The list is rebuilt by the commit, which must not happen inside its own signal.
        QtCore.QTimer.singleShot(0, lambda: self.canvas.commit(sketch))

    def _on_layer_selected(self, item: QtWidgets.QListWidgetItem | None, _previous=None) -> None:
        if self._filling or item is None:
            return
        self.canvas.active_layer = item.data(_ID) or None
        self._end_merge()
        self._refresh()

    def _on_opacity(self, value: int) -> None:
        if self._filling:
            return
        sketch, layer_id = self.canvas.sketch, self.canvas.active_layer
        if layer_id is None:
            self.canvas.commit(replace(sketch, plate_opacity=value / 100), 'opacity')
        else:
            self.canvas.commit(replace_layer(sketch, layer_id, opacity=value / 100), f'opacity {layer_id}')

    def _on_plate_selected(self, item: QtWidgets.QTreeWidgetItem | None, _previous=None) -> None:
        plate_id = item.data(0, _ID) if item is not None else None
        if plate_id and not self._filling:
            # Selecting rebuilds this tree, which must not happen inside its own signal.
            QtCore.QTimer.singleShot(0, lambda: self.select_plate(plate_id))

    def _on_player_frame(self, frame: int) -> None:
        self._set_playhead(frame)
        self.view.show_frame(self._cut, frame, self._stage.currentData(), self._plate_image, self._clips)

    def _on_scrubbed(self, frame: int) -> None:
        self.player.stop()
        self.show_frame(frame)

    def _on_selected(self, kind: str, item_id: str) -> None:
        self._selection = (kind, item_id)
        self._edit.set_state(self._cut, kind, item_id, self._playhead)
        if kind in ('shot', 'audio'):
            self._edit_dock.raise_()

    def _on_shot_clicked(self, item: QtWidgets.QTreeWidgetItem, _column: int = 0) -> None:
        """Go to the start of a shot."""
        start = next((covered.start for covered in shot_ranges(self._cut) if covered.shot.id == item.data(0, _SHOT)),
                     None)
        if start is not None:
            self.player.stop()
            self.show_frame(start)

    def _on_sound_failed(self, file: str, problem: str) -> None:
        if self._adding.pop(file, None) is not None:
            self._fail('Could not add the sound', ValueError(f'{Path(file).name}: {problem}'))
        else:
            self._say(f'{Path(file).name} will be silent: {problem}')

    def _on_sound_ready(self, file: str) -> None:
        sounds = self._library.sounds
        self.timeline.set_sounds(self._library.envelopes,
                                 {name: sound_frames(sound, self._cut.fps) for name, sound in sounds.items()})
        wanted = self._adding.pop(file, None)
        if wanted is not None:
            cut = self._cut.copy()
            clip = add_audio_clip(cut, file, wanted[0], sound_frames(sounds[file], cut.fps), wanted[1])
            self._selection = ('audio', clip.id)
            self.apply_edit(cut, f'Added {Path(file).name}')
            self._edit_dock.raise_()

    def _on_scale(self, value: int) -> None:
        if not self._filling:
            layer_id = self.canvas.active_layer
            self.canvas.commit(scale_layer(self.canvas.sketch, layer_id, value / 100), f'size {layer_id}')

    def _on_sketch_changed(self) -> None:
        self._fill_layers()
        self._fill_plates()
        self._refresh()

    def _plate_image(self, plate: Plate) -> QtGui.QImage:
        """Return a plate as it should play, including a sketch in progress."""
        history = self._sketches.get(plate.id)
        if history is None or not history.can_undo:
            return self._load_image(plate.file)
        known = self._flat.get(plate.id)
        if known is None or known[0] is not history.current:
            known = self._flat[plate.id] = (history.current, _render.flatten_sketch(history.current, self._load_image))
        return known[1]

    def _refresh(self) -> None:
        """Update which controls are enabled and the text that depends on the selection."""
        history, sketch = self.canvas.history, self.canvas.sketch
        layer = next((item for item in sketch.layers if item.id == self.canvas.active_layer), None) if sketch else None
        undoing = history if self.drawing else self._cut_history
        self._undo_action.setEnabled(undoing is not None and undoing.can_undo)
        self._redo_action.setEnabled(undoing is not None and undoing.can_redo)
        self._play.setText('Stop' if self.player.playing else 'Play')
        for control in (self._play, self._stage, self._add_sound_button, self._fit):
            control.setEnabled(self._cut is not None)
        self._add_plates_button.setEnabled(self._cut is not None and self._cut.duration > 0)
        self._save_cut_action.setEnabled(self._cut_changed)
        self._undo_cut_action.setEnabled(self._cut_history.can_undo)
        for control in (self._add_sketch, self._add_image_button, self._opacity):
            control.setEnabled(sketch is not None)
        for control in (self._up, self._down, self._delete, self._scale):
            control.setEnabled(layer is not None)
        self._save_plate.setEnabled(history is not None and history.can_undo)
        self._filling = True
        if sketch is not None:
            self._opacity.setValue(round((layer.opacity if layer else sketch.plate_opacity) * 100))
            self._scale.setValue(round(layer.scale * 100) if layer else 100)
        self._filling = False
        self._refresh_status()
        name = f'{self._sequence} cut v{self._cut.version:03d}' if self._cut else 'no cut open'
        self.setWindowTitle(f'Storyboard Studio - {name}{" *" if self._cut_changed else ""}')

    def _refresh_status(self) -> None:
        lines: list[str] = []
        self._reopen.setEnabled(False)
        if self._cut is not None and self._plate_id:
            shot, plate = self._find(self._plate_id)
            for take in _takes(shot):
                label = 'Blockout' if take is shot.blockout else f'Take {take.id}'
                lines += [f'{label}: {describe_out_of_date(item)}' for item in out_of_date(shot, take)]
            self._reopen.setEnabled(plate_sketch_path(self._root, plate) is not None)
        self._status.setText('\n'.join(['Out of date:', *lines]) if lines else '')
        self._keep.setVisible(bool(lines))

    def _replace_cut(self, cut: Cut) -> None:
        """Show a changed cut everywhere, keeping the selection and plate where they still exist."""
        self._cut = cut
        self._cut_changed = True
        plates = {plate.id for shot in cut.shots for plate in shot.plates}
        if self._plate_id not in plates:
            self._plate_id = ''
            self.canvas.clear()
        self.timeline.set_cut(cut)
        kind, item_id = self._selection
        known = {'shot': {shot.id for shot in cut.shots}, 'audio': {clip.id for clip in cut.audio}, 'plate': plates}
        if item_id not in known.get(kind, ()):
            self._selection = ('', '')
        self._playhead = min(self._playhead, max(0, cut.duration - 1))
        self.timeline.select(*self._selection)
        self._edit.set_state(cut, *self._selection, self._playhead)
        self._set_playhead(self._playhead)
        for file in dict.fromkeys(clip.file for clip in cut.audio):
            self._library.request(file)
        self._fill_plates()
        self._refresh()

    def _reopen_layers(self) -> None:
        """Load the layers saved with this plate version, over the image they were drawn on."""
        _, plate = self._find(self._plate_id)
        if self._sketches[plate.id].can_undo and not self._may_discard_sketch():
            return
        try:
            sketch = load_sketch(plate_sketch_path(self._root, plate))
            self._load_image(sketch.plate_file)
        except (OSError, CutFormatError, ValueError) as err:
            self._fail('Could not reopen the layers', err)
            return
        self._sketches[plate.id] = SketchHistory(sketch)
        self.canvas.set_history(self._sketches[plate.id], self._load_image)

    def _may_discard_sketch(self) -> bool:
        buttons = QtWidgets.QMessageBox.StandardButton
        answer = QtWidgets.QMessageBox.question(self, 'Unsaved sketch', 'Discard the sketch in progress on this plate?',
                                                buttons.Discard | buttons.Cancel, buttons.Cancel)
        return answer == buttons.Discard

    def save_cut(self) -> bool:
        """Save the cut as the next numbered version. Returns ``False`` if that failed (the reason is shown)."""
        if self._cut is None or self._cut_path is None:
            return False
        version = self._cut.version
        try:
            self._cut_path = save_new_version(self._cut, self._cut_path.parent)
        except (OSError, ValueError) as err:
            self._cut.version = version
            self._fail('Could not save the cut', err)
            return False
        self._cut_changed = False
        self._refresh()
        self._say(f'Saved {self._cut_path.name}')
        return True

    def save_plate(self) -> bool:
        """Flatten the sketch and publish it as the plate's next version.

        Returns:
            ``False`` if that failed (the reason is shown).
        """
        sketch: PlateSketch | None = self.canvas.sketch
        if sketch is None or self.canvas.busy:
            return False
        shot, plate = self._find(self._plate_id)
        before = self._cut.copy()
        try:
            png = _render.image_to_png(_render.flatten_sketch(sketch, self._load_image))
            path = save_plate_version(self._cut, self._root, self._sequence, shot.id, plate.id, png, sketch)
        except (OSError, ValueError) as err:
            self._fail('Could not save the plate', err)
            return False
        self._cut_history.push(before)
        del self._sketches[plate.id]
        self._flat.pop(plate.id, None)
        self._replace_cut(self._cut)
        self.select_plate(plate.id)
        self._say(f'Saved {path.name}. Save the cut to keep using it.')
        return True

    def _say(self, text: str) -> None:
        self.statusBar().showMessage(text, 8000)

    def _set_focus_mode(self, on: bool) -> None:
        for dock in (self._shots_dock, self._layers_dock, self._edit_dock, self._timeline_dock):
            dock.setVisible(not on)

    def _set_follow(self, on: bool) -> None:
        self.timeline.follow = self._edit.follow = on

    def _set_playhead(self, frame: int) -> None:
        self._playhead = frame
        self.timeline.set_playhead(frame)
        self._edit.set_playhead(frame)
        covered = shot_at(self._cut, frame)
        self._add_plates_button.setText(f'Add images to {covered.shot.id}...' if covered else 'Add images...')
        fps = self._cut.fps
        self._time.setText(f'{frames_to_timecode(frame, fps)} / {frames_to_timecode(self._cut.duration, fps)}')

    def _shift(self, by: int) -> None:
        self.canvas.commit(move_layer(self.canvas.sketch, self.canvas.active_layer, by))

    def _show_color(self) -> None:
        swatch = QtGui.QPixmap(16, 16)
        swatch.fill(QtGui.QColor(self.canvas.color))
        self._color_action.setIcon(QtGui.QIcon(swatch))

    def _step(self, by: int) -> None:
        self.player.stop()
        self.show_frame(self._playhead + by)

    def _step_cut(self, step: Callable[[Cut], Cut]) -> None:
        """Undo or redo a change to the cut, staying on the plate or the frame that is showing."""
        self.player.stop()
        files = {plate.id: plate.file for shot in self._cut.shots for plate in shot.plates}
        cut = step(self._cut)
        for shot in cut.shots:
            for plate in shot.plates:
                history = self._sketches.get(plate.id)
                if files.get(plate.id) != plate.file and history is not None and not history.can_undo:
                    del self._sketches[plate.id]
        drawing = self.drawing
        self._replace_cut(cut)
        if drawing and self._plate_id:
            self.select_plate(self._plate_id)
        else:
            self.show_frame(self._playhead)

    def _step_shot(self, by: int) -> None:
        """Go to the start of the next shot, or of this one and then the one before."""
        if self._cut is None:
            return
        starts = [covered.start for covered in shot_ranges(self._cut)]
        beyond = [start for start in starts if (start > self._playhead if by > 0 else start < self._playhead)]
        if beyond:
            self.player.stop()
            self.show_frame(beyond[0] if by > 0 else beyond[-1])

    def undo_cut(self) -> None:
        """Undo the last change to the cut. Files already written stay on disk."""
        if self._cut is not None and self._cut_history.can_undo:
            self._step_cut(self._cut_history.undo)


def describe_out_of_date(item: OutOfDate) -> str:
    """Return a reason as a short sentence for the artist."""
    if item.reason == 'version':
        return f'made from {Path(item.used).name}, the shot now uses {Path(item.current).name}'
    if item.reason == 'length':
        return f'made for {item.used} frames, the shot is now {item.current}'
    return 'made from a blockout that is out of date'


def _button(text: str, slot) -> QtWidgets.QPushButton:
    button = QtWidgets.QPushButton(text)
    button.clicked.connect(lambda _checked=False: slot())
    return button


def _check(on: bool) -> QtCore.Qt.CheckState:
    return QtCore.Qt.CheckState.Checked if on else QtCore.Qt.CheckState.Unchecked


def _current_project_root() -> Path | None:
    """Return the root of the project open in Dedaverse, or ``None``."""
    project = LayeredConfig.instance().current_project
    return Path(project.rootdir) if project is not None and project.rootdir else None


def _natural_order(path: str) -> list[tuple[int, int, str]]:
    """Return a sort key that puts ``board_2`` before ``board_10``."""
    parts = re.split(r'(\d+)', Path(path).name.lower())
    return [(0, int(part), '') if part.isdecimal() else (1, 0, part) for part in parts]


def _project_root_for(path: Path) -> Path | None:
    """Return the current project's root if the file is inside it, else ``None`` (it is then worked out)."""
    root = _current_project_root()
    return root if root is not None and path.resolve().is_relative_to(root.resolve()) else None


def _slider(low: int, high: int, name: str) -> QtWidgets.QSlider:
    slider = QtWidgets.QSlider(QtCore.Qt.Orientation.Horizontal)
    slider.setRange(low, high)
    slider.setAccessibleName(name)
    return slider


def _takes(shot: ShotSpec) -> list[StageTake]:
    return ([shot.blockout] if shot.blockout is not None else []) + shot.takes
