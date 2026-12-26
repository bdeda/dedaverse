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
"""Tests for starting a Storyboard Studio cut from a script and filling it with images (offscreen)."""
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from deda.plugins.storyboard import (add_plates, create_cut, import_plate, load_cut, next_sequence_name, parse_script,
                                     plate_ranges, read_script, validate_cut)
from deda.plugins.storyboard import _tool_window
from deda.plugins.storyboard._new_cut_dialog import NewCutDialog
from deda.plugins.storyboard._tool_window import StoryboardWindow
from storyboard_helpers import make_cut

SCRIPT = """Title: The Lamp

INT. WORKSHOP - NIGHT

Mara lifts the lamp and turns it slowly in the light of the window.

MARA
It still works.

EXT. HARBOUR - DAWN

The boats leave one by one.
"""
ACCEPTED = QtWidgets.QDialog.DialogCode.Accepted


def picture(path, color='#808080'):
    image = QtGui.QImage(64, 36, QtGui.QImage.Format.Format_RGB32)
    image.fill(QtGui.QColor(color))
    path.parent.mkdir(parents=True, exist_ok=True)
    assert image.save(str(path))
    return path


def starts(shot):
    return [hold.start for hold in plate_ranges(shot)]


@pytest.fixture
def script(tmp_path):
    path = tmp_path / 'lamp.fountain'
    path.write_text(SCRIPT, encoding='utf-8')
    return path


@pytest.fixture
def root(tmp_path):
    folder = tmp_path / 'project'
    folder.mkdir()
    return folder


@pytest.fixture
def dialog(qapp, root):
    widget = NewCutDialog(root)
    yield widget
    widget.deleteLater()


@pytest.fixture
def window(qapp):
    with patch.object(_tool_window, '_current_project_root', return_value=None):
        widget = StoryboardWindow()
        yield widget
        widget._forget()
        widget.deleteLater()


@pytest.fixture
def opened(window, root, script):
    """The window with a new cut open: SH0010 and SH0020, no plates."""
    assert window.open_cut(create_cut(root, 'SQ010', read_script(script)))
    return window


class TestCreateCut:
    def test_makes_one_shot_for_each_scene(self, root, script):
        path = create_cut(root, 'SQ010', read_script(script), fps=25, width=2048, height=858)
        assert path == root / 'Sequences' / 'SQ010' / 'edit' / 'SQ010_edit_cut_v001.json'
        cut = load_cut(path)
        assert [(shot.id, shot.description) for shot in cut.shots] == [
            ('SH0010', 'INT. WORKSHOP - NIGHT'), ('SH0020', 'EXT. HARBOUR - DAWN')]
        assert (cut.fps, cut.width, cut.height, validate_cut(cut)) == (25, 2048, 858, [])

    def test_never_replaces_a_cut(self, root, script):
        path = create_cut(root, 'SQ010', read_script(script))
        before = path.read_bytes()
        with pytest.raises(FileExistsError, match='SQ010 already has a cut, SQ010_edit_cut_v001.json'):
            create_cut(root, 'SQ010', read_script(script))
        assert path.read_bytes() == before and len(list(path.parent.iterdir())) == 1

    @pytest.mark.parametrize('name', ['', '10', 'SQ 010', '../SQ010', 'a/b'])
    def test_rejects_a_name_that_is_not_a_prim_name(self, root, script, name):
        with pytest.raises(ValueError, match='is not a sequence name'):
            create_cut(root, name, read_script(script))
        assert not list(root.iterdir())

    def test_rejects_a_missing_project_and_an_empty_script(self, root, script):
        with pytest.raises(ValueError, match='does not exist'):
            create_cut(root / 'gone', 'SQ010', read_script(script))
        with pytest.raises(ValueError, match='no scenes'):
            create_cut(root, 'SQ010', parse_script(''))

    @pytest.mark.parametrize('names, expected', [
        ([], 'SQ010'), (['SQ010', 'SQ020', 'Opening'], 'SQ030'), (['SQ015'], 'SQ020'), (['SQ0100'], 'SQ110')])
    def test_next_sequence_name(self, root, names, expected):
        for name in names:
            (root / 'Sequences' / name).mkdir(parents=True)
        assert next_sequence_name(root) == expected

    def test_read_script_rejects_other_formats_and_empty_files(self, tmp_path):
        for name, text, problem in (('a.pdf', 'x', 'Export the script'), ('a.txt', ' ', 'has no scenes')):
            (tmp_path / name).write_text(text)
            with pytest.raises(ValueError, match=problem):
                read_script(tmp_path / name)
        with pytest.raises(FileNotFoundError):
            read_script(tmp_path / 'gone.txt')


class TestAddPlates:
    def test_share_an_empty_shot(self):
        cut = make_cut((48,))
        cut.shots[0].plates.clear()
        plates = add_plates(cut, 'SH0010', ['a.png', 'b_v007.png', 'c_v000.png'])
        assert starts(cut.shots[0]) == [0, 16, 32] and cut.shots[0].plates == plates
        assert [plate.version for plate in plates] == [1, 7, 1] and validate_cut(cut) == []

    def test_share_only_the_time_of_the_last_plate(self):
        cut = make_cut((48,))
        add_plates(cut, 'SH0010', ['b.png'])
        add_plates(cut, 'SH0010', ['c.png', 'd.png'])
        assert starts(cut.shots[0]) == [0, 24, 32, 40]

    def test_needs_a_frame_for_each_plate(self):
        cut = make_cut((3,))
        add_plates(cut, 'SH0010', ['b.png', 'c.png'])
        assert starts(cut.shots[0]) == [0, 1, 2]
        with pytest.raises(ValueError, match='Make the shot longer'):
            add_plates(cut, 'SH0010', ['d.png'])
        assert len(cut.shots[0].plates) == 3

    def test_unknown_shot(self):
        with pytest.raises(KeyError):
            add_plates(make_cut(), 'SH0999', ['a.png'])


class TestImportPlate:
    def test_uses_an_image_in_the_project_where_it_is(self, root):
        assert import_plate(root, '/Sequences/SQ010', 'SH0010', picture(root / 'Art' / 'a b.png')) == 'Art/a b.png'

    def test_copies_an_image_from_outside_under_a_name_of_its_own(self, root, tmp_path):
        sources = [picture(tmp_path / 'one' / 'my board_v004.png'), picture(tmp_path / 'two' / 'my board.png', 'red'),
                   picture(tmp_path / '!.png')]
        files = [import_plate(root, '/Sequences/SQ010', 'SH0010', source) for source in sources]
        folder = 'Sequences/SQ010/SH0010/boards/SH0010_boards_'
        assert files == [f'{folder}my-board_v001.png', f'{folder}my-board-2_v001.png', f'{folder}plate_v001.png']
        assert (root / files[1]).read_bytes() == sources[1].read_bytes()


class TestNewCutDialog:
    def test_shows_what_the_script_gives_and_saves_it(self, dialog, root, script):
        assert dialog.sequence.text() == 'SQ010' and not dialog.create.isEnabled()
        with patch.object(QtWidgets.QFileDialog, 'getOpenFileName', return_value=(str(script), '')):
            dialog._choose_script()
        assert dialog.summary.text().startswith('2 scene(s), one shot each, about 00:00:0')
        dialog.fps.setCurrentIndex(dialog.fps.findData(25.0))
        dialog.size_box.setCurrentIndex(1)
        dialog.create.click()
        assert dialog.result() == ACCEPTED
        cut = load_cut(dialog.path)
        assert (len(cut.shots), cut.fps, cut.width, cut.height) == (2, 25.0, 2048, 858)

    def test_shows_a_problem_and_stays_open(self, dialog, root, script):
        create_cut(root, 'SQ010', read_script(script))
        dialog.accept()
        assert dialog.path is None and 'Choose a script' in dialog.summary.text()
        dialog.script.setText(str(script.with_name('gone.txt')))
        dialog.accept()
        assert 'gone.txt' in dialog.summary.text() and not dialog.create.isEnabled()
        dialog.script.setText(str(script))
        dialog.accept()
        assert 'already has a cut' in dialog.summary.text() and dialog.path is None and dialog.result() != ACCEPTED

    def test_suggests_the_next_name_until_one_is_typed(self, qapp, root, script):
        create_cut(root, 'SQ010', read_script(script))
        dialog = NewCutDialog(None)
        assert dialog.sequence.text() == ''
        for answer, expected in ((str(root), 'SQ020'), (str(root.parent), 'SQ010'), ('', 'SQ010')):
            with patch.object(QtWidgets.QFileDialog, 'getExistingDirectory', return_value=answer):
                dialog._choose_root()
            assert dialog.sequence.text() == expected
        dialog.sequence.setText('Opening')
        dialog.root.setText(str(root))
        dialog.root.editingFinished.emit()
        assert dialog.sequence.text() == 'Opening'
        dialog.deleteLater()

    def test_browse_buttons(self, dialog):
        with (patch.object(QtWidgets.QFileDialog, 'getOpenFileName', return_value=('', '')) as script,
              patch.object(QtWidgets.QFileDialog, 'getExistingDirectory', return_value='') as folder):
            for button in dialog.findChildren(QtWidgets.QPushButton):
                if button.text() == 'Browse...':
                    button.click()
        assert script.call_count == folder.call_count == 1


class TestWindow:
    def fake_dialog(self, path, result=ACCEPTED):
        return patch.object(_tool_window, 'NewCutDialog',
                            return_value=SimpleNamespace(exec=lambda: result, path=path))

    def test_new_cut_opens_it(self, window, root, script):
        path = create_cut(root, 'SQ010', read_script(script))
        with self.fake_dialog(path):
            assert window.new_cut()
        assert window._cut_path == path and not window.drawing and 'SQ010 cut v001' in window.windowTitle()
        assert window._shots.topLevelItem(0).toolTip(0) == 'INT. WORKSHOP - NIGHT'

    def test_cancelling_keeps_the_open_cut_and_its_changes(self, opened):
        opened.apply_edit(opened._cut.copy())
        buttons = QtWidgets.QMessageBox.StandardButton
        with patch.object(QtWidgets.QMessageBox, 'question', return_value=buttons.Cancel):
            assert not opened.new_cut()
        with (patch.object(QtWidgets.QMessageBox, 'question', return_value=buttons.Discard) as question,
              self.fake_dialog(None, QtWidgets.QDialog.DialogCode.Rejected)):
            assert not opened.new_cut()
        assert question.call_count == 1 and opened._cut_changed

    def test_dialog_starts_in_the_open_project(self, opened, root):
        with self.fake_dialog(None, QtWidgets.QDialog.DialogCode.Rejected) as dialog:
            opened.new_cut()
        assert dialog.call_args.args[0] == root.resolve()

    def test_clicking_a_shot_goes_to_it(self, opened):
        opened._shots.itemClicked.emit(opened._shots.topLevelItem(1), 0)
        assert opened._playhead == opened._cut.shots[0].duration
        assert opened._add_plates_button.text() == 'Add images to SH0020...'
        opened._shots.itemClicked.emit(QtWidgets.QTreeWidgetItem(['a plate']), 0)
        assert opened._playhead == opened._cut.shots[0].duration

    def add(self, window, *paths):
        with patch.object(QtWidgets.QFileDialog, 'getOpenFileNames', return_value=([str(path) for path in paths], '')):
            window._add_plates_button.click()

    def test_adds_images_in_name_order_as_one_step(self, opened, root, tmp_path):
        opened._shots.itemClicked.emit(opened._shots.topLevelItem(1), 0)
        self.add(opened, picture(tmp_path / 'b10.png'), picture(root / 'Art' / 'b2.png'), picture(tmp_path / 'B1.png'))
        shot = opened._cut.shots[1]
        assert [plate.file.rpartition('/')[2] for plate in shot.plates] == [
            'SH0020_boards_B1_v001.png', 'b2.png', 'SH0020_boards_b10_v001.png']
        assert opened._playhead == opened._cut.shots[0].duration and opened._cut_changed
        opened.undo_cut()
        assert not opened._cut.shots[1].plates

    def test_added_plates_can_be_drawn_on(self, opened, tmp_path):
        self.add(opened, picture(tmp_path / 'a.png'))
        opened.select_plate(opened._cut.shots[0].plates[0].id)
        assert opened.drawing and opened.canvas.sketch.width == 64

    def test_problems_change_nothing(self, opened, root, tmp_path):
        self.add(opened)
        bad = tmp_path / 'z.png'
        bad.write_text('not an image')
        many = [picture(tmp_path / 'a.png')] * (opened._cut.shots[0].duration + 1)
        with patch.object(QtWidgets.QMessageBox, 'warning') as warning:
            self.add(opened, many[0], bad)
            self.add(opened, *many)
        assert ['Cannot read image' in warning.call_args_list[0].args[2],
                'Make the shot longer' in warning.call_args_list[1].args[2]] == [True, True]
        assert not opened._cut_changed and not (root / 'Sequences' / 'SQ010' / 'SH0010').exists()

    def test_button_needs_a_shot(self, window):
        assert not window._add_plates_button.isEnabled()

    def test_whole_flow_through_the_real_dialog(self, window, qapp, root, script):
        def fill():
            dialog = qapp.activeModalWidget()
            dialog.root.setText(str(root))
            dialog.root.editingFinished.emit()
            dialog.script.setText(str(script))
            dialog.script.editingFinished.emit()
            dialog.create.click()
        QtCore.QTimer.singleShot(0, fill)
        assert window.new_cut() and window._sequence == '/Sequences/SQ010' and len(window._cut.shots) == 2
