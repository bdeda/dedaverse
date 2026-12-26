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
"""The drawing surface: shows a plate with its sketch layers and turns mouse and pen input into sketch edits."""
from __future__ import annotations

import math
from dataclasses import replace

from PySide6 import QtCore, QtGui, QtWidgets

from . import _render
from ._model import new_id
from ._sketch import (PlateSketch, SketchHistory, SketchLayer, SketchStroke, add_layer, add_stroke, next_layer_name,
                      replace_layer)

__all__ = ['SketchCanvas', 'TOOL_BRUSH', 'TOOL_ERASER', 'TOOL_MOVE']

TOOL_BRUSH = 'brush'
TOOL_ERASER = 'eraser'
TOOL_MOVE = 'move'

#: The eraser is this many times wider than the brush.
_ERASER_FACTOR = 3.0
#: Samples closer than this many sketch pixels are dropped.
_MIN_STEP = 1.5


class SketchCanvas(QtWidgets.QWidget):
    """Paints a sketch fitted to the widget and edits it through a :class:`SketchHistory`.

    Signals:
        changed: The sketch changed (an edit, undo or redo).
        message: A short note for the artist, e.g. why nothing was drawn.
    """

    changed = QtCore.Signal()
    message = QtCore.Signal(str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumSize(320, 180)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.StrongFocus)
        self.setCursor(QtCore.Qt.CursorShape.CrossCursor)
        self.active_layer: str | None = None
        self.brush_size = 8.0
        self.color = '#c0392b'
        self._history: SketchHistory | None = None
        self._load_image: _render.ImageLoader | None = None
        self._rasters: dict[str, tuple[SketchLayer, QtGui.QImage]] = {}
        self._stroke: SketchStroke | None = None
        self._stroke_layer: SketchLayer | None = None
        self._move_from: QtCore.QPointF | None = None
        self._tool = TOOL_BRUSH

    @property
    def busy(self) -> bool:
        """``True`` while a stroke or a move is in progress."""
        return self._stroke_layer is not None

    def clear(self) -> None:
        """Show nothing."""
        self._cancel()
        self._history = self._load_image = self.active_layer = None
        self._rasters.clear()
        self.update()

    def commit(self, sketch: PlateSketch, tag: str | None = None) -> None:
        """Make an edit from outside the canvas (the layer panel) one undo step."""
        if self._history is None or self.busy:
            return
        self._history.commit(sketch, tag)
        self._refresh()

    @property
    def history(self) -> SketchHistory | None:
        """The history being edited, or ``None`` when no plate is open."""
        return self._history

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        """Continue a stroke or a move."""
        self._drag(event.position(), 1.0)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        """Start a stroke or a move."""
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._press(event.position(), 1.0)

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        """Finish a stroke or a move."""
        if event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._release()

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        """Paint the plate and layers, fitted to the widget."""
        painter = QtGui.QPainter(self)
        painter.fillRect(self.rect(), QtGui.QColor('#101215'))
        sketch = self.sketch
        if sketch is None:
            painter.setPen(QtGui.QColor('#9aa3ad'))
            painter.drawText(self.rect(), QtCore.Qt.AlignmentFlag.AlignCenter, 'Open a cut and choose a plate')
            painter.end()
            return
        if self._stroke_layer is not None and self._history is not None:
            sketch = self._with_live_layer(sketch)
        factor, left, top = self._fit(sketch)
        painter.translate(left, top)
        painter.scale(factor, factor)
        painter.fillRect(QtCore.QRectF(0, 0, sketch.width, sketch.height), _render.PAPER)
        plate = self._image(sketch.plate_file)
        _render.paint_sketch(painter, sketch, plate, {layer.id: self._raster(sketch, layer)
                                                      for layer in sketch.layers if layer.visible})
        painter.end()

    def redo(self) -> None:
        """Redo one step, if there is one."""
        if self._history is not None and self._history.can_redo and not self.busy:
            self._history.redo()
            self._refresh()

    def set_history(self, history: SketchHistory, load_image: _render.ImageLoader) -> None:
        """Edit another sketch.

        Args:
            history: The sketch and its undo steps.
            load_image: Returns the image for a project-relative path.
        """
        self.clear()
        self._history = history
        self._load_image = load_image
        self._refresh()

    @property
    def sketch(self) -> PlateSketch | None:
        """The sketch as it is now, or ``None`` when no plate is open."""
        return self._history.current if self._history is not None else None

    def tabletEvent(self, event: QtGui.QTabletEvent) -> None:
        """Draw with a pen. Pressure changes the width of the line."""
        width = 0.25 + 1.5 * event.pressure()
        kind = event.type()
        if kind == QtCore.QEvent.Type.TabletPress and event.button() == QtCore.Qt.MouseButton.LeftButton:
            self._press(event.position(), width)
        elif kind == QtCore.QEvent.Type.TabletMove:
            self._drag(event.position(), width)
        elif kind == QtCore.QEvent.Type.TabletRelease:
            self._release()
        event.accept()

    @property
    def tool(self) -> str:
        """The active tool."""
        return self._tool

    @tool.setter
    def tool(self, value: str) -> None:
        if value not in (TOOL_BRUSH, TOOL_ERASER, TOOL_MOVE):
            raise ValueError(f'Unknown tool {value!r}.')
        self._tool = value
        shape = QtCore.Qt.CursorShape.SizeAllCursor if value == TOOL_MOVE else QtCore.Qt.CursorShape.CrossCursor
        self.setCursor(shape)

    def undo(self) -> None:
        """Undo one step, if there is one."""
        if self._history is not None and self._history.can_undo and not self.busy:
            self._history.undo()
            self._refresh()

    def _cancel(self) -> None:
        if self._stroke_layer is not None:
            self._rasters.pop(self._stroke_layer.id, None)
        self._stroke = self._stroke_layer = self._move_from = None

    def _drag(self, position: QtCore.QPointF, pressure: float) -> None:
        layer = self._stroke_layer
        if layer is None or self._history is None:
            return
        if self._stroke is None:
            point = self._to_sketch(position)
            start = self._move_from
            original = self._history.current.get_layer(layer.id)
            self._stroke_layer = replace(original, x=original.x + point.x() - start.x(),
                                         y=original.y + point.y() - start.y())
            self.update()
            return
        point = self._sample(position, pressure, layer)
        last = self._stroke.points[-1]
        if math.hypot(point[0] - last[0], point[1] - last[1]) * layer.scale < _MIN_STEP:
            return
        self._stroke = replace(self._stroke, points=self._stroke.points + (point,))
        painter = _render.layer_painter(self._raster(self._history.current, layer), layer)
        _render.paint_stroke_step(painter, self._stroke, len(self._stroke.points) - 1)
        painter.end()
        self.update()

    def _fit(self, sketch: PlateSketch) -> tuple[float, float, float]:
        factor = min(self.width() / sketch.width, self.height() / sketch.height)
        return factor, (self.width() - sketch.width * factor) / 2, (self.height() - sketch.height * factor) / 2

    def _image(self, file: str) -> QtGui.QImage:
        """Return an image for the screen, or a grey one if it cannot be read (publishing reports the error)."""
        try:
            return self._load_image(file)
        except ValueError:
            missing = QtGui.QImage(8, 8, QtGui.QImage.Format.Format_RGB32)
            missing.fill(QtGui.QColor('#808080'))
            return missing

    def _press(self, position: QtCore.QPointF, pressure: float) -> None:
        sketch = self.sketch
        if sketch is None or self.busy:
            return
        layer = next((item for item in sketch.layers if item.id == self.active_layer), None)
        if layer is None:
            if self._tool != TOOL_BRUSH:
                self.message.emit('Choose a layer first.')
                return
            layer = SketchLayer(id=new_id('layer'), name=next_layer_name(sketch))
        if not layer.visible:
            self.message.emit(f'{layer.name} is hidden. Show it to change it.')
            return
        if self._tool == TOOL_ERASER and not layer.strokes and not layer.file:
            self.message.emit(f'{layer.name} is empty.')
            return
        self._stroke_layer = layer
        if self._tool == TOOL_MOVE:
            self._move_from = self._to_sketch(position)
            return
        self._stroke = SketchStroke(points=(self._sample(position, pressure, layer),), color=self.color,
                                    erase=self._tool == TOOL_ERASER)
        painter = _render.layer_painter(self._raster(sketch, layer), layer)
        _render.paint_stroke_step(painter, self._stroke, 0)
        painter.end()
        self.update()

    def _raster(self, sketch: PlateSketch, layer: SketchLayer) -> QtGui.QImage:
        """Return the layer's painted image, repainting only when its content or placement changed."""
        known = self._rasters.get(layer.id)
        if known is not None and _same_pixels(known[0], layer):
            return known[1]
        image = _render.paint_layer(sketch, layer, self._image)
        self._rasters[layer.id] = (layer, image)
        return image

    def _refresh(self) -> None:
        sketch = self.sketch
        ids = [layer.id for layer in sketch.layers] if sketch is not None else []
        self._rasters = {key: value for key, value in self._rasters.items() if key in ids}
        if self.active_layer not in ids:
            self.active_layer = ids[-1] if ids else None
        self.update()
        self.changed.emit()

    def _release(self) -> None:
        layer, stroke = self._stroke_layer, self._stroke
        if layer is None or self._history is None:
            return
        sketch = self._history.current
        self._stroke = self._stroke_layer = self._move_from = None
        if stroke is None:
            original = sketch.get_layer(layer.id)
            if (layer.x, layer.y) != (original.x, original.y):
                self._history.commit(replace_layer(sketch, layer.id, x=layer.x, y=layer.y))
                self._refresh()
            return
        image = self._raster(sketch, layer)
        painter = _render.layer_painter(image, layer)
        _render.paint_stroke_end(painter, stroke)
        painter.end()
        if all(item.id != layer.id for item in sketch.layers):
            sketch = add_layer(sketch, layer)
        sketch = add_stroke(sketch, layer.id, stroke)
        self._rasters[layer.id] = (sketch.get_layer(layer.id), image)
        self.active_layer = layer.id
        self._history.commit(sketch)
        self._refresh()

    def _sample(self, position: QtCore.QPointF, pressure: float, layer: SketchLayer) -> tuple[float, float, float]:
        point = self._to_sketch(position)
        width = self.brush_size * pressure * (_ERASER_FACTOR if self._tool == TOOL_ERASER else 1.0)
        return (round((point.x() - layer.x) / layer.scale, 2), round((point.y() - layer.y) / layer.scale, 2),
                max(0.01, round(width / layer.scale, 2)))

    def _to_sketch(self, position: QtCore.QPointF) -> QtCore.QPointF:
        factor, left, top = self._fit(self._history.current)
        return QtCore.QPointF((position.x() - left) / factor, (position.y() - top) / factor)

    def _with_live_layer(self, sketch: PlateSketch) -> PlateSketch:
        layer = self._stroke_layer
        if all(item.id != layer.id for item in sketch.layers):
            return add_layer(sketch, layer)
        return replace_layer(sketch, layer.id, x=layer.x, y=layer.y)


def _same_pixels(a: SketchLayer, b: SketchLayer) -> bool:
    """Compare what a layer's image depends on. Strokes are shared between versions, so identity is enough."""
    return a.strokes is b.strokes and (a.x, a.y, a.scale, a.file) == (b.x, b.y, b.scale, b.file)
