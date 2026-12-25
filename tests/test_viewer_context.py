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
"""Tests for the viewer plugin interface, :mod:`deda.core.viewer._context`.

These run without pxr.Usdviewq: the context works on a duck-typed window, so the window here is a
QMainWindow with a real Playbar and stand-ins for the USD viewport.
"""

import contextlib
import dataclasses
import logging
from types import SimpleNamespace

import pytest
from PySide6 import QtCore, QtWidgets
from pxr import Gf, Usd

from deda.core.types._element import Element
from deda.core.viewer import _context
from deda.core.viewer._context import PointerEvent, SceneView, ViewerContext, ViewportHooks
from deda.core.viewer._playbar import Playbar


def event(kind: str, button: str = 'left', *modifiers: str) -> PointerEvent:
    return PointerEvent(kind, 1.0, 2.0, button, frozenset(modifiers))


def scene_view() -> SceneView:
    return SceneView(Gf.Matrix4d(1), Gf.Matrix4d(1), (0, 0, 640, 480), 0)


class Recorder:
    """A pointer handler that remembers what it saw."""

    def __init__(self, claim: bool = False):
        self.claim = claim
        self.events = []

    def __call__(self, pointer_event: PointerEvent) -> bool:
        self.events.append(pointer_event)
        return self.claim

    @property
    def kinds(self) -> list[str]:
        return [e.kind for e in self.events]


class FakeStageView:
    """The parts of usdview's StageView the context uses. Sizes are logical, viewports physical."""

    def __init__(self, width=400, height=200, ratio=1.0):
        self.size = (width, height)
        self.ratio = ratio
        self.camera = Gf.Camera()
        self.camera.transform = Gf.Matrix4d().SetTranslate(Gf.Vec3d(0, 0, 10))
        self._cropImageToCameraViewport = False
        self.camera_viewport = None
        self.updates = 0

    def computeCameraViewport(self, aspect):
        assert aspect == self.camera.aspectRatio
        return self.camera_viewport

    def computeWindowViewport(self):
        return (0, 0, int(self.size[0] * self.ratio), int(self.size[1] * self.ratio))

    def devicePixelRatioF(self):
        return self.ratio

    def height(self):
        return self.size[1]

    def resolveCamera(self):
        return self.camera, self.camera.aspectRatio

    def update(self):
        self.updates += 1

    def width(self):
        return self.size[0]


class FakeWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.viewport_frames = []
        self._viewer = SimpleNamespace(stage=Usd.Stage.CreateInMemory(), stage_view=FakeStageView(),
                                       set_current_frame=self.viewport_frames.append,
                                       refresh_bounds=lambda: self.viewport_frames.append('bounds'))
        self._playbar = Playbar(parent=self)
        self.opened_entity = None
        self.stops = 0

    def _get_stage_fps(self):
        return 30.0

    def _stop_playback(self):
        self.stops += 1


@pytest.fixture
def window(qapp):
    win = FakeWindow()
    yield win
    win.deleteLater()


@pytest.fixture
def hooks(qapp):
    return ViewportHooks()


@pytest.fixture
def context(window, hooks):
    return ViewerContext(window, hooks)


@pytest.fixture
def messages(hooks):
    received = []
    hooks.rendererFailed.connect(received.append)
    return received


def assert_ray_through(ray: Gf.Ray, camera: Gf.Camera, x: float, y: float) -> None:
    expected = camera.frustum.ComputePickRay(Gf.Vec2d(x, y))
    assert Gf.IsClose(ray.startPoint, expected.startPoint, 1e-6)
    assert Gf.IsClose(ray.direction, expected.direction, 1e-6)


class TestDataclasses:
    def test_scene_view_and_pointer_event_are_frozen(self):
        for item in (scene_view(), event('press')):
            with pytest.raises(dataclasses.FrozenInstanceError):
                item.x = 1


class TestRenderers:
    def test_renderers_receive_the_scene_view(self, hooks):
        seen = []
        hooks.add_renderer(seen.append)
        view = scene_view()
        hooks.draw(view)
        assert seen == [view]

    def test_failing_renderer_is_dropped_and_reported(self, hooks, messages, caplog):
        calls = {'first': 0, 'second': 0}

        def first(view):
            calls['first'] += 1
            raise ValueError('boom')

        def second(view):
            calls['second'] += 1

        hooks.add_renderer(first)
        hooks.add_renderer(second)
        with caplog.at_level(logging.ERROR, logger=_context.__name__):
            hooks.draw(scene_view())
            hooks.draw(scene_view())
        assert calls == {'first': 1, 'second': 2}
        assert messages == ["Viewer plugin renderer removed: ValueError('boom')"]
        assert 'boom' in caplog.text

    def test_removed_renderer_is_not_called_and_removing_twice_is_safe(self, hooks):
        seen = []
        hooks.add_renderer(seen.append)
        hooks.remove_renderer(seen.append)
        hooks.remove_renderer(seen.append)
        hooks.draw(scene_view())
        assert seen == []

    def test_renderer_removed_by_an_earlier_one_is_not_called(self, hooks):
        seen = []
        hooks.add_renderer(lambda view: hooks.remove_renderer(seen.append))
        hooks.add_renderer(seen.append)
        hooks.draw(scene_view())
        assert seen == []

    def test_every_renderer_gets_its_own_guard_also_after_a_failure(self, hooks, messages):
        order = []

        @contextlib.contextmanager
        def guard():
            order.append('save')
            try:
                yield
            finally:
                order.append('restore')

        def broken(view):
            order.append('broken')
            raise ValueError('boom')

        hooks.add_renderer(broken)
        hooks.add_renderer(lambda view: order.append('good'))
        hooks.draw(scene_view(), guard)
        assert order == ['save', 'broken', 'restore', 'save', 'good', 'restore']
        assert len(messages) == 1

    def test_has_renderers_follows_adding_and_removing(self, hooks):
        assert hooks.has_renderers is False
        hooks.add_renderer(print)
        assert hooks.has_renderers is True
        hooks.remove_renderer(print)
        assert hooks.has_renderers is False


class TestPointer:
    @pytest.mark.parametrize('modifier', ['alt', 'meta'])
    def test_alt_and_meta_events_are_never_offered(self, hooks, modifier):
        handler = Recorder(claim=True)
        hooks.add_pointer_handler(handler)
        for kind in ('press', 'move', 'release'):
            assert hooks.dispatch(event(kind, 'left', modifier)) is False
        assert handler.events == []

    def test_shift_and_ctrl_events_are_offered(self, hooks):
        handler = Recorder(claim=True)
        hooks.add_pointer_handler(handler)
        assert hooks.dispatch(event('press', 'left', 'shift', 'ctrl')) is True
        assert handler.kinds == ['press']

    def test_claiming_a_press_captures_moves_until_release(self, hooks):
        a, b = Recorder(claim=True), Recorder(claim=True)
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        assert [hooks.dispatch(event(kind)) for kind in ('press', 'move', 'release')] == [True, True, True]
        assert a.kinds == ['press', 'move', 'release']
        assert b.kinds == []
        a.claim = False
        assert hooks.dispatch(event('press')) is True
        assert b.kinds == ['press']

    def test_unclaimed_press_reaches_every_handler_and_is_not_consumed(self, hooks):
        a, b = Recorder(), Recorder()
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        assert hooks.dispatch(event('press')) is False
        assert hooks.dispatch(event('release')) is False
        assert a.kinds == b.kinds == ['press', 'release']

    def test_hover_moves_reach_every_handler_when_nothing_is_captured(self, hooks):
        a, b = Recorder(claim=True), Recorder()
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        assert hooks.dispatch(event('move', 'none')) is False
        assert a.kinds == b.kinds == ['move']

    def test_release_with_alt_held_ends_the_capture(self, hooks):
        a, b = Recorder(claim=True), Recorder()
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        hooks.dispatch(event('press'))
        assert hooks.dispatch(event('move', 'left', 'alt')) is False
        assert hooks.dispatch(event('release', 'left', 'alt')) is True
        assert a.kinds == ['press', 'release']
        hooks.dispatch(event('move', 'none'))
        assert b.kinds == ['move']

    def test_another_button_does_not_end_the_capture(self, hooks):
        a, b = Recorder(claim=True), Recorder()
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        hooks.dispatch(event('press', 'left'))
        assert hooks.dispatch(event('press', 'right')) is True
        assert hooks.dispatch(event('release', 'right')) is True
        assert hooks.dispatch(event('move', 'left')) is True
        assert a.kinds == ['press', 'move']
        assert b.kinds == []

    def test_a_new_press_of_the_captured_button_means_the_release_was_lost(self, hooks):
        a, b = Recorder(claim=True), Recorder(claim=True)
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        hooks.dispatch(event('press'))
        a.claim = False
        assert hooks.dispatch(event('press')) is True
        assert b.kinds == ['press']

    @pytest.mark.parametrize('modifier', ['alt', 'meta'])
    def test_a_camera_press_of_the_captured_button_after_a_lost_release_ends_the_capture(self, hooks, modifier):
        handler = Recorder(claim=True)
        hooks.add_pointer_handler(handler)
        hooks.dispatch(event('press'))
        assert hooks.dispatch(event('press', 'left', modifier)) is False
        # Alt let go before the button: the camera still needs this release to end its drag
        assert hooks.dispatch(event('release')) is False
        assert handler.kinds == ['press', 'release', 'release']  # told at once, then offered like any other

    @pytest.mark.parametrize('modifiers', [(), ('alt',)])
    def test_a_move_without_a_button_ends_a_drag_whose_release_was_lost(self, hooks, modifiers):
        a, b = Recorder(claim=True), Recorder()
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        hooks.dispatch(event('press', 'right'))
        assert hooks.dispatch(event('move', 'none', *modifiers)) is False
        assert [(e.kind, e.button) for e in a.events[:2]] == [('press', 'right'), ('release', 'right')]
        hover = [] if modifiers else ['move']                            # Alt moves are the camera's
        assert a.kinds[2:] == hover and b.kinds == hover

    def test_captured_only_offers_nothing_but_the_drag_in_progress(self, hooks):
        handler = Recorder(claim=True)
        hooks.add_pointer_handler(handler)
        for item in (event('press'), event('move', 'none'), event('release')):
            assert hooks.dispatch(item, captured_only=True) is False
        assert handler.events == []
        hooks.dispatch(event('press'))
        assert hooks.dispatch(event('move'), captured_only=True) is True
        assert hooks.dispatch(event('release'), captured_only=True) is True
        assert handler.kinds == ['press', 'move', 'release']
        hooks.dispatch(event('press'))
        assert hooks.dispatch(event('move', 'none'), captured_only=True) is False
        assert handler.kinds[3:] == ['press', 'release']                 # the lost release, and no hover

    def test_a_camera_press_of_another_button_keeps_the_capture(self, hooks):
        handler = Recorder(claim=True)
        hooks.add_pointer_handler(handler)
        hooks.dispatch(event('press'))
        assert hooks.dispatch(event('press', 'right', 'alt')) is False
        assert hooks.dispatch(event('move')) is True
        assert handler.kinds == ['press', 'move']

    def test_removing_the_capturing_handler_ends_the_capture(self, hooks):
        a, b = Recorder(claim=True), Recorder()
        hooks.add_pointer_handler(a)
        hooks.add_pointer_handler(b)
        hooks.dispatch(event('press'))
        hooks.remove_pointer_handler(a)
        hooks.remove_pointer_handler(a)
        assert hooks.dispatch(event('move')) is False
        assert b.kinds == ['move']

    def test_handler_removed_by_an_earlier_one_is_not_offered_the_event(self, hooks):
        removed = Recorder(claim=True)

        def remover(pointer_event):
            hooks.remove_pointer_handler(removed)
            return False

        hooks.add_pointer_handler(remover)
        hooks.add_pointer_handler(removed)
        assert hooks.dispatch(event('press')) is False
        assert removed.events == []

    def test_handler_that_removes_itself_on_press_does_not_capture(self, hooks):
        other = Recorder()

        def once(pointer_event):
            hooks.remove_pointer_handler(once)
            return True

        hooks.add_pointer_handler(once)
        hooks.add_pointer_handler(other)
        assert hooks.dispatch(event('press')) is True
        hooks.dispatch(event('move'))
        assert other.kinds == ['move']

    def test_failing_handler_is_dropped_reported_and_the_next_one_is_offered_the_press(
            self, hooks, messages, caplog):
        calls = []

        def broken(pointer_event):
            calls.append(pointer_event)
            raise ValueError('boom')

        good = Recorder(claim=True)
        hooks.add_pointer_handler(broken)
        hooks.add_pointer_handler(good)
        with caplog.at_level(logging.ERROR, logger=_context.__name__):
            assert hooks.dispatch(event('press')) is True
        hooks.dispatch(event('release'))
        hooks.dispatch(event('press'))
        assert len(calls) == 1
        assert messages == ["Viewer plugin pointer handler removed: ValueError('boom')"]
        assert good.kinds == ['press', 'release', 'press']
        assert 'boom' in caplog.text

    def test_handler_failing_mid_drag_releases_the_capture(self, hooks, messages):
        def broken(pointer_event):
            if pointer_event.kind == 'move':
                raise RuntimeError('lost')
            return True

        other = Recorder()
        hooks.add_pointer_handler(broken)
        hooks.add_pointer_handler(other)
        hooks.dispatch(event('press'))
        assert hooks.dispatch(event('move')) is True
        assert messages == ["Viewer plugin pointer handler removed: RuntimeError('lost')"]
        assert hooks.dispatch(event('move')) is False
        assert other.kinds == ['move']


class TestContext:
    def test_stage_frame_and_fps_come_from_the_window(self, context, window):
        window._playbar.setFrame(7)
        assert context.stage is window._viewer.stage
        assert context.frame == 7
        assert context.fps == 30.0

    def test_playbar_changes_are_re_emitted(self, context, window):
        frames = []
        context.frameChanged.connect(frames.append)
        window._playbar.setFrame(12)
        assert frames and set(frames) == {12}

    def test_show_frame_moves_the_playbar_without_frame_changed(self, context, window):
        frames, playbar_frames = [], []
        context.frameChanged.connect(frames.append)
        window._playbar.frameChanged.connect(playbar_frames.append)
        context.show_frame(42)
        assert window._playbar.frame() == 42
        assert window._playbar._frame_label.text() == '42'
        assert frames == [] and playbar_frames == []
        assert not window._playbar.signalsBlocked()

    def test_show_frame_moves_the_stage_time_to_the_clamped_playbar_frame(self, context, window):
        window._playbar.setFrameRange(1, 10)
        context.show_frame(7)
        context.show_frame(99)
        assert window.viewport_frames == [7, 10]

    def test_show_frame_leaves_blocked_signals_blocked(self, context, window):
        window._playbar.blockSignals(True)
        context.show_frame(3)
        assert window._playbar.signalsBlocked()

    def test_set_frame_range_extends_the_timeline_without_frame_changed(self, context, window):
        window._playbar.setFrameRange(10, 50)
        frames = []
        context.frameChanged.connect(frames.append)
        context.set_frame_range(20, 80)
        assert window._playbar.frameRange() == (10, 80)
        context.set_frame_range(1, 5)
        assert window._playbar.frameRange() == (1, 80)
        assert frames == []
        assert not window._playbar.signalsBlocked()

    def test_stage_and_mode_signals_carry_their_values(self, context):
        stages, modes = [], []
        context.stageChanged.connect(stages.append)
        context.modeChanged.connect(modes.append)
        stage = Usd.Stage.CreateInMemory()
        context.stageChanged.emit(stage)
        context.modeChanged.emit('2d')
        assert stages == [stage] and modes == ['2d']

    def test_add_dock_adds_a_toggle_to_the_plugins_menu(self, context, window):
        window.menuBar().addMenu('&File')
        assert [a.text() for a in window.menuBar().actions()] == ['&File']
        area = QtCore.Qt.DockWidgetArea.LeftDockWidgetArea
        widget = QtWidgets.QLabel('panel')
        first = context.add_dock(widget, 'Smoke', area)
        second = context.add_dock(QtWidgets.QLabel(), 'Fire', area)
        assert first.widget() is widget
        assert first.windowTitle() == 'Smoke'
        assert first.objectName() and first.objectName() != second.objectName()
        assert window.dockWidgetArea(first) == area
        assert [a.text() for a in window.menuBar().actions()] == ['&File', 'Plugins']
        menu = window.menuBar().actions()[1].menu()
        assert menu.actions() == [first.toggleViewAction(), second.toggleViewAction()]

    def test_renderers_and_handlers_are_added_to_and_removed_from_the_hooks(self, context, hooks):
        seen, handler = [], Recorder()
        context.add_scene_renderer(seen.append)
        context.add_pointer_handler(handler)
        hooks.draw(scene_view())
        hooks.dispatch(event('press'))
        context.remove_scene_renderer(seen.append)
        context.remove_pointer_handler(handler)
        hooks.draw(scene_view())
        hooks.dispatch(event('press'))
        assert len(seen) == 1 and len(handler.events) == 1

    def test_refresh_bounds_goes_to_the_viewport(self, context, window):
        context.refresh_bounds()
        assert window.viewport_frames == ['bounds']

    def test_small_services_go_to_the_window(self, context, window):
        context.stop_playback()
        context.request_redraw()
        context.show_message('saved')
        assert window.stops == 1
        assert window._viewer.stage_view.updates == 1
        assert window.statusBar().currentMessage() == 'saved'


class TestCameraRay:
    @pytest.mark.parametrize('pixel, ndc', [
        ((0, 0), (-1, 1)), ((400, 200), (1, -1)), ((200, 100), (0, 0)), ((300, 50), (0.5, 0.5))])
    def test_logical_pixels_from_the_top_left(self, context, window, pixel, ndc):
        assert_ray_through(context.camera_ray(*pixel), window._viewer.stage_view.camera, *ndc)

    def test_cropped_image_on_a_high_dpi_screen(self, context, window):
        view = window._viewer.stage_view
        view.ratio = 2.0
        view._cropImageToCameraViewport = True
        view.camera_viewport = (100, 0, 600, 400)  # physical pixels: pillarboxed
        assert_ray_through(context.camera_ray(50, 0), view.camera, -1, 1)
        assert_ray_through(context.camera_ray(350, 200), view.camera, 1, -1)

    @pytest.mark.parametrize('size', [(0, 200), (400, 0)])
    def test_zero_size_gives_the_ray_through_the_centre(self, context, window, size):
        view = window._viewer.stage_view
        view.size = size
        assert_ray_through(context.camera_ray(5, 5), view.camera, 0, 0)

    def test_empty_camera_viewport_gives_the_ray_through_the_centre(self, context, window):
        view = window._viewer.stage_view
        view._cropImageToCameraViewport = True
        view.camera_viewport = (0, 0, 0, 0)
        assert_ray_through(context.camera_ray(5, 5), view.camera, 0, 0)


class TestContentRoot:
    def test_content_root_is_none_without_an_open_entity(self, context):
        assert context.content_root is None

    def test_content_root_is_the_entity_rootdir(self, context, window, tmp_path):
        window.opened_entity = SimpleNamespace(rootdir=str(tmp_path))
        assert context.content_root == tmp_path

    def test_an_element_uses_the_rootdir_of_its_asset(self, context, window, tmp_path):
        window.opened_entity = Element('model', SimpleNamespace(rootdir=tmp_path))
        assert context.content_root == tmp_path

    def test_content_root_is_none_when_the_directory_is_missing(self, context, window, tmp_path):
        window.opened_entity = SimpleNamespace(rootdir=tmp_path / 'gone')
        assert context.content_root is None
