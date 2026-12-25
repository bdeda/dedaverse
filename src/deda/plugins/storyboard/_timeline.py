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
"""Frame math and edit operations for a :class:`~deda.plugins.storyboard.Cut`.

Conventions (these are the contract the player and the agents rely on):

* Shots are **back to back**: shot ``i`` starts on the frame where shot ``i - 1`` ends. Editing a shot's
  length therefore ripples everything after it.
* A durational transition is **centred on the cut** into its shot. For ``frames = f`` it covers ``f // 2``
  frames of the outgoing shot's tail and ``f - f // 2`` frames of the incoming shot's head. Shot lengths do
  not change; the outgoing and incoming media are held past their ends where needed.
* Inside the window, frame ``k`` (0 based) has mix ``(k + 1) / (f + 1)`` before easing, so neither shot is
  ever fully gone on a transition frame.
* A plate plays from its ``start`` until the next plate starts (its hold), or until the end of the shot.
* Edits that change shot lengths shorten adjacent transitions that no longer fit, and return the ids of the
  shots whose transition was changed so the UI can say so.
"""
from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import NamedTuple

from ._model import (DURATIONAL_TRANSITIONS, STAGE_BEST, STAGE_BLOCKOUT, STAGE_BOARDS, STAGE_FINAL, STAGES,
                     CameraMove, Cut, Plate, ShotSpec, Transition, new_id)

__all__ = [
    'EditHistory', 'FrameLayer', 'FrameState', 'PlateRange', 'ShotRange',
    'clamp_transitions', 'ease', 'frame_state', 'frames_to_timecode', 'max_transition_frames', 'merge_shots',
    'move_plate', 'move_rect_at', 'move_shot', 'plate_at', 'plate_ranges', 'resolve_stage', 'roll_edit',
    'set_shot_duration', 'set_transition', 'shot_at', 'shot_ranges', 'split_plate', 'split_shot',
    'timecode_to_frames', 'validate_cut',
]


class EditHistory:
    """Undo and redo for a cut, kept as snapshots of its dict form.

    Call :meth:`push` with the cut *before* changing it. Agent proposals that are accepted go through the
    same history, so accepting one can be undone like any other edit.
    """

    def __init__(self, limit: int = 100) -> None:
        if limit < 1:
            raise ValueError('limit must be at least 1.')
        self._limit = limit
        self._undo: list[dict] = []
        self._redo: list[dict] = []

    @property
    def can_redo(self) -> bool:
        """``True`` if :meth:`redo` has something to restore."""
        return bool(self._redo)

    @property
    def can_undo(self) -> bool:
        """``True`` if :meth:`undo` has something to restore."""
        return bool(self._undo)

    def push(self, cut: Cut) -> None:
        """Remember the cut as it is now, before an edit. Clears the redo stack."""
        self._undo.append(cut.to_dict())
        del self._undo[:-self._limit]
        self._redo.clear()

    def redo(self, current: Cut) -> Cut:
        """Return the cut that :meth:`undo` replaced.

        Raises:
            IndexError: If there is nothing to redo.
        """
        if not self._redo:
            raise IndexError('Nothing to redo.')
        self._undo.append(current.to_dict())
        return Cut.from_dict(self._redo.pop())

    def undo(self, current: Cut) -> Cut:
        """Return the cut as it was before the last pushed edit.

        Args:
            current: The cut as it is now, kept so :meth:`redo` can return to it.

        Raises:
            IndexError: If there is nothing to undo.
        """
        if not self._undo:
            raise IndexError('Nothing to undo.')
        self._redo.append(current.to_dict())
        return Cut.from_dict(self._undo.pop())


@dataclass(frozen=True)
class FrameLayer:
    """One shot contributing to a frame of the cut.

    Attributes:
        shot_id: The shot.
        local_frame: Frame inside the shot, clamped to ``0 .. duration - 1`` (media is held past its ends).
        raw_frame: The unclamped frame inside the shot. Below 0 or at/after the duration means "held".
        weight: How much this layer shows, 0 to 1.
        role: ``solo``, ``outgoing`` or ``incoming``.
    """

    shot_id: str
    local_frame: int
    raw_frame: int
    weight: float
    role: str


@dataclass(frozen=True)
class FrameState:
    """What the player must draw for one frame of the cut.

    Attributes:
        frame: The cut frame.
        layers: The contributing shots, bottom first. Empty for black (outside the cut, or mid-dip).
        transition: The transition in progress, or ``None``.
        progress: Eased progress through the transition (0 when there is none).
    """

    frame: int
    layers: tuple[FrameLayer, ...]
    transition: Transition | None = None
    progress: float = 0.0


class PlateRange(NamedTuple):
    """A plate and the shot frames it plays: ``start`` up to but not including ``end``."""

    plate: Plate
    start: int
    end: int

    @property
    def duration(self) -> int:
        """Length of the hold in frames."""
        return self.end - self.start

    def progress(self, local_frame: int) -> float:
        """Return 0 to 1 through the hold (0 for a one frame hold), for driving a camera move."""
        if self.duration <= 1:
            return 0.0
        return min(1.0, max(0.0, (local_frame - self.start) / (self.duration - 1)))


class ShotRange(NamedTuple):
    """A shot and the cut frames it covers: ``start`` up to but not including ``end``."""

    shot: ShotSpec
    start: int
    end: int

    @property
    def duration(self) -> int:
        """Length in frames."""
        return self.end - self.start


def clamp_transitions(cut: Cut) -> list[str]:
    """Shorten (or turn into cuts) any transition that no longer fits, until all fit.

    Returns:
        Ids of the shots whose transition was changed, in order, without repeats.
    """
    changed: list[str] = []
    again = True
    while again:
        again = False
        for index, shot in enumerate(cut.shots):
            transition = shot.transition_in
            if transition.kind not in DURATIONAL_TRANSITIONS:
                continue
            limit = max_transition_frames(cut, index)
            if transition.frames <= limit:
                continue
            if limit < 1:
                shot.transition_in = Transition()
            else:
                transition.frames = limit
            if shot.id not in changed:
                changed.append(shot.id)
            again = True
    return changed


def ease(curve: str, t: float) -> float:
    """Apply an easing curve to ``t`` (clamped to 0..1).

    Raises:
        ValueError: If the curve is unknown.
    """
    t = min(1.0, max(0.0, t))
    if curve == 'linear':
        return t
    if curve == 'ease_in':
        return t * t
    if curve == 'ease_out':
        return 1.0 - (1.0 - t) ** 2
    if curve == 'ease_in_out':
        return t * t * (3.0 - 2.0 * t)
    raise ValueError(f'Unknown curve {curve!r}.')


def frame_state(cut: Cut, frame: int) -> FrameState:
    """Work out which shots contribute to ``frame`` of the cut and how much.

    Frames outside the cut give a state with no layers.
    """
    current = shot_at(cut, frame)
    if current is None:
        return FrameState(frame=frame, layers=())
    ranges = shot_ranges(cut)
    index = cut.shots.index(current.shot)
    for boundary in (index, index + 1):
        window = _window(ranges, boundary)
        if window is None or not window[0] <= frame < window[1]:
            continue
        transition = cut.shots[boundary].transition_in
        position = (frame - window[0] + 1) / (transition.frames + 1)
        mix = ease(transition.curve, position)
        if transition.kind == 'dip':
            outgoing, incoming = 1.0 - min(1.0, 2.0 * mix), max(0.0, 2.0 * mix - 1.0)
        else:
            outgoing, incoming = 1.0 - mix, mix
        layers = tuple(layer for layer in (
            _layer(ranges[boundary - 1], frame, outgoing, 'outgoing'),
            _layer(ranges[boundary], frame, incoming, 'incoming')) if layer.weight > 0.0)
        return FrameState(frame=frame, layers=layers, transition=transition, progress=mix)
    return FrameState(frame=frame, layers=(_layer(current, frame, 1.0, 'solo'),))


def frames_to_timecode(frame: int, fps: float) -> str:
    """Format a frame count as non-drop ``HH:MM:SS:FF`` using the nearest whole frame rate.

    Raises:
        ValueError: If ``frame`` is negative or ``fps`` is not positive.
    """
    if frame < 0:
        raise ValueError('frame must not be negative.')
    base = _nominal_fps(fps)
    seconds, frames = divmod(frame, base)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours:02d}:{minutes:02d}:{seconds:02d}:{frames:02d}'


def max_transition_frames(cut: Cut, index: int) -> int:
    """Return the longest durational transition that can enter shot ``index`` given its neighbours.

    The outgoing half must fit in the previous shot after that shot's own incoming half, and the incoming
    half must fit in this shot before the next shot's outgoing half. The first shot cannot have one.
    """
    count = len(cut.shots)
    if index < 1 or index >= count:
        return 0
    previous, current = cut.shots[index - 1], cut.shots[index]
    after_previous = _after(previous.transition_in) if index - 1 >= 1 else 0
    before_next = _before(cut.shots[index + 1].transition_in) if index + 1 < count else 0
    room_out = previous.duration - after_previous
    room_in = current.duration - before_next
    return max(0, min(2 * room_out + 1, 2 * room_in))


def merge_shots(cut: Cut, first_id: str, second_id: str) -> ShotSpec:
    """Merge ``second_id`` into the shot before it.

    Plates of the second shot move to the end of the first; the cut between them disappears. Refused when
    either shot has a blockout or takes, so generated work is never silently dropped.

    Raises:
        KeyError: If a shot does not exist.
        ValueError: If the shots are not adjacent, or either has a blockout or takes.
    """
    first_index, second_index = cut.index_of(first_id), cut.index_of(second_id)
    if second_index != first_index + 1:
        raise ValueError(f'{second_id} must directly follow {first_id}.')
    first, second = cut.shots[first_index], cut.shots[second_index]
    for shot in (first, second):
        _require_no_generated_work(shot, 'merge')
    for plate in second.plates:
        plate.start += first.duration
    first.plates.extend(second.plates)
    first.duration += second.duration
    first.script_lines.extend(line for line in second.script_lines if line not in first.script_lines)
    first.assets.extend(asset for asset in second.assets if asset not in first.assets)
    known = {(item.asset, item.file) for item in first.refs.items}
    first.refs.items.extend(item for item in second.refs.items if (item.asset, item.file) not in known)
    first.refs.edited = first.refs.edited or second.refs.edited
    first.description = first.description or second.description
    first.notes = '\n'.join(text for text in (first.notes, second.notes) if text)
    del cut.shots[second_index]
    clamp_transitions(cut)
    return first


def move_plate(cut: Cut, shot_id: str, plate_id: str, start: int) -> None:
    """Move a plate to a new start frame inside its shot.

    Raises:
        KeyError: If the shot or plate does not exist.
        ValueError: If ``start`` is outside the shot.
    """
    _check_integer('start', start)
    shot = cut.get_shot(shot_id)
    plate = _get_plate(shot, plate_id)
    if not 0 <= start < shot.duration:
        raise ValueError(f'Plate start {start} is outside shot {shot_id} (0 to {shot.duration - 1}).')
    plate.start = start


def move_rect_at(move: CameraMove, t: float) -> tuple[float, float, float, float]:
    """Return the crop rectangle of a camera move at ``t`` (0 to 1 through the plate's hold)."""
    mix = ease(move.curve, t)
    return tuple(a + (b - a) * mix for a, b in zip(move.start_rect, move.end_rect))  # type: ignore[return-value]


def move_shot(cut: Cut, shot_id: str, new_index: int) -> list[str]:
    """Move a shot to a new position in the cut.

    Returns:
        Ids of shots whose transition no longer fitted and was shortened.

    Raises:
        KeyError: If the shot does not exist.
        ValueError: If ``new_index`` is outside the cut.
    """
    _check_integer('new_index', new_index)
    index = cut.index_of(shot_id)
    if not 0 <= new_index < len(cut.shots):
        raise ValueError(f'Position {new_index} is outside the cut (0 to {len(cut.shots) - 1}).')
    cut.shots.insert(new_index, cut.shots.pop(index))
    return clamp_transitions(cut)


def plate_at(shot: ShotSpec, local_frame: int) -> PlateRange | None:
    """Return the plate playing at a frame inside the shot, or ``None`` (before the first plate, or no plates)."""
    for hold in plate_ranges(shot):
        if hold.start <= local_frame < hold.end:
            return hold
    return None


def plate_ranges(shot: ShotSpec) -> list[PlateRange]:
    """Return the playing plates of a shot in order, each with its hold.

    Rejected plates and plates starting at or after the end of the shot are left out. When two plates start on
    the same frame, the one later in the list wins.
    """
    playing: dict[int, Plate] = {}
    for plate in shot.plates:
        if plate.status != 'rejected' and plate.start < shot.duration:
            playing[plate.start] = plate
    starts = sorted(playing)
    ends = starts[1:] + [shot.duration]
    return [PlateRange(playing[start], start, end) for start, end in zip(starts, ends)]


def resolve_stage(shot: ShotSpec, requested: str | None = None) -> str | None:
    """Return the stage the player should show for a shot, or ``None`` if nothing is available.

    ``best`` gives the highest-fidelity stage that exists. A named stage gives itself if available,
    otherwise the next lower one ("final, then blockout, then boards"); it never jumps up.

    Raises:
        ValueError: If ``requested`` is not a stage name or ``best``.
    """
    requested = requested or shot.stage_active
    if requested != STAGE_BEST and requested not in STAGES:
        raise ValueError(f'Unknown stage {requested!r}.')
    available = {
        STAGE_FINAL: shot.picked_take() is not None,
        STAGE_BLOCKOUT: shot.blockout is not None and shot.blockout.status != 'rejected',
        STAGE_BOARDS: bool(plate_ranges(shot)),
    }
    order = (STAGE_FINAL, STAGE_BLOCKOUT, STAGE_BOARDS)
    if requested != STAGE_BEST:
        order = order[order.index(requested):]
    for stage in order:
        if available[stage]:
            return stage
    return None


def roll_edit(cut: Cut, left_id: str, delta: int) -> list[str]:
    """Move the cut between a shot and the next one by ``delta`` frames, keeping the total length.

    A positive ``delta`` lengthens the left shot and shortens the right one. Plates keep their start frame
    relative to their own shot.

    Returns:
        Ids of shots whose transition no longer fitted and was shortened.

    Raises:
        KeyError: If the shot does not exist.
        ValueError: If there is no next shot, or either shot would become shorter than one frame.
    """
    _check_integer('delta', delta)
    index = cut.index_of(left_id)
    if index + 1 >= len(cut.shots):
        raise ValueError(f'{left_id} is the last shot; there is no cut to roll.')
    left, right = cut.shots[index], cut.shots[index + 1]
    if left.duration + delta < 1 or right.duration - delta < 1:
        raise ValueError(f'Rolling by {delta} would leave a shot shorter than one frame.')
    left.duration += delta
    right.duration -= delta
    return clamp_transitions(cut)


def set_shot_duration(cut: Cut, shot_id: str, frames: int) -> list[str]:
    """Set a shot's length; later shots ripple.

    Plates that now start after the end of the shot are kept but stop playing (see :func:`plate_ranges`).

    Returns:
        Ids of shots whose transition no longer fitted and was shortened.

    Raises:
        KeyError: If the shot does not exist.
        ValueError: If ``frames`` is not an integer of at least 1.
    """
    if not isinstance(frames, int) or isinstance(frames, bool) or frames < 1:
        raise ValueError(f'A shot must be at least 1 frame long, got {frames!r}.')
    cut.get_shot(shot_id).duration = frames
    return clamp_transitions(cut)


def set_transition(cut: Cut, shot_id: str, transition: Transition) -> None:
    """Set the transition into a shot.

    Raises:
        KeyError: If the shot does not exist.
        ValueError: If a durational transition is longer than :func:`max_transition_frames` allows
            (the first shot allows none).
    """
    index = cut.index_of(shot_id)
    if transition.kind in DURATIONAL_TRANSITIONS:
        limit = max_transition_frames(cut, index)
        if transition.frames > limit:
            raise ValueError(f'A transition into {shot_id} can be at most {limit} frames here, '
                             f'got {transition.frames}.')
    cut.shots[index].transition_in = transition


def shot_at(cut: Cut, frame: int) -> ShotRange | None:
    """Return the shot playing at a cut frame, or ``None`` outside the cut."""
    for covered in shot_ranges(cut):
        if covered.start <= frame < covered.end:
            return covered
    return None


def shot_ranges(cut: Cut) -> list[ShotRange]:
    """Return every shot with the cut frames it covers."""
    ranges = []
    start = 0
    for shot in cut.shots:
        ranges.append(ShotRange(shot, start, start + shot.duration))
        start += shot.duration
    return ranges


def split_plate(cut: Cut, shot_id: str, plate_id: str, at_frame: int, new_plate_id: str | None = None) -> Plate:
    """Split a plate's hold in two at a shot frame; the new plate shows the same image.

    The new plate starts as a draft with no camera move, so the original's move now spans only its shorter hold.

    Returns:
        The new plate.

    Raises:
        KeyError: If the shot or plate does not exist.
        ValueError: If the plate is not playing, or ``at_frame`` is not strictly inside its hold.
    """
    _check_integer('at_frame', at_frame)
    shot = cut.get_shot(shot_id)
    plate = _get_plate(shot, plate_id)
    hold = next((item for item in plate_ranges(shot) if item.plate is plate), None)
    if hold is None:
        raise ValueError(f'Plate {plate_id} is not playing in shot {shot_id}.')
    if not hold.start < at_frame < hold.end:
        raise ValueError(f'Split frame {at_frame} must be inside the plate hold ({hold.start} to {hold.end}).')
    used = {other.id for each in cut.shots for other in each.plates}
    if new_plate_id in used:
        raise ValueError(f'Plate id {new_plate_id!r} is already used in this cut.')
    new_plate_id = new_plate_id or next(item for item in (new_id('plate') for _ in itertools.count())
                                        if item not in used)
    new_plate = Plate(id=new_plate_id, file=plate.file, version=plate.version, start=at_frame,
                      role=plate.role, prompt=plate.prompt, note=plate.note)
    shot.plates.insert(shot.plates.index(plate) + 1, new_plate)
    return new_plate


def split_shot(cut: Cut, shot_id: str, at_frame: int, new_shot_id: str) -> ShotSpec:
    """Split a shot in two at a shot frame; the second half becomes ``new_shot_id``.

    Plates starting at or after the split move to the second shot. The plate playing across the split is
    copied there too, starting at frame 0. Refused when the shot has a blockout or takes.

    Returns:
        The new (second) shot.

    Raises:
        KeyError: If the shot does not exist.
        ValueError: If ``at_frame`` is not strictly inside the shot, ``new_shot_id`` is taken, or the shot has
            a blockout or takes.
    """
    _check_integer('at_frame', at_frame)
    if not isinstance(new_shot_id, str) or not new_shot_id:
        raise ValueError('The new shot needs a name.')
    index = cut.index_of(shot_id)
    shot = cut.shots[index]
    if not 0 < at_frame < shot.duration:
        raise ValueError(f'Split frame {at_frame} must be inside shot {shot_id} (1 to {shot.duration - 1}).')
    if any(other.id == new_shot_id for other in cut.shots):
        raise ValueError(f'A shot named {new_shot_id!r} already exists.')
    _require_no_generated_work(shot, 'split')
    across = plate_at(shot, at_frame)
    first_half = [plate for plate in shot.plates if plate.start < at_frame]
    second_half = [plate for plate in shot.plates if plate.start >= at_frame]
    for plate in second_half:
        plate.start -= at_frame
    if across is not None and across.start < at_frame:
        copy = Plate.from_dict(across.plate.to_dict())
        copy.id, copy.start = new_id('plate'), 0
        second_half.insert(0, copy)
    new_shot = ShotSpec(
        id=new_shot_id, duration=shot.duration - at_frame, plates=second_half, script_scene=shot.script_scene,
        script_lines=list(shot.script_lines), description=shot.description, stage_active=shot.stage_active,
        refs=type(shot.refs).from_dict(shot.refs.to_dict()), assets=list(shot.assets))
    shot.duration = at_frame
    shot.plates = first_half
    cut.shots.insert(index + 1, new_shot)
    clamp_transitions(cut)
    return new_shot


def timecode_to_frames(timecode: str, fps: float) -> int:
    """Parse non-drop ``HH:MM:SS:FF`` (``;`` also accepted before the frames) into a frame count.

    Raises:
        ValueError: If the text is not a valid timecode for this frame rate.
    """
    base = _nominal_fps(fps)
    parts = timecode.replace(';', ':').split(':')
    if len(parts) != 4 or not all(part.isdigit() for part in parts):
        raise ValueError(f'Not a timecode (HH:MM:SS:FF): {timecode!r}.')
    hours, minutes, seconds, frames = (int(part) for part in parts)
    if minutes > 59 or seconds > 59 or frames >= base:
        raise ValueError(f'Timecode field out of range for {base} fps: {timecode!r}.')
    return ((hours * 60 + minutes) * 60 + seconds) * base + frames


def validate_cut(cut: Cut) -> list[str]:
    """Check the rules that involve more than one object and return a message for each problem.

    An empty list means the cut is consistent. Checks: unique ids, media paths that stay inside the
    project, plates and transitions that fit their shots, one picked take per shot, take stages.
    """
    problems: list[str] = []
    _check_unique(problems, 'shot', [shot.id for shot in cut.shots])
    _check_unique(problems, 'plate', [plate.id for shot in cut.shots for plate in shot.plates])
    _check_unique(problems, 'take', [take.id for shot in cut.shots for take in _takes(shot)])
    _check_unique(problems, 'audio clip', [clip.id for clip in cut.audio])
    for index, shot in enumerate(cut.shots):
        label = f'Shot {shot.id}'
        for plate in shot.plates:
            _check_path(problems, f'{label} plate {plate.id}', plate.file)
            if plate.start >= shot.duration:
                problems.append(f'{label} plate {plate.id} starts at frame {plate.start}, after the shot ends '
                                f'({shot.duration} frames).')
        holds = plate_ranges(shot)
        if holds and holds[0].start != 0:
            problems.append(f'{label} has nothing playing before frame {holds[0].start} '
                            '(first plate should start at 0).')
        transition = shot.transition_in
        if transition.kind in DURATIONAL_TRANSITIONS and transition.frames > max_transition_frames(cut, index):
            problems.append(f'{label} {transition.kind} of {transition.frames} frames does not fit '
                            f'(at most {max_transition_frames(cut, index)}).')
        if shot.blockout is not None and shot.blockout.stage != STAGE_BLOCKOUT:
            problems.append(f'{label} blockout take {shot.blockout.id} has stage {shot.blockout.stage!r}.')
        if any(take.stage != STAGE_FINAL for take in shot.takes):
            problems.append(f'{label} has a take that is not a final take.')
        if sum(take.status == 'picked' for take in shot.takes) > 1:
            problems.append(f'{label} has more than one picked take.')
        for take in _takes(shot):
            _check_path(problems, f'{label} take {take.id}', take.file)
        for item in shot.refs.items:
            _check_path(problems, f'{label} reference {item.role}', item.file)
    for clip in cut.audio:
        _check_path(problems, f'Audio clip {clip.id}', clip.file)
    return problems


def _after(transition: Transition) -> int:
    """Frames of the incoming shot's head used by a transition."""
    if transition.kind not in DURATIONAL_TRANSITIONS:
        return 0
    return transition.frames - transition.frames // 2


def _before(transition: Transition) -> int:
    """Frames of the outgoing shot's tail used by a transition."""
    if transition.kind not in DURATIONAL_TRANSITIONS:
        return 0
    return transition.frames // 2


def _check_integer(name: str, value: object) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f'{name} must be a whole number of frames, got {value!r}.')


def _check_path(problems: list[str], label: str, path: str) -> None:
    if not path:
        problems.append(f'{label} has no file.')
    elif path.startswith(('/', '\\')) or '\\' in path or ':' in path.split('/')[0] or '..' in path.split('/'):
        problems.append(f'{label} file {path!r} must be a relative path inside the project.')


def _check_unique(problems: list[str], kind: str, ids: list[str]) -> None:
    seen: set[str] = set()
    for item in ids:
        if item in seen:
            problems.append(f'Duplicate {kind} id {item!r}.')
        seen.add(item)


def _get_plate(shot: ShotSpec, plate_id: str) -> Plate:
    for plate in shot.plates:
        if plate.id == plate_id:
            return plate
    raise KeyError(f'No plate {plate_id!r} in shot {shot.id}.')


def _layer(covered: ShotRange, frame: int, weight: float, role: str) -> FrameLayer:
    raw = frame - covered.start
    return FrameLayer(shot_id=covered.shot.id, local_frame=min(max(raw, 0), covered.shot.duration - 1),
                      raw_frame=raw, weight=weight, role=role)


def _nominal_fps(fps: float) -> int:
    if not isinstance(fps, (int, float)) or isinstance(fps, bool) or fps <= 0:
        raise ValueError(f'fps must be positive, got {fps!r}.')
    return max(1, round(fps))


def _require_no_generated_work(shot: ShotSpec, action: str) -> None:
    if shot.blockout is not None or shot.takes:
        raise ValueError(f'Cannot {action} shot {shot.id}: it has a blockout or takes. '
                         'Reject or remove them first so generated work is not lost.')


def _takes(shot: ShotSpec) -> list:
    return ([shot.blockout] if shot.blockout is not None else []) + list(shot.takes)


def _window(ranges: list[ShotRange], boundary: int) -> tuple[int, int] | None:
    """Return the cut frames ``[start, end)`` of the transition into shot ``boundary``, or ``None``."""
    if boundary < 1 or boundary >= len(ranges):
        return None
    transition = ranges[boundary].shot.transition_in
    if transition.kind not in DURATIONAL_TRANSITIONS:
        return None
    cut_frame = ranges[boundary].start
    return cut_frame - _before(transition), cut_frame + _after(transition)
