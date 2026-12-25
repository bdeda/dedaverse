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
"""What viewer plugins see of the USD viewer: its stage, playbar, menus and 3D viewport.

This module works on the window it is given and imports neither the window nor the usdview widgets,
so it loads with a plain usd-core build.
"""

__all__ = ['PointerEvent', 'SceneView', 'ViewerContext', 'ViewportHooks']

import logging
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from pxr import Gf, Usd
from PySide6 import QtCore, QtWidgets

from deda.core.types._element import Element

log = logging.getLogger(__name__)

_MESSAGE_MS = 10000


@dataclass(frozen=True)
class PointerEvent:
    """A mouse event over the 3D viewport.

    ``x`` and ``y`` are logical pixels from the top left corner. ``modifiers`` holds any of
    ``'shift'``, ``'ctrl'``, ``'alt'`` and ``'meta'``.
    """

    kind: Literal['press', 'move', 'release']
    x: float
    y: float
    button: str
    modifiers: frozenset[str]


@dataclass(frozen=True)
class SceneView:
    """How the scene was just drawn, for a plugin to draw over it.

    ``viewport`` is ``(x, y, width, height)`` in framebuffer pixels.
    """

    view: Gf.Matrix4d
    projection: Gf.Matrix4d
    viewport: tuple[int, int, int, int]
    framebuffer: int


class ViewerContext(QtCore.QObject):
    """A viewer plugin's handle on one viewer window.

    The window emits ``stageChanged`` and ``modeChanged``. ``frameChanged`` follows the playbar: it may
    repeat the current frame, and while a file opens it may arrive before ``stageChanged``.
    """

    stageChanged = QtCore.Signal(object)
    frameChanged = QtCore.Signal(int)
    modeChanged = QtCore.Signal(str)

    def __init__(self, window: QtWidgets.QMainWindow, hooks: 'ViewportHooks') -> None:
        """Wrap a viewer window.

        Args:
            window: The viewer's main window.
            hooks: The callbacks that the window's 3D viewport calls.
        """
        super().__init__()
        self._window = window
        self._hooks = hooks
        self._plugins_menu: QtWidgets.QMenu | None = None
        window._playbar.frameChanged.connect(self.frameChanged)

    def add_dock(self, widget: QtWidgets.QWidget, title: str,
                 area: QtCore.Qt.DockWidgetArea) -> QtWidgets.QDockWidget:
        """Dock a panel in the window and list its show/hide item in the Plugins menu.

        Args:
            widget: The panel.
            title: Title of the dock and text of its menu item.
            area: Where to dock it.

        Returns:
            The new dock widget.
        """
        dock = QtWidgets.QDockWidget(title, self._window)
        dock.setObjectName(f'viewer_plugin_{title}')  # QMainWindow.saveState identifies docks by name
        dock.setWidget(widget)
        self._window.addDockWidget(area, dock)
        if self._plugins_menu is None:
            self._plugins_menu = self._window.menuBar().addMenu('Plugins')
        self._plugins_menu.addAction(dock.toggleViewAction())
        return dock

    def add_pointer_handler(self, handler: Callable[[PointerEvent], bool]) -> None:
        """Offer viewport mouse events to ``handler``, which returns True on a press to claim the drag."""
        self._hooks.add_pointer_handler(handler)

    def add_scene_renderer(self, callback: Callable[[SceneView], None]) -> None:
        """Call ``callback`` to draw after the scene and before the mask and HUD."""
        self._hooks.add_renderer(callback)

    def camera_ray(self, x: float, y: float) -> Gf.Ray:
        """The world space ray under a viewport pixel.

        Args:
            x: Logical pixels from the left edge of the viewport.
            y: Logical pixels from the top edge of the viewport.

        Returns:
            The ray from the current camera. While the viewport has no size, the ray through the
            centre of the view.
        """
        stage_view = self._window._viewer.stage_view
        camera, aspect = stage_view.resolveCamera()
        point = Gf.Vec2d(0.0, 0.0)
        if stage_view.width() > 0 and stage_view.height() > 0:
            # The image does not fill the widget when an opaque camera mask crops it. This mapping
            # is the one usdview's own picking (StageView.computePickFrustum) uses.
            if stage_view._cropImageToCameraViewport:
                left, top, width, height = stage_view.computeCameraViewport(aspect)
            else:
                left, top, width, height = stage_view.computeWindowViewport()
            if width > 0 and height > 0:
                ratio = stage_view.devicePixelRatioF()
                point = Gf.Vec2d(2.0 * (x * ratio - left) / width - 1.0,
                                 1.0 - 2.0 * (y * ratio - top) / height)
        return camera.frustum.ComputePickRay(point)

    @property
    def content_root(self) -> Path | None:
        """Where to write output for the open entity, or None.

        None without an open Dedaverse entity, or when its content directory does not exist. An
        Element uses the directory of the asset that contains it.
        """
        entity = self._window.opened_entity
        if entity is None:
            return None
        if isinstance(entity, Element) and entity.scope is not None:
            entity = entity.scope
        root = Path(entity.rootdir)
        return root if root.is_dir() else None

    @property
    def fps(self) -> float:
        """Frames per second of the open stage."""
        return self._window._get_stage_fps()

    @property
    def frame(self) -> int:
        """The playbar's current frame."""
        return self._window._playbar.frame()

    def refresh_bounds(self) -> None:
        """Take the current bounds of the stage's prims into account for clipping and Frame All.

        Call this after adding, removing or resizing prims with bounds, such as a volume. It measures the
        whole stage, so do not call it every frame. The camera does not move.
        """
        self._window._viewer.refresh_bounds()

    def remove_pointer_handler(self, handler: Callable[[PointerEvent], bool]) -> None:
        """Stop offering mouse events to ``handler``. Does nothing if it was not added."""
        self._hooks.remove_pointer_handler(handler)

    def remove_scene_renderer(self, callback: Callable[[SceneView], None]) -> None:
        """Stop calling ``callback``. Does nothing if it was not added."""
        self._hooks.remove_renderer(callback)

    def request_redraw(self) -> None:
        """Schedule a repaint of the 3D viewport."""
        self._window._viewer.stage_view.update()

    def set_frame_range(self, first: int, last: int) -> None:
        """Extend the timeline to include ``first`` to ``last``, without emitting ``frameChanged``."""
        current_first, current_last = self._window._playbar.frameRange()
        with QtCore.QSignalBlocker(self._window._playbar):
            self._window._playbar.setFrameRange(min(first, current_first), max(last, current_last))

    def show_frame(self, frame: int) -> None:
        """Move the playbar and the 3D viewport to ``frame`` without emitting ``frameChanged``.

        Args:
            frame: The frame to show. The playbar limits it to its range.
        """
        with QtCore.QSignalBlocker(self._window._playbar):
            self._window._playbar.setFrame(frame)
        self._window._viewer.set_current_frame(self._window._playbar.frame())

    def show_message(self, text: str) -> None:
        """Show ``text`` in the status bar for a few seconds."""
        self._window.statusBar().showMessage(text, _MESSAGE_MS)

    @property
    def stage(self) -> Usd.Stage | None:
        """The stage open in the 3D viewport."""
        return self._window._viewer.stage

    def stop_playback(self) -> None:
        """Stop the playbar and any streaming video."""
        self._window._stop_playback()


class ViewportHooks(QtCore.QObject):
    """The plugin callbacks of one 3D viewport.

    A callback that raises is logged, removed and reported through ``rendererFailed``, so a broken
    plugin cannot break the viewport.
    """

    rendererFailed = QtCore.Signal(str)

    def __init__(self, parent: QtCore.QObject | None = None) -> None:
        super().__init__(parent)
        self._captured: tuple[Callable[[PointerEvent], bool], str] | None = None  # handler, button
        self._handlers: list[Callable[[PointerEvent], bool]] = []
        self._renderers: list[Callable[[SceneView], None]] = []

    def add_pointer_handler(self, cb: Callable[[PointerEvent], bool]) -> None:
        """Add a mouse handler; handlers are offered events in the order they were added."""
        self._handlers.append(cb)

    def add_renderer(self, cb: Callable[[SceneView], None]) -> None:
        """Add a scene renderer; renderers draw in the order they were added."""
        self._renderers.append(cb)

    def dispatch(self, event: PointerEvent, captured_only: bool = False) -> bool:
        """Offer a mouse event to the handlers.

        A handler that returns True on a press gets every move until that button is released, and
        no other handler sees them. Alt and Meta events belong to the camera and are not offered,
        except for the release that ends a drag. If the release was lost, the handler gets one as soon
        as a later event shows it: a move with no button held, or a new press of the same button.

        Args:
            event: The mouse event.
            captured_only: Continue or end the drag in progress, but offer nothing else.

        Returns:
            True if a handler owns the event, so the viewport must not act on it.
        """
        camera_event = bool(event.modifiers & {'alt', 'meta'})
        if self._captured is not None:
            handler, button = self._captured
            if event.kind == 'release' and event.button == button:
                self._captured = None
                self._offer(handler, event)
                return True
            if (event.kind, event.button) in (('press', button), ('move', 'none')):  # the release was lost
                self._captured = None
                self._offer(handler, replace(event, kind='release', button=button))
            elif camera_event:
                return False
            else:
                if event.kind == 'move':
                    self._offer(handler, event)
                return True
        if camera_event or captured_only:
            return False
        for handler in list(self._handlers):
            if handler not in self._handlers:
                continue
            if self._offer(handler, event) and event.kind == 'press':
                if handler in self._handlers:
                    self._captured = (handler, event.button)
                return True
        return False

    def draw(self, view: SceneView,
             preserve_state: Callable[[], AbstractContextManager] = nullcontext) -> None:
        """Call every scene renderer.

        Args:
            view: How the scene was just drawn.
            preserve_state: Makes a context manager for each renderer, to undo the state changes of one
                before the next one draws.
        """
        for renderer in list(self._renderers):
            if renderer not in self._renderers:
                continue
            try:
                with preserve_state():
                    renderer(view)
            except Exception as err:
                log.error(f'Viewer plugin renderer failed and was removed: {err}')
                log.exception(err)
                self.remove_renderer(renderer)
                self.rendererFailed.emit(f'Viewer plugin renderer removed: {err!r}')

    @property
    def has_renderers(self) -> bool:
        """Whether there is anything to draw."""
        return bool(self._renderers)

    def remove_pointer_handler(self, cb: Callable[[PointerEvent], bool]) -> None:
        """Remove a mouse handler and end its drag. Does nothing if it was not added."""
        if cb in self._handlers:
            self._handlers.remove(cb)
        if self._captured is not None and self._captured[0] == cb:
            self._captured = None

    def remove_renderer(self, cb: Callable[[SceneView], None]) -> None:
        """Remove a scene renderer. Does nothing if it was not added."""
        if cb in self._renderers:
            self._renderers.remove(cb)

    def _offer(self, handler: Callable[[PointerEvent], bool], event: PointerEvent) -> bool:
        """Call a pointer handler, removing it if it raises. Returns whether it claimed the event."""
        try:
            return bool(handler(event))
        except Exception as err:
            log.error(f'Viewer plugin pointer handler failed and was removed: {err}')
            log.exception(err)
            self.remove_pointer_handler(handler)
            self.rendererFailed.emit(f'Viewer plugin pointer handler removed: {err!r}')
            return False
