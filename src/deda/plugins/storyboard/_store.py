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
"""Reading and writing cuts, and the project folder layout for shot media.

Cuts are stored as JSON next to the other shot and sequence elements::

    {project_root}/Sequences/SQ010/edit/SQ010_edit_cut_v012.json

Content folders mirror USD prim paths exactly as ``docs/ASSET_METADATA_DESIGN.md`` describes (this module
applies the same rule without importing the USD-based project classes, so it stays light and testable).
Versions are never overwritten: :func:`save_new_version` always writes the next number.
"""
from __future__ import annotations

import json
import logging
import os
import re
import uuid
from pathlib import Path

from ._model import Cut, CutFormatError

__all__ = ['ELEMENT_FOLDERS', 'content_dir', 'cut_from_json', 'cut_to_json', 'latest_version', 'list_versions',
           'load_cut', 'locate_cut', 'relative_media_path', 'resolve_media_path', 'save_cut', 'save_new_version',
           'shot_prim_path', 'versioned_name']

log = logging.getLogger(__name__)

#: Element folders inside a shot or sequence content directory used by this tool.
ELEMENT_FOLDERS = ('boards', 'previz', 'final', 'edit', 'review', 'audio')

_NAME = re.compile(r'^[A-Za-z0-9][A-Za-z0-9_-]*$')
_PRIM_NAME = re.compile(r'^[A-Za-z_][A-Za-z0-9_]*$')
_EXTENSION = re.compile(r'^[a-z0-9]+$')


def content_dir(project_root: str | Path, prim_path: str, element: str | None = None) -> Path:
    """Return the content directory for a prim path, optionally an element folder inside it.

    ``/Sequences/SQ010/SH0040`` with ``boards`` gives ``{project_root}/Sequences/SQ010/SH0040/boards``.

    Raises:
        ValueError: If the prim path is not an absolute path of valid prim names, or the element is unknown.
    """
    segments = _prim_segments(prim_path)
    path = Path(project_root).joinpath(*segments)
    if element is not None:
        if element not in ELEMENT_FOLDERS:
            raise ValueError(f'Unknown element folder {element!r}; use one of {ELEMENT_FOLDERS}.')
        path = path / element
    return path


def cut_from_json(text: str) -> Cut:
    """Parse the JSON text of a cut.

    Raises:
        CutFormatError: If the text is not valid JSON or not a valid cut.
    """
    try:
        data = json.loads(text)
    except json.JSONDecodeError as err:
        raise CutFormatError(f'Cut file is not valid JSON: {err}') from err
    return Cut.from_dict(data)


def cut_to_json(cut: Cut) -> str:
    """Return the cut as stable, human-diffable JSON text (sorted keys, 2 space indent, trailing newline)."""
    return _dump(cut.to_dict())


def latest_version(directory: str | Path, entity: str, element: str, descriptor: str,
                   ext: str = 'json') -> tuple[int, Path] | None:
    """Return ``(version, path)`` of the highest existing version, or ``None`` if there is none."""
    versions = list_versions(directory, entity, element, descriptor, ext)
    return versions[-1] if versions else None


def list_versions(directory: str | Path, entity: str, element: str, descriptor: str,
                  ext: str = 'json') -> list[tuple[int, Path]]:
    """Return ``(version, path)`` for every ``<entity>_<element>_<descriptor>_v###.<ext>`` in a directory, oldest first.

    A missing directory gives an empty list.
    """
    versioned_name(entity, element, descriptor, 1, ext)  # validates the parts
    folder = Path(directory)
    if not folder.is_dir():
        return []
    pattern = re.compile(rf'^{re.escape(f"{entity}_{element}_{descriptor}_v")}(\d{{3,}})\.{re.escape(ext)}$')
    found = []
    for path in folder.iterdir():
        match = pattern.match(path.name)
        if match and path.is_file():
            found.append((int(match.group(1)), path))
    return sorted(found)


def load_cut(path: str | Path) -> Cut:
    """Read a cut file.

    Raises:
        FileNotFoundError: If the file does not exist.
        CutFormatError: If the file is not a valid cut.
    """
    return cut_from_json(Path(path).read_text(encoding='utf-8'))


def locate_cut(path: str | Path, project_root: str | Path | None = None) -> tuple[Path, str]:
    """Return the project root and the sequence prim path for a cut file in its ``edit`` folder.

    Args:
        path: ``{project_root}/Sequences/SQ010/edit/<file>.json``.
        project_root: The root, if known. Otherwise it is the folder that holds ``Sequences``.

    Raises:
        ValueError: If the file is not in a sequence's ``edit`` folder inside the project.
    """
    cut_path = Path(path).resolve()
    folder = cut_path.parent
    if folder.name != 'edit':
        raise ValueError(f'{cut_path.name} is not in a sequence\'s "edit" folder.')
    if project_root is None:
        root = next((parent.parent for parent in folder.parents if parent.name == 'Sequences'), None)
        if root is None:
            raise ValueError(f'No "Sequences" folder above {cut_path}.')
    else:
        root = Path(project_root).resolve()
    prim_path = '/' + relative_media_path(root, folder.parent)
    _prim_segments(prim_path)
    return root, prim_path


def relative_media_path(project_root: str | Path, file: str | Path) -> str:
    """Return a file's path relative to the project root, with forward slashes, as stored in a cut.

    Raises:
        ValueError: If the file is outside the project root.
    """
    root = Path(project_root).resolve()
    try:
        return Path(file).resolve().relative_to(root).as_posix()
    except ValueError as err:
        raise ValueError(f'{file} is outside the project root {root}.') from err


def resolve_media_path(project_root: str | Path, relative: str) -> Path:
    """Return the absolute path for a media path stored in a cut.

    Raises:
        ValueError: If the path is empty, absolute, contains ``..`` or a backslash, or (through a link) leads
            outside the project root.
    """
    parts = relative.split('/')
    if (not relative or relative.startswith(('/', '\\')) or '\\' in relative or '..' in parts
            or ':' in parts[0]):
        raise ValueError(f'Media path {relative!r} must be relative and stay inside the project.')
    root = Path(project_root).resolve()
    resolved = (root / relative).resolve()
    if root != resolved and root not in resolved.parents:
        raise ValueError(f'Media path {relative!r} leads outside the project root.')
    return resolved


def save_cut(cut: Cut, path: str | Path) -> Path:
    """Write a cut to ``path``, replacing any file there, without ever leaving a half-written file.

    The text is staged in a uniquely named temporary file in the same folder and then swapped in, so two
    writers never share a temporary file. This is for working copies and autosave. Use
    :func:`save_new_version` to publish a numbered version.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = _stage(target, cut_to_json(cut))
    try:
        os.replace(temporary, target)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise
    return target


def save_new_version(cut: Cut, directory: str | Path, descriptor: str = 'cut', element: str = 'edit',
                     ext: str = 'json') -> Path:
    """Write the cut as the next numbered version and set ``cut.version`` to it. Never overwrites a file.

    The complete file is staged first and then published under its final name in one step that fails if the
    name exists (a hard link). On a filesystem without hard links it falls back to an exclusive create and
    write. ``cut.version`` changes only after the file has been published.

    Returns:
        The path written, e.g. ``SQ010_edit_cut_v013.json``.

    Raises:
        FileExistsError: If another writer created that version first. The cut is left unchanged.
    """
    latest = latest_version(directory, cut.sequence, element, descriptor, ext)
    version = (latest[0] + 1) if latest else 1
    data = cut.to_dict()
    data['version'] = version
    text = _dump(data)
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / versioned_name(cut.sequence, element, descriptor, version, ext)
    temporary = _stage(path, text)
    try:
        try:
            os.link(temporary, path)
        except FileExistsError:
            raise
        except OSError:
            with open(path, 'x', encoding='utf-8') as handle:
                handle.write(text)
    finally:
        temporary.unlink(missing_ok=True)
    cut.version = version
    log.info(f'Saved cut {path}')
    return path


def shot_prim_path(sequence_prim_path: str, shot_name: str) -> str:
    """Return the prim path of a shot, e.g. ``/Sequences/SQ010`` and ``SH0040`` give ``/Sequences/SQ010/SH0040``.

    Raises:
        ValueError: If either part is not valid.
    """
    segments = _prim_segments(sequence_prim_path)
    if not _PRIM_NAME.match(shot_name):
        raise ValueError(f'{shot_name!r} is not a valid prim name.')
    return '/' + '/'.join(segments + [shot_name])


def versioned_name(entity: str, element: str, descriptor: str, version: int, ext: str = 'json') -> str:
    """Return ``<entity>_<element>_<descriptor>_v###.<ext>``, the project's file naming convention.

    Raises:
        ValueError: If a part contains characters outside letters, digits, ``_`` and ``-``, or the version
            is below 1.
    """
    for label, value in (('entity', entity), ('element', element), ('descriptor', descriptor)):
        if not _NAME.match(value):
            raise ValueError(f'Invalid {label} {value!r} for a file name.')
    if not _EXTENSION.match(ext):
        raise ValueError(f'Invalid extension {ext!r}.')
    if not isinstance(version, int) or version < 1:
        raise ValueError(f'Version must be 1 or more, got {version!r}.')
    return f'{entity}_{element}_{descriptor}_v{version:03d}.{ext}'


def _dump(data: dict) -> str:
    return json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + '\n'


def _prim_segments(prim_path: str) -> list[str]:
    if not prim_path.startswith('/') or prim_path == '/':
        raise ValueError(f'{prim_path!r} must be an absolute prim path such as /Sequences/SQ010.')
    segments = prim_path[1:].split('/')
    for segment in segments:
        if not _PRIM_NAME.match(segment):
            raise ValueError(f'{segment!r} in {prim_path!r} is not a valid prim name.')
    return segments


def _stage(target: Path, text: str) -> Path:
    """Write ``text`` to a new, uniquely named file next to ``target`` and return its path.

    The file is created exclusively and removed again if writing fails.
    """
    temporary = target.with_name(f'.{target.name}.{uuid.uuid4().hex}.tmp')
    try:
        with open(temporary, 'x', encoding='utf-8') as handle:
            handle.write(text)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise
    return temporary
