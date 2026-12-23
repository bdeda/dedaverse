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
"""Showing a frame of the cut: collecting its pictures, then painting them with the transition.

Reading a video frame runs an event loop (see ``deda.core.viewer._media.VideoSource``), so pictures are always
collected *before* painting, and :class:`PlayerView` ignores overlapping requests except for the newest.
"""
from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from PySide6 import QtCore, QtGui, QtWidgets

from deda.core.viewer import _media

from ._model import STAGE_BLOCKOUT, STAGE_BOARDS, STAGE_FINAL, Cut, Plate, ShotSpec, StageTake
from ._store import resolve_media_path
from ._timeline import frame_state, move_rect_at, plate_at, resolve_stage

__all__ = ['ClipReader', 'FramePicture', 'PictureLayer', 'PlayerView', 'collect_frame', 'paint_frame']

log = logging.getLogger(__name__)

PlateLoader = Callable[[Plate], QtGui.QImage]


class PictureLayer(NamedTuple):
    """One shot's picture in a frame.

    Attributes:
        image: The picture, or ``None`` when the shot has nothing to show.
        crop: Part of the image to show, ``(x, y, width, height)`` from 0 to 1.
        role: ``solo``, ``outgoing`` or ``incoming``.
        weight: How much it shows, 0 to 1.
        shot_id: The shot.
        stage: Which stage the picture is from (empty if none).
    """

    image: QtGui.QImage | None
    crop: tuple[float, float, float, float]
    role: str
    weight: float
    shot_id: str
    stage: str


class FramePicture(NamedTuple):
    """Everything needed to paint one frame.

    Attributes:
        width: Width of the cut's frame.
        height: Height of the cut's frame.
        layers: The shots' pictures, bottom first.
        transition: Kind of the transition in progress, or empty.
        progress: Eased progress through it.
        params: Its settings.
    """

    width: int
    height: int
    layers: tuple[PictureLayer, ...]
    transition: str
    progress: float
    params: dict


class ClipReader:
    """Reads frames of blockouts and takes, keeping their files open."""

    def __init__(self, project_root: str | Path) -> None:
        self._root = Path(project_root)
        self._sources: dict[str, _media.MediaSource | None] = {}
        self._last: dict[str, tuple[int, QtGui.QImage]] = {}

    def close(self) -> None:
        """Close every open file."""
        for source in self._sources.values():
            if source is not None:
                source.close()
        self._sources.clear()
        self._last.clear()

    def read(self, take: StageTake, frame: int, fps: float) -> QtGui.QImage | None:
        """Return a take's picture at a frame of its shot, or ``None`` if the file cannot be read.

        The clip's last frame is held if the shot is longer. A clip with another frame rate is matched by time.
        """
        source = self._open(take.file)
        if source is None:
            return None
        number = source.first_frame + (frame if source.kind != 'video' else int(frame / fps * source.fps + 1e-6))
        number = min(number, source.last_frame)
        # Asking a paused video for the frame it already shows would wait for a frame that never comes.
        known = self._last.get(take.file)
        if known is not None and known[0] == number:
            return known[1]
        try:
            image = _media.frame_to_qimage(source.read_frame(number))
        except _media.MediaError as err:
            log.error(f'Cannot read frame {number} of {take.file}: {err}')
            return known[1] if known is not None else None
        self._last[take.file] = (number, image)
        return image

    def _open(self, file: str) -> _media.MediaSource | None:
        if file not in self._sources:
            self._sources[file] = None
            try:
                self._sources[file] = _media.open_media(resolve_media_path(self._root, file))
            except (_media.MediaError, ValueError) as err:
                log.warning(f'Cannot open {file}: {err}')
        return self._sources[file]


class PlayerView(QtWidgets.QWidget):
    """Shows one frame of a cut, fitted to the widget."""

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(320, 180)
        self._picture: FramePicture | None = None
        self._busy = False
        self._waiting: tuple | None = None

    def clear(self) -> None:
        """Show nothing."""
        self._picture = self._waiting = None
        self.update()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        """Paint the frame."""
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor('#101215'))
        if self._picture is not None:
            paint_frame(painter, QtCore.QRectF(self.rect()), self._picture)
        painter.end()

    @property
    def picture(self) -> FramePicture | None:
        """What is shown."""
        return self._picture

    def show_frame(self, cut: Cut, frame: int, stage: str, load_plate: PlateLoader, clips: ClipReader) -> None:
        """Show a frame. While one is being read, only the newest further request is kept, and shown next."""
        self._waiting = (cut, frame, stage, load_plate, clips)
        if not self._busy:
            self._next()

    def _next(self) -> None:
        if self._waiting is None or self._busy:
            return
        request, self._waiting = self._waiting, None
        self._busy = True
        try:
            self._picture = collect_frame(*request)
        finally:
            self._busy = False
        self.update()
        if self._waiting is not None:
            # From the event loop, so the picture just read is painted first.
            QtCore.QTimer.singleShot(0, self._next)


def collect_frame(cut: Cut, frame: int, stage: str, load_plate: PlateLoader, clips: ClipReader) -> FramePicture:
    """Collect the pictures for a frame of the cut.

    Args:
        cut: The cut.
        frame: The cut frame. Outside the cut the result has no layers.
        stage: A stage name or ``best``. A clip that cannot be read falls back to the next lower stage.
        load_plate: Returns a plate's image, or raises ``ValueError``.
        clips: Reads blockouts and takes.
    """
    state = frame_state(cut, frame)
    layers = tuple(_shot_layer(cut, cut.get_shot(layer.shot_id), layer.local_frame, stage, load_plate, clips,
                               layer.role, layer.weight) for layer in state.layers)
    transition = state.transition
    return FramePicture(cut.width, cut.height, layers, transition.kind if transition else '', state.progress,
                        transition.params if transition else {})


def paint_frame(painter: QtGui.QPainter, area: QtCore.QRectF, picture: FramePicture) -> None:
    """Paint a collected frame, fitted into ``area`` on black.

    ``dissolve`` fades the incoming shot in over the outgoing one, ``dip`` fades each through a colour
    (``params['color']``, black by default), ``wipe`` uncovers the incoming shot and ``push`` slides both.
    ``params['direction']`` is the side a wipe or push comes from: ``left``, ``right`` (default), ``top`` or ``bottom``.
    """
    factor = min(area.width() / picture.width, area.height() / picture.height)
    width, height = picture.width * factor, picture.height * factor
    frame = QtCore.QRectF(area.center().x() - width / 2, area.center().y() - height / 2, width, height)
    painter.save()
    painter.setClipRect(frame)
    painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
    backdrop = QtGui.QColor('#000000')
    if picture.transition == 'dip' and QtGui.QColor.isValidColorName(str(picture.params.get('color', ''))):
        backdrop = QtGui.QColor(picture.params['color'])
    painter.fillRect(frame, backdrop)
    side = str(picture.params.get('direction', 'right'))
    across, down = {'left': (-1, 0), 'top': (0, -1), 'bottom': (0, 1)}.get(side, (1, 0))
    for layer in picture.layers:
        target, visible = QtCore.QRectF(frame), QtCore.QRectF(frame)
        rest = 1.0 - picture.progress
        opacity = 1.0
        if picture.transition == 'dip' or (picture.transition == 'dissolve' and layer.role == 'incoming'):
            opacity = layer.weight
        elif picture.transition == 'wipe' and layer.role == 'incoming':
            visible.translate(across * rest * width, down * rest * height)
        elif picture.transition == 'push':
            amount = rest if layer.role == 'incoming' else -picture.progress
            target.translate(across * amount * width, down * amount * height)
            visible = target
        painter.save()
        painter.setOpacity(opacity)
        painter.setClipRect(visible, QtCore.Qt.ClipOperation.IntersectClip)
        _paint_layer(painter, target, layer)
        painter.restore()
    painter.restore()


def _paint_layer(painter: QtGui.QPainter, target: QtCore.QRectF, layer: PictureLayer) -> None:
    if layer.image is None:
        painter.fillRect(target, QtGui.QColor('#000000'))
        painter.setPen(QtGui.QColor('#9aa3ad'))
        painter.drawText(target, QtCore.Qt.AlignmentFlag.AlignCenter, f'{layer.shot_id}\nNothing to show yet')
        return
    x, y, width, height = layer.crop
    source = QtCore.QRectF(x * layer.image.width(), y * layer.image.height(), width * layer.image.width(),
                           height * layer.image.height())
    factor = min(target.width() / source.width(), target.height() / source.height())
    shown = QtCore.QRectF(0, 0, source.width() * factor, source.height() * factor)
    shown.moveCenter(target.center())
    # Only fill beside the picture: black under it would darken a picture that is painted with opacity.
    bars = QtGui.QPainterPath()
    bars.addRect(target)
    bars.addRect(shown)
    painter.fillPath(bars, QtGui.QColor('#000000'))
    painter.drawImage(shown, layer.image, source)


def _shot_layer(cut: Cut, shot: ShotSpec, frame: int, stage: str, load_plate: PlateLoader, clips: ClipReader,
                role: str, weight: float) -> PictureLayer:
    full = (0.0, 0.0, 1.0, 1.0)
    chosen = resolve_stage(shot, stage)
    if chosen == STAGE_FINAL:
        image = clips.read(shot.picked_take(), frame, cut.fps)
        if image is not None:
            return PictureLayer(image, full, role, weight, shot.id, STAGE_FINAL)
        chosen = resolve_stage(shot, STAGE_BLOCKOUT)
    if chosen == STAGE_BLOCKOUT:
        image = clips.read(shot.blockout, frame, cut.fps)
        if image is not None:
            return PictureLayer(image, full, role, weight, shot.id, STAGE_BLOCKOUT)
    hold = plate_at(shot, frame)
    if hold is not None:
        try:
            image = load_plate(hold.plate)
        except ValueError as err:
            log.warning(str(err))
        else:
            return PictureLayer(image, move_rect_at(hold.plate.move, hold.progress(frame)), role, weight, shot.id,
                                STAGE_BOARDS)
    return PictureLayer(None, full, role, weight, shot.id, '')
