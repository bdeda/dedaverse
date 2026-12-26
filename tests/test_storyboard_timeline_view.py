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
"""Tests for the timeline widget and the edit panel (offscreen)."""
import numpy as np
import pytest
from PySide6 import QtCore, QtGui, QtWidgets

from deda.plugins.storyboard import ENVELOPE_STEP, SAMPLE_RATE, AudioClip, Plate
from deda.plugins.storyboard._edit_panel import EditPanel
from deda.plugins.storyboard._timeline_view import TimelineView
from storyboard_helpers import dissolve, make_cut, make_take

LEFT, NONE = QtCore.Qt.MouseButton.LeftButton, QtCore.Qt.MouseButton.NoButton
KEYS = QtCore.Qt.KeyboardModifier
EVENTS = QtCore.QEvent.Type


def sample_cut():
    cut = make_cut()
    cut.shots[1].plates.append(Plate(id='q', file='q_v001.png', start=30))
    cut.shots[1].takes.append(make_take('t1'))
    cut.shots[1].transition_in = dissolve(12)
    cut.audio = [AudioClip('a0', 'x/a.wav', 60, 20), AudioClip('m0', 'x/m.wav', 0, 140, kind='music')]
    return cut


@pytest.fixture
def view(qapp):
    widget = TimelineView()
    widget.resize(900, widget.height())
    widget.show()
    widget.set_cut(sample_cut())
    widget.fit()
    widget.edits, widget.frames, widget.picked = [], [], []
    widget.edited.connect(lambda cut, label: widget.edits.append((cut, label)))
    widget.scrubbed.connect(widget.frames.append)
    widget.selected.connect(lambda kind, item: widget.picked.append((kind, item)))
    yield widget
    widget.close()
    widget.deleteLater()


def send(view, kind, x, y, button=NONE, buttons=NONE, keys=KEYS.NoModifier):
    point = QtCore.QPointF(x, y)
    QtWidgets.QApplication.sendEvent(view, QtGui.QMouseEvent(kind, point, view.mapToGlobal(point), button, buttons, keys))


def drag(view, lane, start, end, keys=KEYS.NoModifier, release=True):
    y = 5 if lane == 'ruler' else view.lane_top(lane) + 8
    first, last = view.frame_to_x(start), view.frame_to_x(end)
    send(view, EVENTS.MouseButtonPress, first, y, LEFT, LEFT, keys)
    for x in ((first + last) / 2, last):
        send(view, EVENTS.MouseMove, x, y, NONE, LEFT, keys)
    if release:
        send(view, EVENTS.MouseButtonRelease, last, y, LEFT, NONE, keys)


class TestTimelineView:
    def test_scrubbing(self, view):
        drag(view, 'ruler', 10.5, 20.5)
        assert view.frames[0] == 10 and view.frames[-1] == 20 and not view.edits
        drag(view, 'effects', 5.5, 999)
        assert view.frames[-1] == 143 and view.picked == [('', '')]

    def test_changing_a_length(self, view):
        drag(view, 'shots', 48, 58)
        cut, label = view.edits[0]
        assert cut.shots[0].duration == 58 and cut.audio[0].start == 70 and label == 'Change shot'
        assert view._cut.shots[0].duration == 48 and view.picked == [('shot', 'SH0010')]
        view.follow = False
        drag(view, 'shots', 48, 58, KEYS.AltModifier)
        assert [shot.duration for shot in view.edits[1][0].shots] == [58, 62, 24] and view.edits[1][0].audio[0].start == 60

    def test_dragging_other_things(self, view):
        drag(view, 'plates', 78, 88)
        drag(view, 'shots', 20, 90)
        drag(view, 'dialogue', 70, 61)
        assert view.edits[0][0].shots[1].plates[1].start == 40
        assert view.edits[1][0].shots[0].id == 'SH0020'
        assert view.edits[2][0].audio[0].start == 51

    def test_snapping_unless_shift_is_held(self, view):
        drag(view, 'dialogue', 70, 58.7)
        drag(view, 'dialogue', 70, 58.7, KEYS.ShiftModifier)
        assert [cut.audio[0].start for cut, _ in view.edits] == [48, 49]

    def test_trims_stop_at_the_end_of_the_file(self, view):
        view.set_sounds({}, {'x/a.wav': 25})
        drag(view, 'dialogue', 80, 100, KEYS.ShiftModifier)
        assert view.edits[0][0].audio[0].duration == 25

    def test_a_click_selects_and_moves_the_playhead(self, view):
        drag(view, 'shots', 60.5, 60.5)
        drag(view, 'dialogue', 70, 70)
        drag(view, 'final', 60, 70)
        assert view.picked == [('shot', 'SH0020'), ('audio', 'a0'), ('take', 't1')]
        assert view.frames == [60] and not view.edits

    def test_dragging_back_changes_nothing(self, view):
        y, x = view.lane_top('shots') + 8, view.frame_to_x(48)
        send(view, EVENTS.MouseButtonPress, x, y, LEFT, LEFT)
        send(view, EVENTS.MouseMove, x + 40, y, NONE, LEFT)
        assert view.dragging and view._shown.shots[0].duration > 48
        send(view, EVENTS.MouseMove, x + 1, y, NONE, LEFT)
        send(view, EVENTS.MouseButtonRelease, x + 1, y, LEFT, NONE)
        assert not view.edits and view._shown is view._cut

    def test_limits_reached_without_a_change(self, view):
        cut = make_cut((1, 5))
        view.set_cut(cut)
        view.fit()
        drag(view, 'shots', 1, 0, KEYS.ShiftModifier)
        assert not view.edits

    def test_escape_cancels(self, view):
        drag(view, 'shots', 48, 60, release=False)
        for key in (QtCore.Qt.Key.Key_A, QtCore.Qt.Key.Key_Escape):
            assert view.dragging
            QtWidgets.QApplication.sendEvent(view, QtGui.QKeyEvent(EVENTS.KeyPress, key, KEYS.NoModifier))
        assert not view.dragging and view._shown is view._cut

    def test_ignored_input(self, view):
        y = view.lane_top('shots') + 5
        send(view, EVENTS.MouseButtonPress, 10, y, LEFT, LEFT)
        send(view, EVENTS.MouseButtonPress, 200, y, QtCore.Qt.MouseButton.RightButton)
        send(view, EVENTS.MouseButtonRelease, 200, y, QtCore.Qt.MouseButton.RightButton)
        send(view, EVENTS.MouseButtonRelease, 200, y, LEFT)
        assert not view.picked and view._hit(10, y) is None and view._hit(200, 9999) is None

    def test_the_cursor_shows_what_can_be_dragged(self, view):
        for lane, frame, shape in (('shots', 48, 'SizeHorCursor'), ('shots', 20, 'ArrowCursor'), ('final', 48, 'ArrowCursor')):
            send(view, EVENTS.MouseMove, view.frame_to_x(frame), view.lane_top(lane) + 8)
            assert view.cursor().shape() == getattr(QtCore.Qt.CursorShape, shape)

    def test_zoom_and_scroll(self, view):
        def wheel(steps, keys):
            point = QtCore.QPointF(400, 50)
            QtWidgets.QApplication.sendEvent(view, QtGui.QWheelEvent(
                point, view.mapToGlobal(point), QtCore.QPoint(), QtCore.QPoint(0, 120 * steps), NONE, keys,
                QtCore.Qt.ScrollPhase.NoScrollPhase, False))
        before = view._frame(400)
        wheel(4, KEYS.ControlModifier)
        assert view._scale > 10 and view._frame(400) == pytest.approx(before, abs=0.2)
        at = view._bar.value()
        wheel(-1, KEYS.NoModifier)
        assert view._bar.value() == at + 80
        view.set_playhead(143)
        assert 78 <= view.frame_to_x(143) < 900 and view.playhead == 143
        wheel(-99, KEYS.ControlModifier)
        assert view._scale == 0.05

    def test_painting(self, view):
        still = view.grab().toImage()
        assert view._still is not None
        cached = view._still.cacheKey()
        view.set_playhead(100)
        moved = view.grab().toImage()
        assert view._still.cacheKey() == cached and moved != still
        levels = np.ones(SAMPLE_RATE // ENVELOPE_STEP * 2, dtype=np.float32)
        view.set_sounds({'x/m.wav': levels, 'x/a.wav': levels}, {})
        assert view.grab().toImage() != moved
        view.select('shot', 'SH0010')
        selected = view.grab().toImage()
        view._cut.shots[1].takes[0].shot_frames = 5
        view.set_cut(view._cut)
        assert view.grab().toImage() != selected
        view._set_scale(40)
        for value in (0, 2000, view._bar.maximum()):
            view._bar.setValue(value)
            assert not view.grab().isNull()
        view._set_scale(0.05)
        assert not view.grab().isNull()
        view.set_cut(make_cut((9000,)))
        view._cut.audio = [AudioClip('s', 'x/a.wav', 0, 10)]
        view.set_cut(view._cut)
        view._set_scale(10)
        view._bar.setValue(100)
        assert not view.grab().isNull()

    def test_empty(self, view):
        view.select('audio', 'a0')
        view.set_cut(None)
        view.fit()
        drag(view, 'ruler', 1, 5)
        assert view._selection == ('', '') and not view.frames and not view.grab().isNull()


class TestEditPanel:
    @pytest.fixture
    def panel(self, qapp):
        widget = EditPanel()
        widget.edits, widget.said = [], []
        widget.edited.connect(lambda cut, label: widget.edits.append((cut, label)))
        widget.message.connect(widget.said.append)
        yield widget
        widget.deleteLater()

    def test_shows_what_is_selected(self, panel):
        cut = sample_cut()
        assert not panel._hint.isHidden()
        panel.set_state(cut, 'shot', 'SH0020', 0)
        assert panel._length.value() == 72 and panel._transition.currentText() == 'dissolve'
        assert panel._frames.value() == 12 and panel._merge.isEnabled() and panel._sound_box.isHidden()
        panel.set_state(cut, 'shot', 'SH0010', 0)
        assert not panel._transition.isEnabled() and not panel._frames.isEnabled()
        panel.set_state(cut, 'audio', 'm0', 0)
        assert panel._kind.currentText() == 'music' and panel._shot_box.isHidden()
        assert not panel.edits

    def test_shot_edits(self, panel):
        cut = sample_cut()
        panel.set_state(cut, 'shot', 'SH0010', 20)
        panel._length.setValue(50)
        assert panel.edits[-1][0].shots[0].duration == 50 and panel.edits[-1][0].audio[0].start == 62
        panel.follow = False
        panel._length.setValue(52)
        assert panel.edits[-1][0].audio[0].start == 60
        panel._split.click()
        assert [shot.id for shot in panel.edits[-1][0].shots] == ['SH0010', 'SH0015', 'SH0020', 'SH0030']
        assert [shot.duration for shot in panel.edits[-1][0].shots][:2] == [20, 28]
        assert len(cut.shots) == 3

    def test_transition_edits(self, panel):
        panel.set_state(sample_cut(), 'shot', 'SH0030', 0)
        panel._transition.setCurrentText('wipe')
        assert panel.edits[-1][0].shots[2].transition_in.frames == 12
        panel.set_state(panel.edits[-1][0], 'shot', 'SH0030', 0)
        panel._frames.setValue(8)
        panel._curve.setCurrentText('ease_in')
        assert panel.edits[-2][0].shots[2].transition_in.frames == 8
        assert panel.edits[-1][0].shots[2].transition_in.curve == 'ease_in'
        panel._transition.setCurrentText('match')
        assert panel.edits[-1][0].shots[2].transition_in.frames == 0

    def test_refused_edits_are_explained(self, panel):
        panel.set_state(sample_cut(), 'shot', 'SH0020', 60)
        panel._split.click()
        panel._merge.click()
        assert not panel.edits and len(panel.said) == 2 and 'takes' in panel.said[0]
        panel.set_playhead(0)
        panel.set_state(make_cut(), 'shot', 'SH0010', 0)
        panel._split.click()
        assert 'inside shot' in panel.said[2]
        panel._merge.click()
        assert panel.edits[-1][0].shots[0].duration == 120

    def test_sound_edits(self, panel):
        panel.set_state(sample_cut(), 'audio', 'a0', 0)
        panel._gain.setValue(-6)
        panel._kind.setCurrentText('effects')
        panel._remove.click()
        assert panel.edits[0][0].audio[0].gain_db == -6 and panel.edits[1][0].audio[0].kind == 'effects'
        assert [clip.id for clip in panel.edits[2][0].audio] == ['m0']
