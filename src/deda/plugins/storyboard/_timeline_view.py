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
"""The timeline widget: shots, plates, stages and sound in lanes, with a playhead, dragging and zoom."""
from __future__ import annotations

from collections.abc import Mapping
from typing import NamedTuple

import numpy as np
from PySide6 import QtCore, QtGui, QtWidgets

from ._audio import ENVELOPE_STEP, SAMPLE_RATE, get_audio_clip
from ._model import Cut
from ._timeline import frames_to_timecode
from ._timeline_edit import LANES, TimelineItem, drag_item, find_item, hit_item, snap_delta, timeline_items

__all__ = ['TimelineView']

_HEADER = 78
_RULER = 22
_HEIGHTS = {'shots': 30, 'plates': 22, 'blockout': 22, 'final': 22, 'dialogue': 26, 'effects': 26, 'music': 26}
_COLORS = {'shots': '#3a424c', 'plates': '#cfcfc8', 'blockout': '#2f4a80', 'final': '#5d3f73', 'dialogue': '#25524e',
           'effects': '#5a4a24', 'music': '#3f3869'}
_EDGE = 6
_CLICK = 3
_SCALES = (0.05, 40.0)


class _Drag(NamedTuple):
    item: TimelineItem
    part: str
    x: float
    roll: bool


class TimelineView(QtWidgets.QWidget):
    """Shows a cut and edits it by dragging.

    * Drag on the ruler or an empty place to move the playhead.
    * Drag a shot's right edge to change its length, or with Alt to move only that cut. Drag a shot to reorder it.
    * Drag the edge between plates to change when the later one starts.
    * Drag a sound to move it, or its edges to trim it. Edges snap to cuts and the playhead; hold Shift not to snap.
    * Ctrl and the wheel zoom, the wheel scrolls, Escape cancels a drag.

    Signals:
        scrubbed: The playhead was moved to a frame.
        edited: A drag finished: the edited cut and a short description.
        selected: Something was clicked: its kind and id, both empty for nothing.
    """

    scrubbed = QtCore.Signal(int)
    edited = QtCore.Signal(object, str)
    selected = QtCore.Signal(str, str)

    def __init__(self, parent: QtWidgets.QWidget | None = None) -> None:
        super().__init__(parent)
        self.follow = True
        self._cut: Cut | None = None
        self._shown: Cut | None = None
        self._items: list[TimelineItem] = []
        self._envelopes: Mapping[str, np.ndarray] = {}
        self._source_frames: dict[str, int] = {}
        self._playhead = 0
        self._selection = ('', '')
        self._scale = 4.0
        self._drag: _Drag | None = None
        self._scrubbing = False
        self._still: QtGui.QPixmap | None = None
        self._bar = QtWidgets.QScrollBar(QtCore.Qt.Orientation.Horizontal, self)
        self._bar.valueChanged.connect(self._redraw)
        self.setFixedHeight(_RULER + sum(_HEIGHTS.values()) + self._bar.sizeHint().height())
        self.setMinimumWidth(320)
        self.setMouseTracking(True)
        self.setFocusPolicy(QtCore.Qt.FocusPolicy.ClickFocus)

    @property
    def dragging(self) -> bool:
        """``True`` while something is being dragged."""
        return self._drag is not None

    def fit(self) -> None:
        """Zoom so the whole cut is visible."""
        if self._cut is not None and self._cut.duration:
            self._set_scale((self.width() - _HEADER - 20) / self._cut.duration)
            self._bar.setValue(0)

    def frame_to_x(self, frame: float) -> float:
        """Return the widget position of a frame's start."""
        return _HEADER + frame * self._scale - self._bar.value()

    def keyPressEvent(self, event: QtGui.QKeyEvent) -> None:
        """Cancel a drag with Escape."""
        if event.key() == QtCore.Qt.Key.Key_Escape and self._drag is not None:
            self._drag = None
            self._show(self._cut)
        else:
            super().keyPressEvent(event)

    def lane_top(self, lane: str) -> int:
        """Return the top of a lane."""
        return _RULER + sum(_HEIGHTS[name] for name in LANES[:LANES.index(lane)])

    def mouseMoveEvent(self, event: QtGui.QMouseEvent) -> None:
        """Scrub, preview a drag, or show what can be dragged."""
        x, y = event.position().x(), event.position().y()
        if self._scrubbing:
            self._scrub(x)
        elif self._drag is not None:
            snap = not event.modifiers() & QtCore.Qt.KeyboardModifier.ShiftModifier
            self._show(self._dragged(x, snap))
        else:
            hit = self._hit(x, y)
            edge = hit is not None and hit[1] != 'body' and hit[0].kind != 'take'
            self.setCursor(QtCore.Qt.CursorShape.SizeHorCursor if edge else QtCore.Qt.CursorShape.ArrowCursor)

    def mousePressEvent(self, event: QtGui.QMouseEvent) -> None:
        """Start scrubbing or dragging, and select what is under the pointer."""
        x, y = event.position().x(), event.position().y()
        if self._cut is None or event.button() != QtCore.Qt.MouseButton.LeftButton or x < _HEADER:
            return
        hit = self._hit(x, y)
        if hit is None:
            self._scrubbing = True
            if y >= _RULER:
                self._select('', '')
            self._scrub(x)
            return
        item, part = hit
        self._select(item.kind, item.id)
        if item.kind != 'take':
            self._drag = _Drag(item, part, x, bool(event.modifiers() & QtCore.Qt.KeyboardModifier.AltModifier))

    def mouseReleaseEvent(self, event: QtGui.QMouseEvent) -> None:
        """Finish scrubbing or a drag. A click on a shot or plate moves the playhead there."""
        if event.button() != QtCore.Qt.MouseButton.LeftButton:
            return
        self._scrubbing = False
        drag, self._drag = self._drag, None
        if drag is None:
            return
        # Go back to the real cut now, but keep the preview on screen until the edited cut arrives.
        edited, self._shown, self._items = self._shown, self._cut, timeline_items(self._cut)
        if abs(event.position().x() - drag.x) < _CLICK:
            self._show(self._cut)
            if drag.item.kind != 'audio':
                self._scrub(event.position().x())
        elif edited.to_dict() != self._cut.to_dict():
            labels = {'shot': 'Change shot', 'plate': 'Move plate', 'audio': 'Change sound'}
            self.edited.emit(edited, labels[drag.item.kind])

    def paintEvent(self, _event: QtGui.QPaintEvent) -> None:
        """Paint the lanes (kept as a picture while only the playhead moves) and the playhead."""
        if self._still is None or self._still.deviceIndependentSize().toSize() != self.size():
            ratio = self.devicePixelRatioF()
            self._still = QtGui.QPixmap((QtCore.QSizeF(self.size()) * ratio).toSize())
            self._still.setDevicePixelRatio(ratio)
            painter = QtGui.QPainter(self._still)
            painter.setFont(self.font())
            self._paint_lanes(painter)
            painter.end()
        painter = QtGui.QPainter(self)
        painter.drawPixmap(0, 0, self._still)
        x = self.frame_to_x(self._playhead)
        if self._cut is not None and x >= _HEADER:
            painter.fillRect(QtCore.QRectF(x, 0, 2, self._bar.y()), QtGui.QColor('#f2b134'))
        painter.end()

    @property
    def playhead(self) -> int:
        """The frame the playhead is on."""
        return self._playhead

    def resizeEvent(self, event: QtGui.QResizeEvent) -> None:
        """Place the scroll bar."""
        height = self._bar.sizeHint().height()
        self._bar.setGeometry(_HEADER, self.height() - height, self.width() - _HEADER, height)
        self._update_bar()
        super().resizeEvent(event)

    def select(self, kind: str, item_id: str) -> None:
        """Highlight an item without announcing it."""
        self._selection = (kind, item_id)
        self._redraw()

    def set_cut(self, cut: Cut | None) -> None:
        """Show a cut. A drag in progress is dropped."""
        self._drag, self._cut = None, cut
        self._show(cut)

    def set_playhead(self, frame: int) -> None:
        """Move the playhead, scrolling if it would leave the view."""
        self._playhead = frame
        x = self.frame_to_x(frame)
        if not _HEADER <= x < self.width() - 10:
            self._bar.setValue(int(frame * self._scale - 40))
        self.update()

    def set_sounds(self, envelopes: Mapping[str, np.ndarray], source_frames: Mapping[str, int]) -> None:
        """Set the waveforms and lengths (in frames) of the decoded sound files."""
        self._envelopes, self._source_frames = envelopes, dict(source_frames)
        self._redraw()

    def wheelEvent(self, event: QtGui.QWheelEvent) -> None:
        """Scroll, or zoom around the pointer with Ctrl."""
        steps = (event.angleDelta().y() or event.angleDelta().x()) / 120
        if event.modifiers() & QtCore.Qt.KeyboardModifier.ControlModifier:
            x = max(event.position().x(), _HEADER)
            frame = self._frame(x)
            self._set_scale(self._scale * 1.25 ** steps)
            self._bar.setValue(int(frame * self._scale - (x - _HEADER)))
        else:
            self._bar.setValue(int(self._bar.value() - steps * 80))
        event.accept()

    def _dragged(self, x: float, snap: bool) -> Cut:
        item, part, start, roll = self._drag
        if abs(x - start) < _CLICK:
            return self._cut
        delta = round((x - start) / self._scale)
        if snap:
            delta = snap_delta(self._cut, item, part, delta, _EDGE / self._scale, self._playhead)
        return drag_item(self._cut, item, part, delta, roll=roll, follow=self.follow,
                         source_frames=self._source_frames)

    def _frame(self, x: float) -> float:
        return (x - _HEADER + self._bar.value()) / self._scale

    def _hit(self, x: float, y: float) -> tuple[TimelineItem, str] | None:
        if x < _HEADER:
            return None
        for lane in LANES:
            if self.lane_top(lane) <= y < self.lane_top(lane) + _HEIGHTS[lane]:
                return hit_item(self._items, lane, self._frame(x), _EDGE / self._scale)
        return None

    def _paint_item(self, painter: QtGui.QPainter, item: TimelineItem) -> None:
        left, right = self.frame_to_x(item.start), self.frame_to_x(item.end)
        if right < _HEADER or left > self.width():
            return
        box = QtCore.QRectF(left + 0.5, self.lane_top(item.lane) + 2.5, max(2.0, right - left - 2),
                            _HEIGHTS[item.lane] - 5)
        painter.fillRect(box, QtGui.QColor(_COLORS[item.lane]))
        if item.kind == 'audio':
            self._paint_wave(painter, item, box)
        if item.stale:
            painter.setPen(QtGui.QPen(QtGui.QColor('#ffb86b'), 1.5, QtCore.Qt.PenStyle.DashLine))
            painter.drawRect(box)
        if (item.kind, item.id) == self._selection:
            painter.setPen(QtGui.QPen(QtGui.QColor('#f2b134'), 2))
            painter.drawRect(box)
        painter.setPen(QtGui.QColor('#15171b' if item.lane == 'plates' else '#e6e8eb'))
        text = box.adjusted(5, 0, -3, 0)
        text.setLeft(max(text.left(), _HEADER + 4))
        if text.width() > 12:
            label = item.label + (' - out of date' if item.stale else '')
            painter.drawText(text, QtCore.Qt.AlignmentFlag.AlignVCenter | QtCore.Qt.AlignmentFlag.AlignLeft,
                             painter.fontMetrics().elidedText(label, QtCore.Qt.TextElideMode.ElideRight,
                                                              int(text.width())))

    def _paint_lanes(self, painter: QtGui.QPainter) -> None:
        painter.fillRect(self.rect(), QtGui.QColor('#1d2025'))
        painter.save()
        painter.setClipRect(QtCore.QRect(_HEADER, 0, self.width() - _HEADER, self.height()))
        if self._shown is not None:
            self._paint_ruler(painter)
            for item in self._items:
                self._paint_item(painter, item)
        painter.restore()
        painter.setPen(QtGui.QColor('#9aa3ad'))
        for lane in LANES:
            top = self.lane_top(lane)
            painter.drawText(QtCore.QRect(8, top, _HEADER - 10, _HEIGHTS[lane]), QtCore.Qt.AlignmentFlag.AlignVCenter,
                             lane.capitalize())
        painter.setPen(QtGui.QColor('#30353d'))
        for lane in LANES:
            painter.drawLine(0, self.lane_top(lane), self.width(), self.lane_top(lane))

    def _paint_ruler(self, painter: QtGui.QPainter) -> None:
        second = max(1, round(self._shown.fps))
        step = next((second * count for count in (1, 2, 5, 10, 30, 60, 300) if second * count * self._scale >= 84),
                    second * 600)
        painter.setPen(QtGui.QColor('#9aa3ad'))
        frame = int(self._bar.value() / self._scale) // step * step
        while self.frame_to_x(frame) < self.width():
            x = self.frame_to_x(frame)
            painter.drawLine(QtCore.QPointF(x, 0), QtCore.QPointF(x, _RULER))
            painter.drawText(QtCore.QPointF(x + 4, 15), frames_to_timecode(frame, self._shown.fps)[3:])
            frame += step

    def _paint_wave(self, painter: QtGui.QPainter, item: TimelineItem, box: QtCore.QRectF) -> None:
        clip = get_audio_clip(self._shown, item.id)
        levels = self._envelopes.get(clip.file)
        if levels is None:
            return
        per_frame = SAMPLE_RATE / ENVELOPE_STEP / self._shown.fps
        columns = np.arange(max(_HEADER, int(box.left())), min(self.width(), int(box.right())))
        if len(columns) == 0:
            return
        edges = np.append(columns, columns[-1] + 1)
        frames = (edges - _HEADER + self._bar.value()) / self._scale - clip.start + clip.in_offset
        at = np.clip((frames * per_frame).astype(int), 0, len(levels))
        painter.setPen(QtGui.QColor(255, 255, 255, 110))
        middle, half = box.center().y(), box.height() / 2 - 1
        for x, first, last in zip(columns.tolist(), at[:-1].tolist(), at[1:].tolist()):
            if first < len(levels):
                size = float(levels[first:max(last, first + 1)].max()) * half
                painter.drawLine(QtCore.QPointF(x + 0.5, middle - size), QtCore.QPointF(x + 0.5, middle + size))

    def _redraw(self, *_args) -> None:
        self._still = None
        self.update()

    def _scrub(self, x: float) -> None:
        if self._cut is not None and self._cut.duration:
            self.scrubbed.emit(min(max(int(self._frame(x)), 0), self._cut.duration - 1))

    def _select(self, kind: str, item_id: str) -> None:
        self.select(kind, item_id)
        self.selected.emit(kind, item_id)

    def _set_scale(self, scale: float) -> None:
        self._scale = min(max(scale, _SCALES[0]), _SCALES[1])
        self._update_bar()
        self._redraw()

    def _show(self, cut: Cut | None) -> None:
        self._shown = cut
        self._items = timeline_items(cut) if cut is not None else []
        if self._selection[0] and find_item(self._items, *self._selection) is None:
            self._selection = ('', '')
        self._update_bar()
        self._redraw()

    def _update_bar(self) -> None:
        end = max((item.end for item in self._items), default=0)
        room = max(1, self.width() - _HEADER)
        self._bar.setRange(0, max(0, int(end * self._scale) + 60 - room))
        self._bar.setPageStep(room)
