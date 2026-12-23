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
"""Painting sketches with Qt: the pieces the canvas uses while drawing, and the flattened image that is published.

Only ``QtGui`` image classes are used, so this works without a window or a ``QApplication``.
"""
from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from PySide6 import QtCore, QtGui

from ._sketch import PlateSketch, SketchLayer, SketchStroke
from ._store import resolve_media_path

__all__ = ['PAPER', 'flatten_sketch', 'image_to_png', 'layer_painter', 'paint_layer', 'paint_sketch',
           'paint_stroke_end', 'paint_stroke_step', 'project_image_loader', 'read_image']

#: Shown where the plate is hidden or transparent.
PAPER = QtGui.QColor('#ffffff')

ImageLoader = Callable[[str], QtGui.QImage]
Point = tuple[float, float, float]


def flatten_sketch(sketch: PlateSketch, load_image: ImageLoader) -> QtGui.QImage:
    """Return the plate and every visible layer as one opaque image of the sketch's size.

    Args:
        sketch: The sketch.
        load_image: Returns the image for a project-relative path (see :func:`project_image_loader`).

    Raises:
        ValueError: If a visible image cannot be read.
    """
    image = QtGui.QImage(sketch.width, sketch.height, QtGui.QImage.Format.Format_RGB32)
    if image.isNull():
        raise ValueError(f'Not enough memory for a {sketch.width} x {sketch.height} image.')
    image.fill(PAPER)
    painter = QtGui.QPainter(image)
    try:
        plate = load_image(sketch.plate_file) if sketch.plate_visible else QtGui.QImage()
        layers = {layer.id: paint_layer(sketch, layer, load_image) for layer in sketch.layers if layer.visible}
        paint_sketch(painter, sketch, plate, layers)
    finally:
        painter.end()
    return image


def image_to_png(image: QtGui.QImage) -> bytes:
    """Return the image as PNG data.

    Raises:
        ValueError: If it cannot be encoded.
    """
    buffer = QtCore.QBuffer()
    buffer.open(QtCore.QIODevice.OpenModeFlag.WriteOnly)
    if not image.save(buffer, 'PNG'):
        raise ValueError('The image could not be encoded as PNG.')
    return bytes(buffer.data().data())


def paint_layer(sketch: PlateSketch, layer: SketchLayer, load_image: ImageLoader) -> QtGui.QImage:
    """Return one layer painted on a transparent image of the sketch's size.

    Each layer has its own image so that erasing never touches the plate or another layer. The layer's opacity is
    applied later, by :func:`paint_sketch`.
    """
    image = QtGui.QImage(sketch.width, sketch.height, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(QtCore.Qt.GlobalColor.transparent)
    painter = layer_painter(image, layer)
    try:
        if layer.file:
            painter.drawImage(QtCore.QRectF(0, 0, layer.width, layer.height), load_image(layer.file))
        for stroke in layer.strokes:
            for index in range(len(stroke.points)):
                paint_stroke_step(painter, stroke, index)
            paint_stroke_end(painter, stroke)
    finally:
        painter.end()
    return image


def layer_painter(image: QtGui.QImage, layer: SketchLayer) -> QtGui.QPainter:
    """Return a painter on a layer's image, set to the layer's own coordinates. The caller must end it."""
    painter = QtGui.QPainter(image)
    painter.setRenderHints(QtGui.QPainter.RenderHint.Antialiasing | QtGui.QPainter.RenderHint.SmoothPixmapTransform)
    painter.translate(layer.x, layer.y)
    painter.scale(layer.scale, layer.scale)
    return painter


def paint_sketch(painter: QtGui.QPainter, sketch: PlateSketch, plate: QtGui.QImage,
                 layers: dict[str, QtGui.QImage]) -> None:
    """Paint the plate and the visible layers, in sketch coordinates.

    Args:
        painter: Where to paint.
        sketch: The sketch.
        plate: The plate's image, stretched to the sketch's size.
        layers: The painted image of each visible layer, by layer id.
    """
    area = QtCore.QRectF(0, 0, sketch.width, sketch.height)
    painter.setRenderHint(QtGui.QPainter.RenderHint.SmoothPixmapTransform)
    if sketch.plate_visible:
        painter.setOpacity(sketch.plate_opacity)
        painter.drawImage(area, plate)
    for layer in sketch.layers:
        if layer.visible:
            painter.setOpacity(layer.opacity)
            painter.drawImage(area, layers[layer.id])
    painter.setOpacity(1.0)


def paint_stroke_end(painter: QtGui.QPainter, stroke: SketchStroke) -> None:
    """Paint from the last midpoint to the last sample, which :func:`paint_stroke_step` leaves open."""
    points = stroke.points
    if len(points) > 1:
        path = QtGui.QPainterPath(_middle(points[-2], points[-1]))
        path.lineTo(points[-1][0], points[-1][1])
        _stroke_path(painter, stroke, path, points[-1][2])


def paint_stroke_step(painter: QtGui.QPainter, stroke: SketchStroke, index: int) -> None:
    """Paint the part of a stroke that sample ``index`` adds, as a curve through the midpoints of the samples.

    Painting every index in order gives the same result as painting live while the stroke is drawn.
    """
    points: Sequence[Point] = stroke.points
    x, y, width = points[index]
    if index == 0:
        path = QtGui.QPainterPath(QtCore.QPointF(x, y))
        path.lineTo(x + 0.01, y)
        _stroke_path(painter, stroke, path, width)
        return
    before = points[index - 1]
    start = _middle(points[index - 2], before) if index > 1 else QtCore.QPointF(before[0], before[1])
    path = QtGui.QPainterPath(start)
    path.quadTo(QtCore.QPointF(before[0], before[1]), _middle(before, points[index]))
    _stroke_path(painter, stroke, path, (before[2] + width) / 2)


def project_image_loader(project_root: str | Path) -> ImageLoader:
    """Return a function that reads images by project-relative path and remembers them."""
    known: dict[str, QtGui.QImage] = {}

    def load(file: str) -> QtGui.QImage:
        if file not in known:
            known[file] = read_image(resolve_media_path(project_root, file))
        return known[file]

    return load


def read_image(path: str | Path) -> QtGui.QImage:
    """Read an image, turned upright if its metadata says it is rotated.

    Raises:
        ValueError: If the file is missing or is not an image Qt can read.
    """
    reader = QtGui.QImageReader(str(path))
    reader.setAutoTransform(True)
    image = reader.read()
    if image.isNull():
        raise ValueError(f'Cannot read image {path}: {reader.errorString()}')
    return image


def _middle(a: Point, b: Point) -> QtCore.QPointF:
    return QtCore.QPointF((a[0] + b[0]) / 2, (a[1] + b[1]) / 2)


def _stroke_path(painter: QtGui.QPainter, stroke: SketchStroke, path: QtGui.QPainterPath, width: float) -> None:
    mode = QtGui.QPainter.CompositionMode
    painter.setCompositionMode(mode.CompositionMode_DestinationOut if stroke.erase else mode.CompositionMode_SourceOver)
    painter.strokePath(path, QtGui.QPen(QtGui.QColor(stroke.color), width, QtCore.Qt.PenStyle.SolidLine,
                                        QtCore.Qt.PenCapStyle.RoundCap, QtCore.Qt.PenJoinStyle.RoundJoin))
