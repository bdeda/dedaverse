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
"""New plate versions, and working out which blockouts and takes they leave out of date.

A take records what it was made from in :attr:`~deda.plugins.storyboard.StageTake.inputs` (see
:func:`record_inputs`). It is **out of date** when the shot now uses another version of one of those files, when the
shot's length changed, or when the blockout it was built from is itself out of date. Nothing is rebuilt here; the
functions only report. :func:`keep_take` records that a person chose to keep a take anyway, and it is reported again
only if something else changes.

Only files named in ``inputs`` are compared, so a take with no recorded inputs is never reported, and neither is a
plate added to the shot later.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import NamedTuple

from ._model import STAGE_BLOCKOUT, Cut, Plate, ShotSpec, StageTake
from ._sketch import PlateSketch, sketch_to_json
from ._store import content_dir, list_versions, relative_media_path, resolve_media_path, shot_prim_path, versioned_name
from ._timeline import plate_ranges, shot_ranges

__all__ = ['EditImpact', 'OutOfDate', 'edit_impact', 'import_board_image', 'keep_take', 'out_of_date',
           'plate_sketch_path', 'record_inputs', 'save_plate_version']

log = logging.getLogger(__name__)

_VERSIONED = re.compile(r'^(?P<stem>.+)_v(?P<version>\d{3,})\.[A-Za-z0-9]+$')
_NOT_NAME = re.compile(r'[^A-Za-z0-9_-]+')
_PNG = b'\x89PNG\r\n\x1a\n'


class EditImpact(NamedTuple):
    """What an edit would do to the rest of the cut.

    Attributes:
        out_of_date: ``(shot id, take id)`` of blockouts and takes that become out of date.
        moved: ``(shot id, frames)`` for shots that start later (positive) or earlier.
        duration_delta: Change of the cut's length in frames.
    """

    out_of_date: tuple[tuple[str, str], ...]
    moved: tuple[tuple[str, int], ...]
    duration_delta: int


class OutOfDate(NamedTuple):
    """One reason a take no longer matches its shot.

    Attributes:
        reason: ``version`` (an input has another version), ``length`` (the shot was retimed) or ``blockout``
            (the blockout it used is out of date).
        used: What the take was made from: a file, or a length in frames.
        current: What the shot has now.
    """

    reason: str
    used: str
    current: str


def edit_impact(before: Cut, after: Cut) -> EditImpact:
    """Compare a cut with a proposed version of it, so the effect can be shown before it is accepted.

    Args:
        before: The cut as it is.
        after: A copy of the cut with the edit applied.
    """
    known = {(shot.id, take.id) for shot in before.shots for take in _all_takes(shot) if out_of_date(shot, take)}
    stale = tuple((shot.id, take.id) for shot in after.shots for take in _all_takes(shot)
                  if out_of_date(shot, take) and (shot.id, take.id) not in known)
    starts = {covered.shot.id: covered.start for covered in shot_ranges(before)}
    moved = tuple((covered.shot.id, covered.start - starts[covered.shot.id]) for covered in shot_ranges(after)
                  if covered.shot.id in starts and covered.start != starts[covered.shot.id])
    return EditImpact(stale, moved, after.duration - before.duration)


def import_board_image(project_root: str | Path, sequence_prim: str, shot_id: str, source: str | Path,
                       descriptor: str = '') -> str:
    """Return the project-relative path of an image to use in a shot, copying it in if it is outside.

    An image already inside the project is used where it is. Any other is copied to the shot's ``boards`` folder as
    ``<shot>_boards_<descriptor>_v###.<ext>``, so the shot does not depend on a file elsewhere.

    Args:
        project_root: The project's root directory.
        sequence_prim: Prim path of the sequence, e.g. ``/Sequences/SQ010``.
        shot_id: The shot.
        source: The image.
        descriptor: Name for a copy. By default ``ref-`` and the file's own name, for a sketch layer.

    Raises:
        ValueError: If the shot's path or the file's extension is not valid.
        OSError: If the file cannot be read or copied.
    """
    path = Path(source)
    try:
        return relative_media_path(project_root, path)
    except ValueError:
        pass
    folder = content_dir(project_root, shot_prim_path(sequence_prim, shot_id), 'boards')
    descriptor = descriptor or 'ref-' + (_NOT_NAME.sub('-', path.stem).strip('-_') or 'image')
    ext = path.suffix[1:].lower()
    taken = list_versions(folder, shot_id, 'boards', descriptor, ext)
    data = path.read_bytes()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / versioned_name(shot_id, 'boards', descriptor, taken[-1][0] + 1 if taken else 1, ext)
    _write_new(target, data)
    log.info(f'Copied {path} to {target}')
    return relative_media_path(project_root, target)


def keep_take(shot: ShotSpec, take: StageTake) -> None:
    """Accept a take as it is although it is out of date.

    It is reported again only when an input changes once more.
    """
    take.kept = [_token(item) for item in _reasons(shot, take)]


def out_of_date(shot: ShotSpec, take: StageTake) -> list[OutOfDate]:
    """Return why a take no longer matches its shot. An empty list means it is current, or was kept on purpose."""
    return [item for item in _reasons(shot, take) if _token(item) not in take.kept]


def plate_sketch_path(project_root: str | Path, plate: Plate) -> Path | None:
    """Return the layered sketch saved beside a plate version, or ``None`` if there is none.

    Raises:
        ValueError: If the plate's path leads outside the project.
    """
    path = resolve_media_path(project_root, plate.file).with_suffix('.json')
    return path if path.is_file() else None


def record_inputs(shot: ShotSpec, take: StageTake) -> None:
    """Store the shot's current length, plates, references and (for a final take) blockout as what a take is made from.

    Call this when a take is created. Extra inputs already listed, such as guide passes, are kept.
    """
    for file in _current_files(shot, take):
        if file not in take.inputs:
            take.inputs.append(file)
    take.shot_frames = shot.duration
    take.kept = []


def save_plate_version(cut: Cut, project_root: str | Path, sequence_prim: str, shot_id: str, plate_id: str,
                       png: bytes, sketch: PlateSketch | None = None) -> Path:
    """Publish an image as the next version of a plate and point the shot at it.

    The new file goes in the shot's ``boards`` folder with the next free version number, and no existing file is
    overwritten. The plate returns to ``draft`` because the new image has not been approved. The cut is changed in
    memory only; push it to the edit history first and save it afterwards.

    Args:
        cut: The cut to change.
        project_root: The project's root directory.
        sequence_prim: Prim path of the sequence, e.g. ``/Sequences/SQ010``.
        shot_id: The shot.
        plate_id: The plate to revise.
        png: The flattened image, as PNG data.
        sketch: The layers it was flattened from, written beside the image so they can be edited again.

    Returns:
        Path of the new image.

    Raises:
        KeyError: If the shot or plate does not exist.
        ValueError: If a name is not valid or ``png`` is not PNG data.
        FileExistsError: If another writer took the version first.
        OSError: If a file cannot be written.
    """
    if not png.startswith(_PNG):
        raise ValueError('A plate version must be PNG data.')
    shot = cut.get_shot(shot_id)
    plate = next((item for item in shot.plates if item.id == plate_id), None)
    if plate is None:
        raise KeyError(f'No plate {plate_id!r} in shot {shot_id}.')
    folder = content_dir(project_root, shot_prim_path(sequence_prim, shot_id), 'boards')
    descriptor = _descriptor(shot_id, plate)
    extensions = {'png', 'json', Path(plate.file).suffix[1:].lower() or 'png'}
    taken = [number for ext in extensions for number, _ in list_versions(folder, shot_id, 'boards', descriptor, ext)]
    version = max([plate.version, *taken]) + 1
    path = folder / versioned_name(shot_id, 'boards', descriptor, version, 'png')
    folder.mkdir(parents=True, exist_ok=True)
    layers = path.with_suffix('.json')
    if sketch is not None:
        _write_new(layers, sketch_to_json(sketch).encode('utf-8'))
    try:
        _write_new(path, png)
    except OSError:
        if sketch is not None:
            layers.unlink(missing_ok=True)
        raise
    plate.file = relative_media_path(project_root, path)
    plate.version = version
    plate.status = 'draft'
    log.info(f'Saved plate {path}')
    return path


def _all_takes(shot: ShotSpec) -> list[StageTake]:
    return ([shot.blockout] if shot.blockout is not None else []) + shot.takes


def _current_files(shot: ShotSpec, take: StageTake) -> list[str]:
    files = [hold.plate.file for hold in plate_ranges(shot)] + [item.file for item in shot.refs.items]
    if take.stage != STAGE_BLOCKOUT and shot.blockout is not None:
        files.append(shot.blockout.file)
    return list(dict.fromkeys(files))


def _descriptor(shot_id: str, plate: Plate) -> str:
    """Return the plate's name in its file name, or one made from its id for a file that is not named our way."""
    match = _VERSIONED.match(Path(plate.file).name)
    prefix = f'{shot_id}_boards_'
    if match and match['stem'].startswith(prefix) and len(match['stem']) > len(prefix):
        return match['stem'][len(prefix):]
    return _NOT_NAME.sub('-', plate.id).strip('-_') or 'plate'


def _key(file: str) -> str:
    """Return the path without version and extension, which is what versions of one file share."""
    folder, _, name = file.rpartition('/')
    match = _VERSIONED.match(name)
    return f'{folder}/{match["stem"]}' if match else file


def _reasons(shot: ShotSpec, take: StageTake) -> list[OutOfDate]:
    used: dict[str, str] = {}
    for file in take.inputs:
        used[_key(file)] = file
    found = [OutOfDate('version', used[_key(file)], file) for file in _current_files(shot, take)
             if _key(file) in used and file not in take.inputs]
    if take.shot_frames is not None and take.shot_frames != shot.duration:
        found.append(OutOfDate('length', str(take.shot_frames), str(shot.duration)))
    blockout = shot.blockout
    if blockout is not None and take is not blockout and blockout.file in take.inputs:
        upstream = out_of_date(shot, blockout)
        if upstream:
            found.append(OutOfDate('blockout', blockout.file, ', '.join(_token(item) for item in upstream)))
    return found


def _token(item: OutOfDate) -> str:
    return f'{item.reason}:{item.current}'


def _write_new(path: Path, data: bytes) -> None:
    """Write a file that must not exist yet, leaving nothing behind if writing fails."""
    with open(path, 'xb') as handle:
        try:
            handle.write(data)
        except OSError:
            handle.close()
            path.unlink(missing_ok=True)
            raise
