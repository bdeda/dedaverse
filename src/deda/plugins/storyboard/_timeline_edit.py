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
"""What the timeline shows and what dragging it does. No Qt.

:func:`timeline_items` lists everything to draw, in frames. :func:`hit_item` finds what is under the pointer and
:func:`drag_item` returns a new cut with the drag applied, so a widget can preview a drag and drop it again.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import NamedTuple

from ._audio import follow_shots, get_audio_clip, move_audio_clip, trim_audio_clip
from ._model import Cut
from ._revisions import out_of_date
from ._timeline import move_plate, move_shot, plate_ranges, roll_edit, set_shot_duration, shot_ranges

__all__ = ['LANES', 'TimelineItem', 'drag_item', 'find_item', 'free_shot_id', 'hit_item', 'snap_delta',
           'timeline_items']

#: Lanes from top to bottom.
LANES = ('shots', 'plates', 'blockout', 'final', 'dialogue', 'effects', 'music')

_NUMBERED = re.compile(r'^(.*?)(\d+)$')


class TimelineItem(NamedTuple):
    """One block on the timeline.

    Attributes:
        kind: ``shot``, ``plate``, ``take`` or ``audio``.
        id: Id of that object.
        shot_id: The shot it belongs to (empty for audio).
        lane: One of :data:`LANES`.
        start: First frame on the cut timeline.
        end: Frame after the last one.
        label: Text to show.
        stale: Whether it is out of date.
    """

    kind: str
    id: str
    shot_id: str
    lane: str
    start: int
    end: int
    label: str
    stale: bool = False


def drag_item(cut: Cut, item: TimelineItem, part: str, delta: int, *, roll: bool = False, follow: bool = True,
              source_frames: Mapping[str, int] | None = None) -> Cut:
    """Return a copy of the cut with a drag applied. Drags that go too far stop at the limit.

    * A shot's right edge changes its length and moves later shots, or with ``roll`` moves only the cut between it and
      the next shot. A shot's body changes its place in the order.
    * A plate's left edge changes when it starts, between its neighbours.
    * An audio clip's body moves it. Its edges trim it.

    Args:
        cut: The cut. It is not changed.
        item: What is dragged.
        part: ``left``, ``right`` or ``body`` (see :func:`hit_item`).
        delta: Frames dragged.
        roll: Roll the cut instead of changing the length.
        follow: Keep dialogue and effects with their shots when shots move.
        source_frames: Length of each sound file in frames, where known.
    """
    after = cut.copy()
    if not delta:
        return after
    if item.kind == 'audio':
        limit = (source_frames or {}).get(get_audio_clip(after, item.id).file)
        if part == 'body':
            move_audio_clip(after, item.id, item.start + delta)
        else:
            trim_audio_clip(after, item.id, head=delta if part == 'left' else 0, tail=delta if part == 'right' else 0,
                            source_frames=limit)
    elif item.kind == 'plate' and part == 'left':
        _drag_plate(after, item, delta)
    elif item.kind == 'shot':
        if part == 'right':
            _drag_shot_end(after, item, delta, roll)
        elif part == 'body':
            middle = (item.start + item.end) / 2 + delta
            others = [covered for covered in shot_ranges(cut) if covered.shot.id != item.id]
            move_shot(after, item.id, sum((covered.start + covered.end) / 2 < middle for covered in others))
        if follow:
            follow_shots(cut, after)
    return after


def find_item(items: Iterable[TimelineItem], kind: str, item_id: str) -> TimelineItem | None:
    """Return the item with a kind and id, or ``None``."""
    return next((item for item in items if item.kind == kind and item.id == item_id), None)


def free_shot_id(cut: Cut, shot_id: str) -> str:
    """Return an unused name for a shot inserted after ``shot_id``: ``SH0045`` between ``SH0040`` and ``SH0050``.

    When no number is free between them, a letter is added (``SH0040A``).

    Raises:
        KeyError: If the shot does not exist.
    """
    index = cut.index_of(shot_id)
    used = {shot.id for shot in cut.shots}
    match = _NUMBERED.match(shot_id)
    if match:
        prefix, digits = match.groups()
        number = int(digits)
        following = _NUMBERED.match(cut.shots[index + 1].id) if index + 1 < len(cut.shots) else None
        after = int(following[2]) if following and following[1] == prefix and int(following[2]) > number else None
        step = 10 if after is None else (after - number) // 2
        candidate = f'{prefix}{number + step:0{len(digits)}d}'
        if step and candidate not in used:
            return candidate
    suffix = 1
    while True:
        candidate = shot_id + _letters(suffix)
        if candidate not in used:
            return candidate
        suffix += 1


def hit_item(items: Iterable[TimelineItem], lane: str, frame: float,
             tolerance: float) -> tuple[TimelineItem, str] | None:
    """Return the item at a position and which part of it, or ``None``.

    Args:
        items: The items of the cut.
        lane: The lane under the pointer.
        frame: Position in frames, with a fraction.
        tolerance: How near an edge counts as the edge, in frames.

    Returns:
        The item and ``left``, ``right`` or ``body``. The edge between two shots belongs to the earlier shot; the edge
        between two plates belongs to the later plate.
    """
    row = [item for item in items if item.lane == lane]
    if lane == 'shots':
        for item in row:
            if abs(frame - item.end) <= tolerance:
                return item, 'right'
    elif lane == 'plates':
        starts = {covered.shot_id: covered.start for covered in reversed(row)}
        for item in row:
            if item.start != starts[item.shot_id] and abs(frame - item.start) <= tolerance:
                return item, 'left'
    # Later items are drawn on top, so they are found first.
    for item in reversed(row):
        if item.kind == 'audio':
            # Leave the middle of a short clip free for moving it.
            edge = min(tolerance, (item.end - item.start) / 3)
            if item.start - tolerance <= frame <= item.start + edge:
                return item, 'left'
            if item.end - edge <= frame <= item.end + tolerance:
                return item, 'right'
        if item.start <= frame < item.end:
            return item, 'body'
    return None


def snap_delta(cut: Cut, item: TimelineItem, part: str, delta: int, tolerance: float,
               playhead: int | None = None) -> int:
    """Adjust a drag so the dragged edge lands on a cut point or the playhead when it is close to one.

    Moving an audio clip snaps its start or its end, whichever is nearer.
    """
    ranges = shot_ranges(cut)
    targets = {covered.start for covered in ranges} | {cut.duration} | ({playhead} if playhead is not None else set())
    if item.kind == 'shot':
        # Later cut points move with a shot's edge, and its own do not matter when it is reordered.
        targets = {playhead} if part == 'right' and playhead is not None else set()
    edges = {'left': (item.start,), 'right': (item.end,), 'body': (item.start, item.end)}[part]
    moves = [target - edge for target in targets for edge in edges]
    best = min(moves, key=lambda move: abs(move - delta), default=delta)
    return best if abs(best - delta) <= tolerance else delta


def timeline_items(cut: Cut) -> list[TimelineItem]:
    """Return everything the timeline shows, in drawing order."""
    items: list[TimelineItem] = []
    for shot, start, end in shot_ranges(cut):
        kind, frames = shot.transition_in.kind, shot.transition_in.frames
        label = shot.id if kind == 'cut' else f'{shot.id}  {kind} {frames or ""}'.rstrip()
        items.append(TimelineItem('shot', shot.id, shot.id, 'shots', start, end, label))
        for number, hold in enumerate(plate_ranges(shot), 1):
            items.append(TimelineItem('plate', hold.plate.id, shot.id, 'plates', start + hold.start, start + hold.end,
                                      f'{number}  v{hold.plate.version:03d}'))
        if shot.blockout is not None:
            items.append(TimelineItem('take', shot.blockout.id, shot.id, 'blockout', start, end,
                                      f'v{shot.blockout.version:03d}', bool(out_of_date(shot, shot.blockout))))
        if shot.takes:
            picked = shot.picked_take()
            take = picked or shot.takes[-1]
            label = f'v{take.version:03d} picked' if picked else f'{len(shot.takes)} not picked'
            items.append(TimelineItem('take', take.id, shot.id, 'final', start, end, label,
                                      bool(out_of_date(shot, take))))
    for clip in cut.audio:
        items.append(TimelineItem('audio', clip.id, '', clip.kind, clip.start, clip.end,
                                  clip.file.rpartition('/')[2]))
    return items


def _drag_plate(cut: Cut, item: TimelineItem, delta: int) -> None:
    shot = cut.get_shot(item.shot_id)
    holds = plate_ranges(shot)
    index = next(position for position, hold in enumerate(holds) if hold.plate.id == item.id)
    low = holds[index - 1].start + 1 if index else 0
    move_plate(cut, shot.id, item.id, min(max(holds[index].start + delta, low), holds[index].end - 1))


def _drag_shot_end(cut: Cut, item: TimelineItem, delta: int, roll: bool) -> None:
    index = cut.index_of(item.id)
    length = cut.shots[index].duration
    if roll and index + 1 < len(cut.shots):
        roll_edit(cut, item.id, min(max(delta, 1 - length), cut.shots[index + 1].duration - 1))
    else:
        set_shot_duration(cut, item.id, max(1, length + delta))


def _letters(number: int) -> str:
    """Return A, B ... Z, AA, AB ..."""
    text = ''
    while number:
        number, rest = divmod(number - 1, 26)
        text = chr(65 + rest) + text
    return text
