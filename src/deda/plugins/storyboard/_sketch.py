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
"""Layered sketches drawn over a storyboard plate, with undo.

A sketch is a stack of layers above a locked plate image. Every object here is immutable: an edit returns a new
:class:`PlateSketch` that shares the unchanged layers and strokes with the old one, so :class:`SketchHistory` can
keep many steps cheaply. Coordinates are pixels of the sketch (``width`` x ``height``, normally the plate's own size);
a layer's strokes are in the layer's own space, placed by its ``x``, ``y`` and ``scale``.

This module has no Qt. ``_render`` paints a sketch and ``_revisions`` publishes it as a new plate version.
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from ._model import CutFormatError, new_id

__all__ = ['PlateSketch', 'SketchHistory', 'SketchLayer', 'SketchStroke', 'add_layer', 'add_stroke', 'load_sketch',
           'move_layer', 'new_sketch', 'next_layer_name', 'remove_layer', 'replace_layer', 'scale_layer',
           'sketch_to_json']

_COLOR = re.compile(r'^#[0-9a-fA-F]{6}$')
_MAX_SIDE = 16384


@dataclass(frozen=True)
class PlateSketch:
    """Layers drawn over one plate.

    Attributes:
        width: Sketch width in pixels.
        height: Sketch height in pixels.
        plate_file: The image drawn over, relative to the project root.
        plate_visible: Whether the plate shows (and is part of the flattened result).
        plate_opacity: Plate opacity, 0 to 1.
        layers: Layers, bottom first.
    """

    width: int
    height: int
    plate_file: str
    plate_visible: bool = True
    plate_opacity: float = 1.0
    layers: tuple[SketchLayer, ...] = ()

    def __post_init__(self) -> None:
        for label, value in (('width', self.width), ('height', self.height)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= _MAX_SIDE:
                raise ValueError(f'PlateSketch.{label} must be 1 to {_MAX_SIDE}, got {value!r}.')
        _check_unit('PlateSketch.plate_opacity', self.plate_opacity)
        if len({layer.id for layer in self.layers}) != len(self.layers):
            raise ValueError('Sketch layer ids must be unique.')

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'PlateSketch':
        """Build a sketch from :meth:`to_dict` output.

        Raises:
            CutFormatError: If the data is malformed.
        """
        try:
            return cls(width=data['width'], height=data['height'], plate_file=data['plate_file'],
                       plate_visible=bool(data.get('plate_visible', True)),
                       plate_opacity=float(data.get('plate_opacity', 1.0)),
                       layers=tuple(SketchLayer.from_dict(item) for item in data.get('layers', [])))
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            raise CutFormatError(f'Malformed sketch data: {err!r}') from err

    def get_layer(self, layer_id: str) -> 'SketchLayer':
        """Return a layer by id.

        Raises:
            KeyError: If there is no such layer.
        """
        for layer in self.layers:
            if layer.id == layer_id:
                return layer
        raise KeyError(f'No sketch layer {layer_id!r}.')

    @property
    def is_empty(self) -> bool:
        """``True`` if no layer holds a stroke or an image."""
        return not any(layer.file or layer.strokes for layer in self.layers)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'width': self.width, 'height': self.height, 'plate_file': self.plate_file,
                'plate_visible': self.plate_visible, 'plate_opacity': self.plate_opacity,
                'layers': [layer.to_dict() for layer in self.layers]}


class SketchHistory:
    """Undo and redo for a sketch. Every :meth:`commit` is one step."""

    def __init__(self, sketch: PlateSketch, limit: int = 100) -> None:
        if limit < 1:
            raise ValueError('limit must be at least 1.')
        self._limit = limit
        self._steps = [sketch]
        self._index = 0
        self._tag: str | None = None

    @property
    def can_redo(self) -> bool:
        """``True`` if :meth:`redo` would change the sketch."""
        return self._index < len(self._steps) - 1

    @property
    def can_undo(self) -> bool:
        """``True`` if :meth:`undo` would change the sketch."""
        return self._index > 0

    def commit(self, sketch: PlateSketch, tag: str | None = None) -> None:
        """Make ``sketch`` the current state and drop any redo steps.

        Args:
            sketch: The new state.
            tag: Name of a continuous edit such as a slider drag. Consecutive commits with the same tag are one
                step, until :meth:`end_merge`, an undo or a redo.
        """
        merge = tag is not None and tag == self._tag
        del self._steps[self._index + (0 if merge else 1):]
        self._steps.append(sketch)
        del self._steps[:-(self._limit + 1)]
        self._index = len(self._steps) - 1
        self._tag = tag

    @property
    def current(self) -> PlateSketch:
        """The sketch as it is now."""
        return self._steps[self._index]

    def end_merge(self) -> None:
        """Finish a continuous edit, so the next commit is a new step even with the same tag."""
        self._tag = None

    def redo(self) -> PlateSketch:
        """Step forward and return the sketch.

        Raises:
            IndexError: If there is nothing to redo.
        """
        if not self.can_redo:
            raise IndexError('Nothing to redo.')
        return self._step(1)

    def undo(self) -> PlateSketch:
        """Step back and return the sketch.

        Raises:
            IndexError: If there is nothing to undo.
        """
        if not self.can_undo:
            raise IndexError('Nothing to undo.')
        return self._step(-1)

    def _step(self, by: int) -> PlateSketch:
        self._index += by
        self._tag = None
        return self.current


@dataclass(frozen=True)
class SketchLayer:
    """One layer: an optional image with strokes (and erasing) on top.

    Attributes:
        id: Unique id inside the sketch.
        name: Name shown to the artist.
        visible: Hidden layers are not painted or flattened.
        opacity: 0 to 1, applied to the whole layer.
        x: Horizontal offset of the layer's origin in sketch pixels.
        y: Vertical offset of the layer's origin in sketch pixels.
        scale: Size multiplier of the layer.
        file: Image path relative to the project root, or empty for a sketch layer.
        width: Image width in layer units (0 for a sketch layer).
        height: Image height in layer units (0 for a sketch layer).
        strokes: Strokes, oldest first.
    """

    id: str
    name: str
    visible: bool = True
    opacity: float = 1.0
    x: float = 0.0
    y: float = 0.0
    scale: float = 1.0
    file: str = ''
    width: int = 0
    height: int = 0
    strokes: tuple[SketchStroke, ...] = ()

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError('SketchLayer.id must not be empty.')
        _check_unit('SketchLayer.opacity', self.opacity)
        if not all(math.isfinite(value) for value in (self.x, self.y, self.scale)) or self.scale <= 0:
            raise ValueError('SketchLayer needs a finite position and a positive scale.')
        if self.file and (self.width < 1 or self.height < 1):
            raise ValueError('An image layer needs a width and a height.')

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SketchLayer':
        """Build a layer from :meth:`to_dict` output."""
        return cls(id=data['id'], name=data['name'], visible=bool(data.get('visible', True)),
                   opacity=float(data.get('opacity', 1.0)), x=float(data.get('x', 0.0)), y=float(data.get('y', 0.0)),
                   scale=float(data.get('scale', 1.0)), file=data.get('file', ''), width=data.get('width', 0),
                   height=data.get('height', 0),
                   strokes=tuple(SketchStroke.from_dict(item) for item in data.get('strokes', [])))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'id': self.id, 'name': self.name, 'visible': self.visible, 'opacity': self.opacity, 'x': self.x,
                'y': self.y, 'scale': self.scale, 'file': self.file, 'width': self.width, 'height': self.height,
                'strokes': [stroke.to_dict() for stroke in self.strokes]}


@dataclass(frozen=True)
class SketchStroke:
    """One brush or eraser stroke.

    Attributes:
        points: ``(x, y, width)`` for each sample, in layer units. Width varies with pen pressure.
        color: ``#rrggbb``. Ignored when erasing.
        erase: ``True`` to clear the layer under the stroke instead of painting.
    """

    points: tuple[tuple[float, float, float], ...]
    color: str = '#1b1b1a'
    erase: bool = False

    def __post_init__(self) -> None:
        if not self.points:
            raise ValueError('A stroke needs at least one point.')
        for point in self.points:
            if len(point) != 3 or not all(math.isfinite(value) for value in point) or point[2] <= 0:
                raise ValueError(f'A stroke point must be a finite (x, y, width) with width above 0, got {point!r}.')
        if not _COLOR.match(self.color):
            raise ValueError(f'Stroke color must look like #c0392b, got {self.color!r}.')

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'SketchStroke':
        """Build a stroke from :meth:`to_dict` output."""
        return cls(points=tuple(tuple(float(value) for value in point) for point in data['points']),
                   color=data.get('color', '#1b1b1a'), erase=bool(data.get('erase', False)))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'points': [list(point) for point in self.points], 'color': self.color, 'erase': self.erase}


def add_layer(sketch: PlateSketch, layer: SketchLayer, above: str | None = None) -> PlateSketch:
    """Return the sketch with a layer added on top, or directly above the layer ``above``.

    Raises:
        KeyError: If ``above`` does not exist.
        ValueError: If the layer's id is already used.
    """
    at = len(sketch.layers) if above is None else _index(sketch, above) + 1
    return replace(sketch, layers=sketch.layers[:at] + (layer,) + sketch.layers[at:])


def add_stroke(sketch: PlateSketch, layer_id: str, stroke: SketchStroke) -> PlateSketch:
    """Return the sketch with a stroke added to a layer.

    Raises:
        KeyError: If the layer does not exist.
    """
    return replace_layer(sketch, layer_id, strokes=sketch.get_layer(layer_id).strokes + (stroke,))


def load_sketch(path: str | Path) -> PlateSketch:
    """Read a sketch written beside a plate version.

    Raises:
        FileNotFoundError: If the file does not exist.
        CutFormatError: If the file is not a valid sketch.
    """
    try:
        data = json.loads(Path(path).read_text(encoding='utf-8'))
    except json.JSONDecodeError as err:
        raise CutFormatError(f'Sketch file is not valid JSON: {err}') from err
    return PlateSketch.from_dict(data)


def move_layer(sketch: PlateSketch, layer_id: str, by: int) -> PlateSketch:
    """Return the sketch with a layer moved up (positive) or down the stack, stopping at the ends.

    Raises:
        KeyError: If the layer does not exist.
    """
    at = _index(sketch, layer_id)
    layers = list(sketch.layers)
    layer = layers.pop(at)
    layers.insert(min(max(at + by, 0), len(layers)), layer)
    return replace(sketch, layers=tuple(layers))


def new_sketch(plate_file: str, width: int, height: int) -> PlateSketch:
    """Return a sketch over a plate with one empty layer ready to draw on."""
    return PlateSketch(width=width, height=height, plate_file=plate_file,
                       layers=(SketchLayer(id=new_id('layer'), name='Sketch 1'),))


def next_layer_name(sketch: PlateSketch, base: str = 'Sketch') -> str:
    """Return the first unused name such as ``Sketch 2``."""
    used = {layer.name for layer in sketch.layers}
    number = 1
    while f'{base} {number}' in used:
        number += 1
    return f'{base} {number}'


def remove_layer(sketch: PlateSketch, layer_id: str) -> PlateSketch:
    """Return the sketch without a layer.

    Raises:
        KeyError: If the layer does not exist.
    """
    at = _index(sketch, layer_id)
    return replace(sketch, layers=sketch.layers[:at] + sketch.layers[at + 1:])


def replace_layer(sketch: PlateSketch, layer_id: str, **changes: Any) -> PlateSketch:
    """Return the sketch with some fields of a layer changed.

    Raises:
        KeyError: If the layer does not exist.
        ValueError: If a new value is not valid.
    """
    at = _index(sketch, layer_id)
    return replace(sketch, layers=sketch.layers[:at] + (replace(sketch.layers[at], **changes),)
                   + sketch.layers[at + 1:])


def scale_layer(sketch: PlateSketch, layer_id: str, scale: float) -> PlateSketch:
    """Return the sketch with a layer resized about its centre.

    Raises:
        KeyError: If the layer does not exist.
        ValueError: If ``scale`` is not above 0.
    """
    layer = sketch.get_layer(layer_id)
    half_width = (layer.width if layer.file else sketch.width) / 2
    half_height = (layer.height if layer.file else sketch.height) / 2
    return replace_layer(sketch, layer_id, scale=scale, x=layer.x + half_width * (layer.scale - scale),
                         y=layer.y + half_height * (layer.scale - scale))


def sketch_to_json(sketch: PlateSketch) -> str:
    """Return the sketch as JSON text."""
    return json.dumps(sketch.to_dict(), sort_keys=True, ensure_ascii=False) + '\n'


def _check_unit(name: str, value: float) -> None:
    if not 0.0 <= value <= 1.0:
        raise ValueError(f'{name} must be 0 to 1, got {value!r}.')


def _index(sketch: PlateSketch, layer_id: str) -> int:
    return sketch.layers.index(sketch.get_layer(layer_id))
