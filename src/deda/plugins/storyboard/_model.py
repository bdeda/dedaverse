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
"""Data model for the storyboard tool: the cut, its shots, plates, transitions, takes and reference packs.

Everything here is plain Python (no Qt, no USD, no network) so it can be unit tested and driven by agents.
Times are integer **frames** at the cut's frame rate. Media paths are stored relative to the project root,
with forward slashes.

The model validates *enumerations and basic types* when an object is built. Rules that involve several
objects (plates inside the shot, transitions that fit between neighbours, unique ids) are checked by
:func:`deda.plugins.storyboard.validate_cut`.
"""
from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass, field
from typing import Any

__all__ = [
    'AudioClip', 'CameraMove', 'Cut', 'CutFormatError', 'Plate', 'ReferenceItem', 'ReferencePack', 'ShotSpec',
    'StageTake', 'Transition',
    'AUDIO_KINDS', 'CURVES', 'DURATIONAL_TRANSITIONS', 'INSTANT_TRANSITIONS', 'PLATE_ROLES', 'PLATE_STATUSES',
    'SCHEMA_VERSION', 'STAGES', 'STAGE_BEST', 'STAGE_BLOCKOUT', 'STAGE_BOARDS', 'STAGE_FINAL', 'TAKE_STATUSES',
    'TRANSITION_KINDS',
    'new_id',
]

#: Version of the cut file schema. Older files are read; newer files are refused.
SCHEMA_VERSION = 1

STAGE_BOARDS = 'boards'
STAGE_BLOCKOUT = 'blockout'
STAGE_FINAL = 'final'
#: Pseudo-stage: play the highest-fidelity stage that exists for each shot.
STAGE_BEST = 'best'
#: Real stages, lowest fidelity first.
STAGES = (STAGE_BOARDS, STAGE_BLOCKOUT, STAGE_FINAL)

#: Transitions that blend over a number of frames centred on the cut.
DURATIONAL_TRANSITIONS = ('dissolve', 'dip', 'wipe', 'push')
#: Transitions that happen on a single frame. ``match`` is a hard cut flagged for alignment.
INSTANT_TRANSITIONS = ('cut', 'match')
TRANSITION_KINDS = INSTANT_TRANSITIONS + DURATIONAL_TRANSITIONS
CURVES = ('linear', 'ease_in', 'ease_out', 'ease_in_out')
PLATE_ROLES = ('key', 'start', 'end', 'alt')
PLATE_STATUSES = ('draft', 'proposed', 'approved', 'rejected')
TAKE_STATUSES = ('candidate', 'picked', 'rejected')
AUDIO_KINDS = ('dialogue', 'music', 'effects')


@dataclass
class AudioClip:
    """A scratch audio clip placed on the cut's timeline.

    Attributes:
        id: Unique id inside the cut.
        file: Media path relative to the project root.
        start: First frame on the cut timeline.
        duration: Length in frames.
        in_offset: Frames trimmed from the head of the source file.
        gain_db: Gain in decibels.
        kind: One of :data:`AUDIO_KINDS`.
    """

    id: str
    file: str
    start: int
    duration: int
    in_offset: int = 0
    gain_db: float = 0.0
    kind: str = 'dialogue'

    def __post_init__(self) -> None:
        _check_int('AudioClip.start', self.start, 0)
        _check_int('AudioClip.duration', self.duration, 1)
        _check_int('AudioClip.in_offset', self.in_offset, 0)
        _check_choice('AudioClip.kind', self.kind, AUDIO_KINDS)

    @property
    def end(self) -> int:
        """First frame after the clip."""
        return self.start + self.duration

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'AudioClip':
        """Build a clip from :meth:`to_dict` output."""
        return cls(id=_text(data, 'id'), file=_text(data, 'file'), start=data['start'], duration=data['duration'],
                   in_offset=data.get('in_offset', 0), gain_db=float(data.get('gain_db', 0.0)),
                   kind=data.get('kind', 'dialogue'))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'id': self.id, 'file': self.file, 'start': self.start, 'duration': self.duration,
                'in_offset': self.in_offset, 'gain_db': self.gain_db, 'kind': self.kind}


@dataclass
class CameraMove:
    """A camera move on a still plate, as a start and end crop of the image.

    Rectangles are ``(x, y, width, height)`` in normalised image coordinates, so the full image is
    ``(0, 0, 1, 1)``. A push in is a smaller end rectangle; a pan moves ``x``. ``kind`` is a label for the UI.

    Attributes:
        kind: ``none``, ``pan``, ``tilt``, ``zoom``, ``push``, ``slide`` or free text.
        start_rect: Crop at the first frame of the plate.
        end_rect: Crop at the last frame of the plate.
        curve: One of :data:`CURVES`.
    """

    kind: str = 'none'
    start_rect: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    end_rect: tuple[float, float, float, float] = (0.0, 0.0, 1.0, 1.0)
    curve: str = 'linear'

    def __post_init__(self) -> None:
        self.start_rect = _check_rect('CameraMove.start_rect', self.start_rect)
        self.end_rect = _check_rect('CameraMove.end_rect', self.end_rect)
        _check_choice('CameraMove.curve', self.curve, CURVES)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'CameraMove':
        """Build a move from :meth:`to_dict` output."""
        return cls(kind=data.get('kind', 'none'), start_rect=tuple(data.get('start_rect', (0, 0, 1, 1))),
                   end_rect=tuple(data.get('end_rect', (0, 0, 1, 1))), curve=data.get('curve', 'linear'))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'kind': self.kind, 'start_rect': list(self.start_rect), 'end_rect': list(self.end_rect),
                'curve': self.curve}


@dataclass
class Cut:
    """The edit of one sequence: ordered shots (back to back) plus scratch audio.

    Attributes:
        sequence: Name of the sequence, e.g. ``SQ010``.
        fps: Frames per second.
        width: Frame width in pixels.
        height: Frame height in pixels.
        version: Version number of this cut (``v012`` is ``12``).
        shots: Shots in playback order. Shot ``i`` starts where shot ``i - 1`` ends.
        audio: Audio clips, placed on the cut timeline.
        script_digest: Digest of the script the shot references were made from (empty if unknown).
    """

    sequence: str
    fps: float = 24.0
    width: int = 1920
    height: int = 1080
    version: int = 1
    shots: list[ShotSpec] = field(default_factory=list)
    audio: list[AudioClip] = field(default_factory=list)
    script_digest: str = ''

    def __post_init__(self) -> None:
        if not self.sequence:
            raise ValueError('Cut.sequence must not be empty.')
        if not isinstance(self.fps, (int, float)) or isinstance(self.fps, bool) or self.fps <= 0:
            raise ValueError(f'Cut.fps must be a positive number, got {self.fps!r}.')
        _check_int('Cut.width', self.width, 1)
        _check_int('Cut.height', self.height, 1)
        _check_int('Cut.version', self.version, 1)

    @property
    def duration(self) -> int:
        """Total length of the cut in frames (the shots are back to back; audio may extend past it)."""
        return sum(shot.duration for shot in self.shots)

    def copy(self) -> 'Cut':
        """Return a deep copy (through the dict form, so it is also a round-trip check)."""
        return Cut.from_dict(self.to_dict())

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'Cut':
        """Build a cut from :meth:`to_dict` output.

        Raises:
            CutFormatError: If the data is malformed or from a newer schema.
        """
        try:
            if not isinstance(data, dict):
                raise CutFormatError('A cut must be a JSON object.')
            schema = data.get('schema', SCHEMA_VERSION)
            if not isinstance(schema, int) or isinstance(schema, bool) or schema < 1:
                raise CutFormatError(f'Invalid schema version {schema!r}.')
            if schema > SCHEMA_VERSION:
                raise CutFormatError(f'Cut schema {schema} is newer than this code supports ({SCHEMA_VERSION}).')
            return cls(
                sequence=_text(data, 'sequence'), fps=data.get('fps', 24.0), width=data.get('width', 1920),
                height=data.get('height', 1080), version=data.get('version', 1),
                shots=[ShotSpec.from_dict(item) for item in _list(data, 'shots')],
                audio=[AudioClip.from_dict(item) for item in _list(data, 'audio')],
                script_digest=data.get('script_digest', ''))
        except CutFormatError:
            raise
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            raise CutFormatError(f'Malformed cut data: {err!r}') from err

    def get_shot(self, shot_id: str) -> 'ShotSpec':
        """Return the shot with the given id.

        Raises:
            KeyError: If there is no such shot.
        """
        for shot in self.shots:
            if shot.id == shot_id:
                return shot
        raise KeyError(f'No shot {shot_id!r} in cut {self.sequence}.')

    def index_of(self, shot_id: str) -> int:
        """Return the position of the shot in :attr:`shots`.

        Raises:
            KeyError: If there is no such shot.
        """
        for index, shot in enumerate(self.shots):
            if shot.id == shot_id:
                return index
        raise KeyError(f'No shot {shot_id!r} in cut {self.sequence}.')

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict, including the schema version."""
        return {'schema': SCHEMA_VERSION, 'sequence': self.sequence, 'fps': self.fps, 'width': self.width,
                'height': self.height, 'version': self.version, 'script_digest': self.script_digest,
                'shots': [shot.to_dict() for shot in self.shots],
                'audio': [clip.to_dict() for clip in self.audio]}


class CutFormatError(ValueError):
    """Raised when cut data is malformed, incomplete or from a newer schema than this code understands."""


@dataclass
class Plate:
    """One storyboard image used inside a shot.

    A plate plays from ``start`` (frames from the start of its shot) until the next plate starts, or the
    end of the shot. That is its hold.

    Attributes:
        id: Unique id inside the cut.
        file: Image path relative to the project root.
        version: Version of the plate file.
        start: Frame inside the shot where the plate begins.
        role: One of :data:`PLATE_ROLES`.
        status: One of :data:`PLATE_STATUSES`. Agents write ``proposed``; only a person approves.
        prompt: The text used to make or edit the plate.
        note: Free text, e.g. what the camera and actors do.
        move: Camera move applied to the still.
    """

    id: str
    file: str
    version: int = 1
    start: int = 0
    role: str = 'key'
    status: str = 'draft'
    prompt: str = ''
    note: str = ''
    move: CameraMove = field(default_factory=CameraMove)

    def __post_init__(self) -> None:
        _check_int('Plate.version', self.version, 1)
        _check_int('Plate.start', self.start, 0)
        _check_choice('Plate.role', self.role, PLATE_ROLES)
        _check_choice('Plate.status', self.status, PLATE_STATUSES)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'Plate':
        """Build a plate from :meth:`to_dict` output."""
        return cls(id=_text(data, 'id'), file=_text(data, 'file'), version=data.get('version', 1),
                   start=data.get('start', 0), role=data.get('role', 'key'), status=data.get('status', 'draft'),
                   prompt=data.get('prompt', ''), note=data.get('note', ''),
                   move=CameraMove.from_dict(data.get('move', {})))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'id': self.id, 'file': self.file, 'version': self.version, 'start': self.start,
                'role': self.role, 'status': self.status, 'prompt': self.prompt, 'note': self.note,
                'move': self.move.to_dict()}


@dataclass
class ReferenceItem:
    """One design file chosen from an asset to send to a generation model.

    Attributes:
        asset: Prim path of the asset, e.g. ``/Assets/Characters/Mara``.
        file: Design file path relative to the project root.
        role: What the file is, e.g. ``character_sheet``, ``turnaround_front``, ``expression_sheet``, ``palette``.
        version: Pinned version of the file, or ``None`` if unknown.
    """

    asset: str
    file: str
    role: str
    version: int | None = None

    def __post_init__(self) -> None:
        if self.version is not None:
            _check_int('ReferenceItem.version', self.version, 1)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'ReferenceItem':
        """Build an item from :meth:`to_dict` output."""
        return cls(asset=_text(data, 'asset'), file=_text(data, 'file'), role=_text(data, 'role'),
                   version=data.get('version'))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'asset': self.asset, 'file': self.file, 'role': self.role, 'version': self.version}


@dataclass
class ReferencePack:
    """The design references pinned to a shot.

    Attributes:
        items: The chosen files, in the order a model should receive them.
        edited: ``True`` once a person changed the automatic choice.
    """

    items: list[ReferenceItem] = field(default_factory=list)
    edited: bool = False

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'ReferencePack':
        """Build a pack from :meth:`to_dict` output."""
        return cls(items=[ReferenceItem.from_dict(item) for item in _list(data, 'items')],
                   edited=bool(data.get('edited', False)))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'items': [item.to_dict() for item in self.items], 'edited': self.edited}


@dataclass
class ShotSpec:
    """One shot of the cut.

    Attributes:
        id: Shot name, e.g. ``SH0040``. Unique inside the cut.
        duration: Length in frames. The shot's length is the contract downstream work follows.
        plates: Storyboard plates, in any order (they play in order of ``start``).
        transition_in: How the cut from the previous shot looks. Must be a cut for the first shot.
        script_scene: Id of the script scene this shot covers (``S03``), or empty.
        script_lines: Ids of the script lines this shot covers.
        description: Short summary of the shot.
        stage_active: Which stage the player shows: a stage name or :data:`STAGE_BEST`.
        blockout: The clay blockout take, if any.
        takes: Generated or edited final-video takes.
        refs: Design references pinned for generation.
        assets: Prim paths of the assets in the shot.
        notes: Free text.
    """

    id: str
    duration: int
    plates: list[Plate] = field(default_factory=list)
    # Transition and ReferencePack are defined below (classes are alphabetical), so the factories must be lazy.
    transition_in: Transition = field(default_factory=lambda: Transition())  # pylint: disable=unnecessary-lambda
    script_scene: str = ''
    script_lines: list[str] = field(default_factory=list)
    description: str = ''
    stage_active: str = STAGE_BEST
    blockout: StageTake | None = None
    takes: list[StageTake] = field(default_factory=list)
    refs: ReferencePack = field(default_factory=lambda: ReferencePack())  # pylint: disable=unnecessary-lambda
    assets: list[str] = field(default_factory=list)
    notes: str = ''

    def __post_init__(self) -> None:
        if not self.id:
            raise ValueError('ShotSpec.id must not be empty.')
        _check_int('ShotSpec.duration', self.duration, 1)
        _check_choice('ShotSpec.stage_active', self.stage_active, (STAGE_BEST,) + STAGES)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'ShotSpec':
        """Build a shot from :meth:`to_dict` output."""
        blockout = data.get('blockout')
        return cls(
            id=_text(data, 'id'), duration=data['duration'],
            plates=[Plate.from_dict(item) for item in _list(data, 'plates')],
            transition_in=Transition.from_dict(data.get('transition_in', {})),
            script_scene=data.get('script_scene', ''), script_lines=list(data.get('script_lines', [])),
            description=data.get('description', ''), stage_active=data.get('stage_active', STAGE_BEST),
            blockout=StageTake.from_dict(blockout) if blockout else None,
            takes=[StageTake.from_dict(item) for item in _list(data, 'takes')],
            refs=ReferencePack.from_dict(data.get('refs', {})), assets=list(data.get('assets', [])),
            notes=data.get('notes', ''))

    def picked_take(self) -> 'StageTake | None':
        """Return the final-video take marked ``picked``, or ``None``."""
        for take in self.takes:
            if take.status == 'picked':
                return take
        return None

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'id': self.id, 'duration': self.duration, 'plates': [plate.to_dict() for plate in self.plates],
                'transition_in': self.transition_in.to_dict(), 'script_scene': self.script_scene,
                'script_lines': list(self.script_lines), 'description': self.description,
                'stage_active': self.stage_active,
                'blockout': self.blockout.to_dict() if self.blockout else None,
                'takes': [take.to_dict() for take in self.takes], 'refs': self.refs.to_dict(),
                'assets': list(self.assets), 'notes': self.notes}


@dataclass
class StageTake:
    """A blockout render or a generated final-video clip, with the provenance to reproduce it.

    Attributes:
        id: Unique id inside the cut.
        stage: :data:`STAGE_BLOCKOUT` or :data:`STAGE_FINAL`.
        file: Video (or image sequence pattern) path relative to the project root.
        version: Version of the file.
        status: One of :data:`TAKE_STATUSES`. Nothing is promoted without a person picking it.
        provider: Who made it, e.g. ``comfyui``.
        template: Workflow template or recipe name.
        seed: Random seed, if any.
        recipe: Everything needed to repeat the run (prompt, settings, workflow values).
        inputs: Files that went in (plates, guide passes, reference files with versions).
        gpu_seconds: Measured GPU time.
        cost_usd: Money spent (hosted providers only).
        shot_frames: Length of the shot when this was made, or ``None`` if unknown.
        kept: Changes a person has seen and accepted without rebuilding (see ``keep_take``).
    """

    id: str
    stage: str
    file: str
    version: int = 1
    status: str = 'candidate'
    provider: str = ''
    template: str = ''
    seed: int | None = None
    recipe: dict[str, Any] = field(default_factory=dict)
    inputs: list[str] = field(default_factory=list)
    gpu_seconds: float = 0.0
    cost_usd: float = 0.0
    shot_frames: int | None = None
    kept: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        _check_choice('StageTake.stage', self.stage, (STAGE_BLOCKOUT, STAGE_FINAL))
        _check_int('StageTake.version', self.version, 1)
        _check_choice('StageTake.status', self.status, TAKE_STATUSES)
        if self.shot_frames is not None:
            _check_int('StageTake.shot_frames', self.shot_frames, 1)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'StageTake':
        """Build a take from :meth:`to_dict` output."""
        return cls(id=_text(data, 'id'), stage=data['stage'], file=_text(data, 'file'),
                   version=data.get('version', 1), status=data.get('status', 'candidate'),
                   provider=data.get('provider', ''), template=data.get('template', ''), seed=data.get('seed'),
                   recipe=copy.deepcopy(data.get('recipe', {})), inputs=list(data.get('inputs', [])),
                   gpu_seconds=float(data.get('gpu_seconds', 0.0)), cost_usd=float(data.get('cost_usd', 0.0)),
                   shot_frames=data.get('shot_frames'), kept=list(data.get('kept', [])))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'id': self.id, 'stage': self.stage, 'file': self.file, 'version': self.version,
                'status': self.status, 'provider': self.provider, 'template': self.template, 'seed': self.seed,
                'recipe': copy.deepcopy(self.recipe), 'inputs': list(self.inputs), 'gpu_seconds': self.gpu_seconds,
                'cost_usd': self.cost_usd, 'shot_frames': self.shot_frames, 'kept': list(self.kept)}


@dataclass
class Transition:
    """How a shot is entered from the previous one.

    Durational kinds (:data:`DURATIONAL_TRANSITIONS`) blend over ``frames`` frames centred on the cut.
    Instant kinds (:data:`INSTANT_TRANSITIONS`) must have ``frames == 0``.

    Attributes:
        kind: One of :data:`TRANSITION_KINDS`.
        frames: Length of the blend in frames.
        curve: One of :data:`CURVES`.
        params: Kind-specific settings (wipe direction, dip colour, match alignment).
    """

    kind: str = 'cut'
    frames: int = 0
    curve: str = 'linear'
    params: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        _check_choice('Transition.kind', self.kind, TRANSITION_KINDS)
        _check_int('Transition.frames', self.frames, 0)
        _check_choice('Transition.curve', self.curve, CURVES)
        if self.kind in INSTANT_TRANSITIONS and self.frames != 0:
            raise ValueError(f'A {self.kind!r} transition must have 0 frames, got {self.frames}.')
        if self.kind in DURATIONAL_TRANSITIONS and self.frames < 1:
            raise ValueError(f'A {self.kind!r} transition needs at least 1 frame.')

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> 'Transition':
        """Build a transition from :meth:`to_dict` output."""
        return cls(kind=data.get('kind', 'cut'), frames=data.get('frames', 0), curve=data.get('curve', 'linear'),
                   params=copy.deepcopy(data.get('params', {})))

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-compatible dict."""
        return {'kind': self.kind, 'frames': self.frames, 'curve': self.curve, 'params': copy.deepcopy(self.params)}


def new_id(prefix: str) -> str:
    """Return a new unique id such as ``plate_3f9a1c0e``.

    Args:
        prefix: Short label for the kind of object.
    """
    return f'{prefix}_{uuid.uuid4().hex[:8]}'


def _check_choice(name: str, value: Any, allowed: tuple[str, ...]) -> None:
    if value not in allowed:
        raise ValueError(f'{name} must be one of {allowed}, got {value!r}.')


def _check_int(name: str, value: Any, minimum: int) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValueError(f'{name} must be an integer, got {value!r}.')
    if value < minimum:
        raise ValueError(f'{name} must be at least {minimum}, got {value}.')


def _check_rect(name: str, value: Any) -> tuple[float, float, float, float]:
    try:
        x, y, width, height = (float(part) for part in value)
    except (TypeError, ValueError) as err:
        raise ValueError(f'{name} must be four numbers (x, y, width, height), got {value!r}.') from err
    if width <= 0 or height <= 0:
        raise ValueError(f'{name} needs a positive width and height, got {value!r}.')
    if x < 0 or y < 0 or x + width > 1.0 + 1e-9 or y + height > 1.0 + 1e-9:
        raise ValueError(f'{name} must lie inside the image (0 to 1), got {value!r}.')
    return (x, y, width, height)


def _list(data: dict[str, Any], key: str) -> list[Any]:
    value = data.get(key, [])
    if not isinstance(value, list):
        raise CutFormatError(f'{key!r} must be a list, got {type(value).__name__}.')
    return value


def _text(data: dict[str, Any], key: str) -> str:
    value = data[key]
    if not isinstance(value, str):
        raise CutFormatError(f'{key!r} must be text, got {type(value).__name__}.')
    return value
