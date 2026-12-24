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
"""Tests for the Storyboard Studio renderer, canvas, window and plugin (offscreen)."""
import importlib
import os
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from deda.core import PluginRegistry, Tool
from deda.plugins import storyboard
from deda.plugins.storyboard import (AudioClip, PlateSketch, SketchHistory, SketchLayer, SketchStroke, add_layer, load_cut,
                                     new_sketch, plate_sketch_path, record_inputs, save_new_version)
from deda.plugins.storyboard import __main__ as main_module
from deda.plugins.storyboard import _render, _sound_library, _tool_window
from deda.plugins.storyboard._sketch_canvas import TOOL_ERASER, TOOL_MOVE, SketchCanvas
from deda.plugins.storyboard._tool_window import StoryboardWindow, describe_out_of_date
from storyboard_helpers import fake_multimedia, make_cut, make_take, make_wav

LEFT = QtCore.Qt.MouseButton.LeftButton
BUTTONS = QtWidgets.QMessageBox.StandardButton
GREY, RED = QtGui.QColor('#808080'), QtGui.QColor('#c0392b')


def solid(path, color, width=320, height=180):
    image = QtGui.QImage(width, height, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(color))
    path.parent.mkdir(parents=True, exist_ok=True)
    assert image.save(str(path))
    return path


def line(*points, width=10.0, **kwargs):
    return SketchStroke(points=tuple((x, y, width) for x, y in points), color='#c0392b', **kwargs)


def one_layer(*strokes, **kwargs):
    return PlateSketch(width=320, height=180, plate_file='a.png',
                       layers=(SketchLayer(id='l', name='L', strokes=strokes, **kwargs),))


def drag(canvas, *points):
    """Draw with the mouse through points in widget coordinates."""
    def send(kind, point, button, buttons):
        position = QtCore.QPointF(*point)
        QtWidgets.QApplication.sendEvent(canvas, QtGui.QMouseEvent(
            kind, position, canvas.mapToGlobal(position), button, buttons, QtCore.Qt.KeyboardModifier.NoModifier))
    send(QtCore.QEvent.Type.MouseButtonPress, points[0], LEFT, LEFT)
    for point in points[1:]:
        send(QtCore.QEvent.Type.MouseMove, point, QtCore.Qt.MouseButton.NoButton, LEFT)
    send(QtCore.QEvent.Type.MouseButtonRelease, points[-1], LEFT, QtCore.Qt.MouseButton.NoButton)


@pytest.fixture
def project(tmp_path):
    """A project with a cut: three shots, one grey plate each, a blockout and a take on the first."""
    root = tmp_path / 'project'
    cut = make_cut()
    for shot in cut.shots:
        solid(root / shot.plates[0].file, GREY)
    shot = cut.shots[0]
    shot.blockout = make_take('b1', 'blockout')
    record_inputs(shot, shot.blockout)
    shot.takes.append(make_take('t1'))
    record_inputs(shot, shot.takes[0])
    path = save_new_version(cut, root / 'Sequences' / 'SQ010' / 'edit')
    return SimpleNamespace(root=root, path=path)


@pytest.fixture
def canvas(qapp):
    widget = SketchCanvas()
    widget.resize(320, 180)
    grey = QtGui.QImage(320, 180, QtGui.QImage.Format.Format_RGB32)
    grey.fill(GREY)
    widget.set_history(SketchHistory(new_sketch('a.png', 320, 180)), lambda _file: grey)
    yield widget
    widget.deleteLater()


@pytest.fixture
def window(qapp, project):
    with patch.object(_tool_window, '_current_project_root', return_value=None):
        widget = StoryboardWindow()
        assert widget.open_cut(project.path)
        yield widget
        widget._forget()
        widget.deleteLater()


class TestRender:
    def flat(self, sketch, plate='#808080'):
        image = QtGui.QImage(32, 18, QtGui.QImage.Format.Format_RGB32)
        image.fill(QtGui.QColor(plate))
        return _render.flatten_sketch(sketch, lambda _file: image)

    def test_paints_strokes_over_the_plate(self):
        image = self.flat(one_layer(line((50, 90), (150, 90), (250, 90))))
        assert image.size() == QtCore.QSize(320, 180)
        assert all(image.pixelColor(x, 90) == RED for x in (50, 100, 250)) and image.pixelColor(100, 20) == GREY

    def test_erasing_reveals_the_plate_only_on_its_own_layer(self):
        sketch = one_layer(line((50, 90), (250, 90)), line((150, 90), erase=True, width=40))
        assert self.flat(sketch).pixelColor(150, 90) == GREY
        below = add_layer(sketch, SketchLayer(id='m', name='M', strokes=(line((150, 90)),)))
        assert self.flat(below).pixelColor(150, 90) == RED

    def test_hidden_layers_and_plates_are_left_out(self):
        assert self.flat(one_layer(line((50, 90)), visible=False)).pixelColor(50, 90) == GREY
        hidden = PlateSketch(width=320, height=180, plate_file='missing.png', plate_visible=False)
        assert self.flat(hidden).pixelColor(5, 5) == _render.PAPER

    def test_opacity_scale_and_position(self):
        assert self.flat(one_layer(line((50, 90)), opacity=0.5)).pixelColor(50, 90) not in (RED, GREY)
        moved = self.flat(one_layer(line((10, 10)), x=100, y=50, scale=2.0))
        assert moved.pixelColor(120, 70) == RED and moved.pixelColor(10, 10) == GREY

    def test_png_and_loader(self, tmp_path):
        png = _render.image_to_png(self.flat(one_layer()))
        assert png.startswith(b'\x89PNG')
        (tmp_path / 'a.png').write_bytes(png)
        load = _render.project_image_loader(tmp_path)
        assert load('a.png') is load('a.png')
        for bad in ('none.png', '../a.png'):
            with pytest.raises(ValueError):
                load(bad)
        with pytest.raises(ValueError):
            _render.image_to_png(QtGui.QImage())

    def test_reports_running_out_of_memory(self):
        with patch.object(_render.QtGui, 'QImage', return_value=SimpleNamespace(isNull=lambda: True)) as fake:
            fake.Format = SimpleNamespace(Format_RGB32=0)
            with pytest.raises(ValueError, match='memory'):
                _render.flatten_sketch(one_layer(), lambda _file: None)


class TestCanvas:
    def test_a_drag_is_one_stroke_and_one_undo_step(self, canvas):
        drag(canvas, (50, 90), (50.2, 90), (150, 90), (250, 90))
        stroke, = canvas.sketch.layers[0].strokes
        assert len(stroke.points) == 3 and canvas.grab().toImage().pixelColor(100, 90) == RED
        canvas.undo()
        assert canvas.sketch.is_empty and canvas.grab().toImage().pixelColor(100, 90) == GREY
        canvas.redo()
        assert not canvas.sketch.is_empty

    def test_the_live_picture_matches_the_published_one(self, canvas):
        drag(canvas, (50, 40), (90, 120), (180, 60), (250, 140))
        live = canvas._rasters[canvas.active_layer][1].copy()
        assert live == _render.paint_layer(canvas.sketch, canvas.sketch.layers[0], canvas._image)

    def test_shows_a_stroke_before_it_is_finished(self, canvas):
        canvas._press(QtCore.QPointF(50, 90), 1.0)
        canvas._drag(QtCore.QPointF(150, 90), 1.0)
        assert canvas.busy and canvas.grab().toImage().pixelColor(60, 90) == RED
        canvas.commit(new_sketch('b.png', 1, 1))
        canvas.undo()
        canvas.redo()
        canvas._press(QtCore.QPointF(1, 1), 1.0)
        assert canvas.sketch.is_empty and canvas.busy
        canvas._cancel()
        assert canvas.grab().toImage().pixelColor(60, 90) == GREY

    def test_eraser(self, canvas):
        said = []
        canvas.message.connect(said.append)
        canvas.tool = TOOL_ERASER
        drag(canvas, (50, 90), (60, 90))
        assert said == ['Sketch 1 is empty.']
        canvas.tool = 'brush'
        drag(canvas, (50, 90), (250, 90))
        canvas.tool = TOOL_ERASER
        drag(canvas, (150, 90), (160, 90))
        image = canvas.grab().toImage()
        assert image.pixelColor(155, 90) == GREY and image.pixelColor(60, 90) == RED

    def test_move(self, canvas):
        drag(canvas, (50, 90), (60, 90))
        canvas.tool = TOOL_MOVE
        drag(canvas, (0, 0), (100, 20))
        layer = canvas.sketch.layers[0]
        assert (layer.x, layer.y) == (100, 20) and canvas.grab().toImage().pixelColor(155, 110) == RED
        steps = canvas.history._index
        drag(canvas, (5, 5))
        assert canvas.history._index == steps

    def test_drawing_without_a_layer_makes_one(self, canvas):
        canvas.active_layer = None
        canvas._press(QtCore.QPointF(50, 90), 1.0)
        canvas._drag(QtCore.QPointF(80, 90), 1.0)
        assert canvas.grab().toImage().pixelColor(60, 90) == RED
        canvas._release()
        assert [layer.name for layer in canvas.sketch.layers] == ['Sketch 1', 'Sketch 2']
        assert canvas.active_layer == canvas.sketch.layers[1].id
        said = []
        canvas.message.connect(said.append)
        canvas.active_layer = None
        canvas.tool = TOOL_MOVE
        drag(canvas, (1, 1), (9, 9))
        assert said == ['Choose a layer first.']

    def test_a_hidden_layer_is_not_changed(self, canvas):
        said = []
        canvas.message.connect(said.append)
        canvas.commit(PlateSketch(width=320, height=180, plate_file='a.png',
                                  layers=(SketchLayer(id='h', name='Notes', visible=False),)))
        drag(canvas, (1, 1), (50, 50))
        assert canvas.active_layer == 'h' and canvas.sketch.is_empty and 'Notes is hidden' in said[0]

    def test_pen_pressure_sets_the_width(self, canvas):
        def pen(kind, x, pressure):
            event = SimpleNamespace(type=lambda: kind, position=lambda: QtCore.QPointF(x, 90), button=lambda: LEFT,
                                    pressure=lambda: pressure, accept=lambda: None)
            canvas.tabletEvent(event)
        pen(QtCore.QEvent.Type.TabletPress, 50, 0.1)
        pen(QtCore.QEvent.Type.TabletMove, 80, 1.0)
        pen(QtCore.QEvent.Type.TabletRelease, 80, 0.0)
        first, last = canvas.sketch.layers[0].strokes[0].points
        assert first[2] < canvas.brush_size < last[2]

    def test_other_buttons_and_an_empty_canvas_do_nothing(self, canvas):
        canvas.mousePressEvent(SimpleNamespace(button=lambda: QtCore.Qt.MouseButton.RightButton))
        canvas.mouseReleaseEvent(SimpleNamespace(button=lambda: QtCore.Qt.MouseButton.RightButton))
        assert not canvas.busy
        with pytest.raises(ValueError):
            canvas.tool = 'spray'
        canvas.clear()
        drag(canvas, (1, 1), (50, 50))
        canvas.commit(new_sketch('a.png', 1, 1))
        canvas._refresh()
        assert canvas.sketch is None and not canvas.grab().isNull()

    def test_an_unreadable_plate_shows_grey(self, canvas, tmp_path):
        canvas.set_history(SketchHistory(new_sketch('gone.png', 320, 180)), _render.project_image_loader(tmp_path))
        assert canvas.grab().toImage().pixelColor(10, 10) == GREY


class TestWindow:
    def draw(self, window):
        sketch = window.canvas.sketch
        window.canvas.commit(storyboard.add_stroke(sketch, sketch.layers[0].id, line((50, 90), (250, 90))))

    def test_opening_a_cut_shows_the_first_plate(self, window):
        assert window._plate_id == 'p0' and window._shots.topLevelItemCount() == 3
        assert window.windowTitle() == 'Storyboard Studio - /Sequences/SQ010 cut v001'
        assert not window._save_plate.isEnabled() and window._keep.isHidden()

    def test_saving_a_plate_version_reports_what_is_out_of_date(self, window, project):
        self.draw(window)
        assert 'sketch not saved' in window._shots.topLevelItem(0).child(0).text(0)
        assert window.save_plate()
        shot, plate = window._find('p0')
        assert plate.version == 2 and (project.root / plate.file).is_file()
        assert _render.read_image(project.root / plate.file).pixelColor(100, 90) == RED
        assert 'Blockout: made from SH0010_boards_a_v001.png' in window._status.text() and 'Take t1' in window._status.text()
        assert not window._keep.isHidden() and 'out of date' in window._shots.topLevelItem(0).text(0)
        assert window.canvas.sketch.is_empty and window.canvas.sketch.plate_file == plate.file
        window.keep_out_of_date()
        assert window._status.text() == '' and shot.blockout.kept

    def test_saving_and_undoing_the_cut(self, window, project):
        self.draw(window)
        window.save_plate()
        window.undo_cut()
        assert window._find('p0')[1].version == 1 and window.canvas.sketch.plate_file.endswith('v001.png')
        window._cut_history = storyboard.EditHistory()
        window.undo_cut()
        self.draw(window)
        window.save_plate()
        assert window._find('p0')[1].version == 3
        assert window.save_cut() and window._cut_path.name == 'SQ010_edit_cut_v002.json'
        assert load_cut(window._cut_path).shots[0].plates[0].version == 3
        assert load_cut(project.path).shots[0].plates[0].version == 1
        assert not window._cut_changed

    def test_undoing_the_cut_keeps_a_sketch_in_progress(self, window):
        self.draw(window)
        window.save_plate()
        self.draw(window)
        window.undo_cut()
        assert not window.canvas.sketch.is_empty

    def test_reopening_layers(self, window, project):
        self.draw(window)
        window.save_plate()
        assert window._reopen.isEnabled()
        window._reopen_layers()
        assert not window.canvas.sketch.is_empty and window.canvas.sketch.plate_file.endswith('v001.png')
        self.draw(window)
        with patch.object(QtWidgets.QMessageBox, 'question', return_value=BUTTONS.Cancel):
            window._reopen_layers()
        assert window.canvas.history.can_undo
        plate_sketch_path(project.root, window._find('p0')[1]).write_text('{', encoding='utf-8')
        with (patch.object(QtWidgets.QMessageBox, 'question', return_value=BUTTONS.Discard),
              patch.object(QtWidgets.QMessageBox, 'warning') as warning):
            window._reopen_layers()
        assert warning.called and window.canvas.history.can_undo

    def test_changing_plates_keeps_each_sketch(self, window, qapp):
        self.draw(window)
        window._shots.setCurrentItem(window._shots.topLevelItem(1).child(0))
        qapp.processEvents()
        assert window._plate_id == 'p1' and window.canvas.sketch.is_empty
        window.select_plate('p0')
        assert not window.canvas.sketch.is_empty
        window._on_plate_selected(None)

    def test_layer_controls(self, window, qapp):
        window._add_sketch.click()
        assert [layer.name for layer in window.canvas.sketch.layers] == ['Sketch 1', 'Sketch 2']
        window._down.click()
        assert [layer.name for layer in window.canvas.sketch.layers] == ['Sketch 2', 'Sketch 1']
        window._up.click()
        window._opacity.setValue(80)
        window._opacity.setValue(40)
        window._scale.setValue(200)
        layer = window.canvas.sketch.layers[1]
        assert (layer.opacity, layer.scale) == (0.4, 2.0)
        window.canvas.undo()
        window.canvas.undo()
        assert window.canvas.sketch.layers[1].opacity == 1.0 and window._opacity.value() == 100
        item = window._layers.item(0)
        item.setText('Notes')
        qapp.processEvents()
        assert window.canvas.sketch.layers[1].name == 'Notes'
        window._layers.item(0).setCheckState(QtCore.Qt.CheckState.Unchecked)
        qapp.processEvents()
        assert not window.canvas.sketch.layers[1].visible
        window._delete.click()
        assert [layer.name for layer in window.canvas.sketch.layers] == ['Sketch 1']

    def test_the_plate_row(self, window, qapp):
        plate = window._layers.item(1)
        window._layers.setCurrentItem(plate)
        assert window.canvas.active_layer is None and not window._delete.isEnabled()
        window._opacity.setValue(30)
        assert window.canvas.sketch.plate_opacity == 0.3
        window.canvas.active_layer = None
        window._fill_layers()
        window._layers.item(1).setCheckState(QtCore.Qt.CheckState.Unchecked)
        qapp.processEvents()
        assert not window.canvas.sketch.plate_visible

    def test_adding_images(self, window, tmp_path):
        source = solid(tmp_path / 'ref.png', '#0000ff', 100, 100)
        with patch.object(QtWidgets.QFileDialog, 'getOpenFileName', return_value=(str(source), '')):
            window._add_image()
        layer = window.canvas.sketch.layers[-1]
        assert layer.file.endswith('SH0010_boards_ref-ref_v001.png') and layer.name == 'ref'
        assert layer.scale * 100 == pytest.approx(0.7 * 180) and window.canvas.tool == TOOL_MOVE
        assert window.save_plate()
        with patch.object(QtWidgets.QFileDialog, 'getOpenFileName', return_value=('', '')):
            window._add_image()
        (tmp_path / 'bad.png').write_bytes(b'x')
        with (patch.object(QtWidgets.QFileDialog, 'getOpenFileName', return_value=(str(tmp_path / 'bad.png'), '')),
              patch.object(QtWidgets.QMessageBox, 'warning') as warning):
            window._add_image()
        assert warning.called and len(window.canvas.sketch.layers) == 1

    def test_failures_are_shown_and_change_nothing(self, window, tmp_path):
        self.draw(window)
        with patch.object(QtWidgets.QMessageBox, 'warning') as warning:
            with patch.object(_tool_window, 'save_plate_version', side_effect=OSError('full')):
                assert not window.save_plate()
            with patch.object(_tool_window, 'save_new_version', side_effect=FileExistsError('taken')):
                assert not window.save_cut()
            assert warning.call_count == 2 and not window._cut_changed and window._find('p0')[1].version == 1
            with patch.object(QtWidgets.QMessageBox, 'question', return_value=BUTTONS.Discard):
                assert not window.open_cut(tmp_path / 'none.json')
        assert not window.canvas.sketch.is_empty

    def test_a_missing_plate_file_is_reported(self, window, project):
        (project.root / window._find('p1')[1].file).unlink()
        window.select_plate('p1')
        assert window.canvas.sketch is None and 'Cannot read image' in window.statusBar().currentMessage()
        assert not window.save_plate()
        window._end_merge()

    def test_unsaved_work_is_protected(self, window, project):
        self.draw(window)
        window.save_plate()
        self.draw(window)
        event = QtGui.QCloseEvent()
        with patch.object(QtWidgets.QMessageBox, 'question', return_value=BUTTONS.Cancel) as question:
            assert not window.open_cut(project.path)
            window.closeEvent(event)
        assert not event.isAccepted() and window._cut is not None
        assert '1 sketch(es)' in question.call_args[0][2] and 'cut changes' in question.call_args[0][2]
        with patch.object(QtWidgets.QMessageBox, 'question', return_value=BUTTONS.Discard):
            window.closeEvent(event)
        assert event.isAccepted() and window._cut is None
        assert not window.save_cut()
        window.select_plate('p0')
        window.undo_cut()

    def test_focus_color_and_size(self, window):
        window._focus_action.trigger()
        assert window._shots_dock.isHidden() and window._layers_dock.isHidden()
        window._focus_action.trigger()
        assert not window._layers_dock.isHidden()
        window._size.setValue(20)
        assert window.canvas.brush_size == 20.0
        for color, expected in ((QtGui.QColor('#112233'), '#112233'), (QtGui.QColor(), '#112233')):
            with patch.object(QtWidgets.QColorDialog, 'getColor', return_value=color):
                window._choose_color()
            assert window.canvas.color == expected

    def test_choosing_a_cut(self, window, project):
        for path in (str(project.path), ''):
            with patch.object(QtWidgets.QFileDialog, 'getOpenFileName', return_value=(path, '')):
                window._choose_cut()
        assert window._cut_path == project.path

    def test_a_cut_without_plates(self, window, project):
        cut = make_cut((10,))
        cut.shots[0].plates.clear()
        path = save_new_version(cut, project.path.parent)
        assert window.open_cut(path) and window.canvas.sketch is None and window._plate_id == ''
        window._cut_history.push(window._cut)
        window.undo_cut()
        with pytest.raises(KeyError):
            window._find('p0')

    def test_describes_each_reason(self):
        assert 'v002.png' in describe_out_of_date(storyboard.OutOfDate('version', 'a/x_v001.png', 'a/x_v002.png'))
        assert '48 frames' in describe_out_of_date(storyboard.OutOfDate('length', '48', '60'))
        assert 'blockout' in describe_out_of_date(storyboard.OutOfDate('blockout', 'a', 'b'))


class TestPlaying:
    """The window with a player whose clock the test controls."""

    @pytest.fixture
    def playing(self, window):
        window.now = 0.0
        window.player._clock = lambda: window.now
        window.player._open_sink = lambda: None
        window.player._timer.setInterval(10 ** 6)
        return window

    def at(self, window, seconds):
        window.now = seconds
        window.player.tick()

    def test_play_and_stop(self, playing):
        assert playing.drawing
        playing.toggle_play()
        assert not playing.drawing and playing._play.text() == 'Stop'
        self.at(playing, 50 / 24)
        assert playing._playhead == playing.timeline.playhead == 50 and playing._time.text().startswith('00:00:02:02')
        assert playing.view.picture.layers[0].shot_id == 'SH0020'
        playing.toggle_play()
        assert playing._play.text() == 'Play' and playing._playhead == 50
        playing.show_frame(143)
        playing.toggle_play()
        assert playing._playhead == 0

    def test_loops(self, playing):
        playing.show_frame(60)
        playing._loop.setCurrentIndex(1)
        playing.toggle_play()
        self.at(playing, 60 / 24)
        assert playing._playhead == 48
        playing._loop.setCurrentIndex(2)
        assert not playing.player.playing
        playing.show_frame(143)
        playing.toggle_play()
        self.at(playing, 61 / 24)
        assert playing._playhead == 0

    def test_moving_around(self, playing):
        playing._step(3)
        playing._step(-1)
        assert playing._playhead == 2
        for by, frame in ((1, 48), (1, 120), (1, 120), (-1, 48), (-1, 0), (-1, 0)):
            playing._step_shot(by)
            assert playing._playhead == frame
        playing.timeline.scrubbed.emit(50)
        assert playing._playhead == 50
        actions = {action.shortcut().toString(): action for action in playing.actions()}
        actions['.'].trigger()
        assert playing._playhead == 51

    def test_drawing_goes_to_the_plate_at_the_playhead(self, playing):
        playing.show_frame(60)
        playing._tools['eraser'].trigger()
        assert playing.drawing and playing._plate_id == 'p1' and playing._playhead == 60
        playing.select_plate('p2')
        assert playing._playhead == 120
        without = playing._cut.copy()
        without.shots[2].plates.clear()
        playing.apply_edit(without)
        playing._tools['brush'].trigger()
        assert not playing.drawing and 'no plate' in playing.statusBar().currentMessage()

    def test_sketches_in_progress_are_played(self, playing):
        sketch = playing.canvas.sketch
        playing.canvas.commit(storyboard.add_stroke(sketch, sketch.layers[0].id, line((50, 90), (250, 90))))
        playing.show_frame(0)
        image = playing.view.picture.layers[0].image
        assert image.pixelColor(100, 90) == RED
        playing.show_frame(1)
        assert playing.view.picture.layers[0].image is image

    def test_the_stage_can_be_chosen(self, playing):
        playing._stage.setCurrentIndex(playing._stage.findData('boards'))
        assert playing.view.picture.layers[0].stage == 'boards'

    def test_edits_undo_and_redo(self, playing, qapp):
        playing.timeline.selected.emit('shot', 'SH0010')
        playing._edit._length.setValue(60)
        qapp.processEvents()
        assert playing._cut.shots[0].duration == 60 and not playing.drawing and playing._cut_changed
        assert 'length' in playing.statusBar().currentMessage().lower() and playing._edit._length.value() == 60
        assert 'made for 48 frames' in playing._status.text()
        playing.undo()
        assert playing._cut.shots[0].duration == 48 and playing._selection == ('shot', 'SH0010')
        playing.redo()
        assert playing._cut.shots[0].duration == 60 and not playing.drawing
        playing.select_plate('p0')
        playing.undo()
        assert playing._cut.shots[0].duration == 60
        playing.undo_cut()
        assert playing.drawing and playing._cut.shots[0].duration == 48
        playing._cut_history = storyboard.EditHistory()
        playing.redo_cut()

    def test_drawing_undo_and_redo_leave_the_cut(self, playing):
        sketch = playing.canvas.sketch
        playing.canvas.commit(storyboard.add_stroke(sketch, sketch.layers[0].id, line((50, 90))))
        playing.undo()
        assert playing.canvas.sketch.is_empty
        playing.redo()
        assert not playing.canvas.sketch.is_empty

    def test_an_edit_can_remove_what_is_selected(self, playing):
        playing.select_plate('p2')
        playing.timeline.selected.emit('shot', 'SH0030')
        after = playing._cut.copy()
        del after.shots[2]
        playing.apply_edit(after)
        assert playing._plate_id == '' and playing._selection == ('', '') and playing._playhead == 119
        playing.undo()
        assert len(playing._cut.shots) == 3

    def test_an_edit_that_arrives_after_closing_is_dropped(self, playing, qapp):
        playing.timeline.edited.emit(playing._cut.copy(), 'late')
        playing._forget()
        qapp.processEvents()
        assert playing._cut is None
        playing.toggle_play()
        playing.show_frame(3)
        playing._step_shot(1)
        playing._choose_tool('move')

    def test_nothing_moves_during_a_stroke(self, playing):
        playing.canvas._press(QtCore.QPointF(50, 50), 1.0)
        playing.toggle_play()
        playing.show_frame(9)
        assert playing.drawing and not playing.player.playing
        playing.canvas._cancel()

    def test_sound_follows_shots_only_when_asked(self, playing):
        playing._follow.setChecked(False)
        assert not playing.timeline.follow and not playing._edit.follow


class TestSound:
    @pytest.fixture(autouse=True)
    def multimedia(self):
        with patch.object(_sound_library, 'load_multimedia', return_value=fake_multimedia()):
            yield

    def test_the_window_works_without_sound_support(self, window, project, tmp_path):
        make_wav(project.root / 'Audio' / 'a.wav')
        cut = window._cut.copy()
        cut.audio = [AudioClip('a', 'Audio/a.wav', 0, 24)]
        with patch.object(_sound_library, 'load_multimedia', return_value=None):
            assert window.open_cut(save_new_version(cut, project.path.parent))
            assert 'not supported on this computer' in window.statusBar().currentMessage()
            window.show_frame(5)
            assert window.view.picture is not None
            with patch.object(QtWidgets.QMessageBox, 'warning') as warning:
                self.add(window, make_wav(tmp_path / 'b.wav'))
            assert warning.called and len(window._cut.audio) == 1

    def settle(self, qapp, done):
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer()
        timer.timeout.connect(lambda: loop.quit() if done() else None)
        timer.start(5)
        QtCore.QTimer.singleShot(10000, loop.quit)
        loop.exec()
        timer.stop()
        assert done()

    def add(self, window, path, kind='effects'):
        with patch.object(QtWidgets.QFileDialog, 'getOpenFileName', return_value=(str(path), '')):
            window._add_sound_button.menu().actions()[storyboard.AUDIO_KINDS.index(kind)].trigger()

    def test_adding_a_sound(self, window, qapp, tmp_path):
        self.add(window, '')
        assert not window._adding
        source = make_wav(tmp_path / 'door slam.wav', 0.5)
        window.show_frame(30)
        self.add(window, source)
        self.settle(qapp, lambda: window._cut.audio)
        clip, = window._cut.audio
        assert (clip.start, clip.duration, clip.kind) == (30, 12, 'effects')
        assert clip.file == 'Sequences/SQ010/audio/SQ010_audio_door-slam_v001.wav' and window._selection == ('audio', clip.id)
        assert window.timeline._source_frames == {clip.file: 12}
        self.add(window, window._root / clip.file, 'music')
        assert len(window._cut.audio) == 2
        window.undo()
        window.undo()
        assert not window._cut.audio

    def test_sounds_that_cannot_be_used(self, window, qapp, tmp_path):
        (tmp_path / 'bad.wav').write_bytes(b'x')
        with patch.object(QtWidgets.QMessageBox, 'warning') as warning:
            self.add(window, tmp_path / 'notes.txt')
            assert warning.call_count == 1
            self.add(window, tmp_path / 'bad.wav')
            self.settle(qapp, lambda: warning.call_count == 2)
        assert not window._cut.audio and not window._adding

    def test_sounds_in_the_cut_are_loaded(self, window, qapp, project):
        make_wav(project.root / 'Audio' / 'a.wav', 0.5)
        cut = make_cut((24,))
        cut.audio = [AudioClip('a', 'Audio/a.wav', 0, 12), AudioClip('b', 'Audio/gone.wav', 0, 12)]
        assert window.open_cut(save_new_version(cut, project.path.parent))
        assert 'gone.wav will be silent' in window.statusBar().currentMessage()
        self.settle(qapp, lambda: 'Audio/a.wav' in window._library.sounds)


class TestProjectRoot:
    @pytest.mark.parametrize('project, expected', [(None, False), (SimpleNamespace(rootdir=''), False), ('here', True)])
    def test_uses_the_current_project_when_the_cut_is_inside(self, tmp_path, project, expected):
        current = SimpleNamespace(rootdir=str(tmp_path)) if project == 'here' else project
        with patch.object(_tool_window.LayeredConfig, 'instance', return_value=SimpleNamespace(current_project=current)):
            root = _tool_window._project_root_for(tmp_path / 'Sequences' / 'x.json')
            assert (root == tmp_path) if expected else root is None
            assert _tool_window._project_root_for(tmp_path.parent / 'x.json') is None

    def test_works_without_the_dedaverse_window(self, tmp_path):
        script = ('from deda.plugins.storyboard import _tool_window\n'
                  'print("root", _tool_window._current_project_root())')
        env = {**os.environ, 'HOME': str(tmp_path), 'USERPROFILE': str(tmp_path)}
        done = subprocess.run([sys.executable, '-c', script], env=env, capture_output=True, text=True, check=False)
        assert done.returncode == 0 and 'root None' in done.stdout, done.stderr


class TestPlugin:
    def test_registered_as_a_tool_that_builds_one_window(self, qapp):
        # Other tests empty the shared registry, so import the package again into a private one.
        with patch.dict(PluginRegistry._registry_, clear=True):
            importlib.reload(storyboard)
            tool = PluginRegistry().get('storyboard')
        assert isinstance(tool, Tool) and tool.load() and tool.loaded
        first = tool.initialize_window(None)
        assert isinstance(first, StoryboardWindow) and tool.initialize_window(None) is first
        tool._window_instance = None
        first.deleteLater()

    def test_main(self, qapp, project):
        with (patch.object(QtWidgets.QApplication, 'exec', return_value=0),
              patch.object(main_module.StoryboardWindow, 'open_cut') as open_cut,
              patch.object(main_module.StoryboardWindow, 'show')):
            assert main_module.main([]) == 0 and not open_cut.called
            assert main_module.main([str(project.path)]) == 0
        open_cut.assert_called_once_with(str(project.path))
