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
"""Starting a cut: make one from a script, and fill its shots with existing images."""
from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from itertools import chain, count
from pathlib import Path

from ._model import Cut, Plate, new_id
from ._revisions import import_board_image
from ._script import Script, cut_from_script, load_script
from ._store import content_dir, latest_version, save_new_version, shot_prim_path
from ._timeline import plate_ranges

__all__ = ['SCRIPT_EXTENSIONS', 'add_plates', 'create_cut', 'import_plate', 'next_sequence_name', 'read_script']

log = logging.getLogger(__name__)

#: Script files that can be read. Final Draft, Word and PDF files must be exported to one of these first.
SCRIPT_EXTENSIONS = ('.fountain', '.spmd', '.txt', '.md')

_NUMBERED = re.compile(r'^SQ(\d+)$')
_NOT_NAME = re.compile(r'[^A-Za-z0-9_-]+')
_VERSION_END = re.compile(r'_v(\d{3,})$')


def add_plates(cut: Cut, shot_id: str, files: Sequence[str]) -> list[Plate]:
    """Add images to a shot as plates, sharing its time evenly.

    In a shot without plates they share the whole shot. Otherwise the shot's last plate and the new ones share the
    time the last plate had, so earlier timing is kept.

    Args:
        cut: The cut to change.
        shot_id: The shot.
        files: Image paths relative to the project root, in playing order.

    Returns:
        The new plates.

    Raises:
        KeyError: If the shot does not exist.
        ValueError: If there is less than one frame for each plate.
    """
    shot = cut.get_shot(shot_id)
    holds = plate_ranges(shot)
    first = holds[-1].start if holds else 0
    parts = len(files) + bool(holds)
    room = shot.duration - first
    if room < parts:
        raise ValueError(f'{shot_id} has {room} frame(s) left for {parts} plates. Make the shot longer first.')
    plates = []
    for position, file in enumerate(files, start=parts - len(files)):
        version = _VERSION_END.search(Path(file).stem)
        plates.append(Plate(id=new_id('plate'), file=file, version=max(1, int(version[1])) if version else 1,
                            start=first + position * room // parts))
    shot.plates.extend(plates)
    return plates


def create_cut(project_root: str | Path, sequence: str, script: Script, fps: float = 24.0, width: int = 1920,
               height: int = 1080) -> Path:
    """Make a rough cut from a script, one shot for each scene, and save it as the sequence's first version.

    Args:
        project_root: The project's root directory.
        sequence: Name of the sequence, e.g. ``SQ010``.
        script: The script, from :func:`read_script`.
        fps: Frame rate of the cut.
        width: Frame width in pixels.
        height: Frame height in pixels.

    Returns:
        Path of the saved cut.

    Raises:
        FileExistsError: If the sequence already has a cut.
        ValueError: If the project folder does not exist, a name or number is not valid, or the script has no scenes.
        OSError: If the cut cannot be written.
    """
    root = Path(project_root)
    if not root.is_dir():
        raise ValueError(f'The project folder {root} does not exist.')
    if not script.scenes:
        raise ValueError('The script has no scenes.')
    try:
        folder = content_dir(root, shot_prim_path('/Sequences', sequence), 'edit')
    except ValueError as err:
        raise ValueError(f'{sequence!r} is not a sequence name. Use letters, digits and _, not starting with a '
                         'digit, for example SQ010.') from err
    known = latest_version(folder, sequence, 'edit', 'cut')
    if known is not None:
        raise FileExistsError(f'{sequence} already has a cut, {known[1].name}. Open that one, or use another name.')
    cut = cut_from_script(script, sequence, fps)
    cut.width, cut.height = width, height
    return save_new_version(cut, folder)


def import_plate(project_root: str | Path, sequence_prim: str, shot_id: str, source: str | Path) -> str:
    """Return the project-relative path of an image to use as a plate, copying it in if it is outside.

    A copy goes to the shot's ``boards`` folder as ``<shot>_boards_<name>_v001.<ext>``. If the shot already has files
    of that name, a number is added to it, so a new plate is never taken for a new version of another one.

    Raises:
        ValueError: If the shot's path or the file's extension is not valid.
        OSError: If the file cannot be read or copied.
    """
    name = _NOT_NAME.sub('-', _VERSION_END.sub('', Path(source).stem)).strip('-_') or 'plate'
    folder = content_dir(project_root, shot_prim_path(sequence_prim, shot_id), 'boards')
    taken = {_VERSION_END.sub('', path.stem) for path in folder.iterdir()} if folder.is_dir() else set()
    names = chain([name], (f'{name}-{number}' for number in count(2)))
    free = next(item for item in names if f'{shot_id}_boards_{item}' not in taken)
    return import_board_image(project_root, sequence_prim, shot_id, source, free)


def next_sequence_name(project_root: str | Path) -> str:
    """Return the next free name in steps of ten: ``SQ010`` in a new project, ``SQ030`` after ``SQ020``."""
    folder = Path(project_root) / 'Sequences'
    names = [path.name for path in folder.iterdir()] if folder.is_dir() else []
    numbers = [int(match[1]) for match in map(_NUMBERED.match, names) if match]
    return f'SQ{(max(numbers, default=0) // 10 + 1) * 10:03d}'


def read_script(path: str | Path) -> Script:
    """Read a script that a cut can be made from.

    Raises:
        ValueError: If it is not a text format this tool reads, or it has no scenes.
        OSError: If the file cannot be read.
    """
    source = Path(path)
    if source.suffix.lower() not in SCRIPT_EXTENSIONS:
        raise ValueError(f'{source.name} cannot be read. Export the script as Fountain or plain text '
                         f'({", ".join(SCRIPT_EXTENSIONS)}).')
    script = load_script(source)
    if not script.scenes:
        raise ValueError(f'{source.name} has no scenes.')
    log.debug(f'Read {len(script.scenes)} scene(s) from {source}')
    return script
