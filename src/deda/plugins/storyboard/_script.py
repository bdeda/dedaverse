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
"""Read a screenplay (Fountain or plain text) into scenes and lines, and make a first rough cut from it.

This step is deterministic and needs no model. The shot breakdown agent works from the :class:`Script` this
produces and refers to scenes and lines by their stable ids (``S03``, ``S03-L004``).

Supported Fountain: title page keys, scene headings (``INT.``, ``EXT.``, ``EST.``, ``INT./EXT.``, ``INT/EXT``,
``I/E`` and forced ``.HEADING``), character cues with dialogue and parentheticals (also forced ``@``),
transitions (``CUT TO:`` and forced ``>``), forced action (``!``), notes ``[[ ]]``, boneyard ``/* */``, sections
``#``, synopses ``=`` and page breaks ``===`` (the last three are skipped). Plain text with no structure
becomes action lines.
"""
from __future__ import annotations

import hashlib
import logging
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

from ._model import Cut, ShotSpec

__all__ = ['Scene', 'Script', 'ScriptLine', 'cut_from_script', 'estimate_duration_frames', 'load_script',
           'parse_script']

log = logging.getLogger(__name__)

#: Speaking speed used for timing estimates, in words per second (about 150 words a minute).
DIALOGUE_WORDS_PER_SECOND = 2.5
#: Reading speed for action lines, in words per second.
ACTION_WORDS_PER_SECOND = 3.0
#: No estimate is shorter than this, in seconds.
MINIMUM_SECONDS = 1.5
#: Silence added after dialogue, in seconds.
DIALOGUE_PAD_SECONDS = 0.5

_HEADING = re.compile(r'^(?:INT\.?/EXT\.?|EXT\.?/INT\.?|INT/EXT|I/E|INT|EXT|EST)[\. ]', re.IGNORECASE)
_SCENE_NUMBER = re.compile(r'\s*#([^#]+)#\s*$')
_TITLE_KEY = re.compile(r'^(title|credit|author|authors|source|draft date|date|contact|copyright|notes)\s*:\s*(.*)$',
                        re.IGNORECASE)
_EXTENSION = re.compile(r'\s*\([^)]*\)\s*$')


@dataclass
class ScriptLine:
    """One line of the script.

    Attributes:
        id: Stable id, e.g. ``S03-L004``.
        kind: ``action``, ``dialogue``, ``parenthetical`` or ``transition``.
        text: The words.
        character: The speaker, for dialogue and parentheticals.
    """

    id: str
    kind: str
    text: str
    character: str = ''


@dataclass
class Scene:
    """A scene: a heading and its lines.

    Attributes:
        id: Stable id, e.g. ``S03``.
        heading: The scene heading as written (empty for text before the first heading).
        number: The scene number written in the script (``#12#``), or empty.
        lines: The scene's lines in order.
    """

    id: str
    heading: str
    number: str = ''
    lines: list[ScriptLine] = field(default_factory=list)


@dataclass
class Script:
    """A parsed screenplay.

    Attributes:
        meta: Title page entries, keys in lower case (``title``, ``author``).
        scenes: Scenes in order.
        digest: SHA-256 of the normalised source text, to notice when the script changed under a cut.
    """

    meta: dict[str, str] = field(default_factory=dict)
    scenes: list[Scene] = field(default_factory=list)
    digest: str = ''

    def find_line(self, line_id: str) -> ScriptLine:
        """Return the line with this id.

        Raises:
            KeyError: If there is no such line.
        """
        for line in self.lines():
            if line.id == line_id:
                return line
        raise KeyError(f'No script line {line_id!r}.')

    def find_scene(self, scene_id: str) -> Scene:
        """Return the scene with this id.

        Raises:
            KeyError: If there is no such scene.
        """
        for scene in self.scenes:
            if scene.id == scene_id:
                return scene
        raise KeyError(f'No script scene {scene_id!r}.')

    def lines(self) -> Iterator[ScriptLine]:
        """Iterate over every line of every scene."""
        for scene in self.scenes:
            yield from scene.lines


def cut_from_script(script: Script, sequence: str, fps: float = 24.0, first_shot: int = 10, step: int = 10) -> Cut:
    """Make a rough first cut with one shot per scene, timed by :func:`estimate_duration_frames`.

    Shots are named ``SH0010``, ``SH0020`` ... in steps of ``step`` to leave room for inserts. This is only a
    starting point; the breakdown agent or you will split scenes into real shots.

    Args:
        script: The parsed script.
        sequence: Sequence name for the cut, e.g. ``SQ010``.
        fps: Frame rate of the cut.
        first_shot: Number of the first shot.
        step: Difference between shot numbers.

    Raises:
        ValueError: If ``step`` or ``first_shot`` is below 1.
    """
    if step < 1 or first_shot < 1:
        raise ValueError('first_shot and step must be at least 1.')
    cut = Cut(sequence=sequence, fps=fps, script_digest=script.digest)
    for position, scene in enumerate(script.scenes):
        cut.shots.append(ShotSpec(
            id=f'SH{first_shot + position * step:04d}', duration=estimate_duration_frames(scene.lines, fps),
            script_scene=scene.id, script_lines=[line.id for line in scene.lines],
            description=scene.heading))
    return cut


def estimate_duration_frames(lines: list[ScriptLine], fps: float) -> int:
    """Estimate how long lines take to play, in frames (at least :data:`MINIMUM_SECONDS`).

    Dialogue is spoken at :data:`DIALOGUE_WORDS_PER_SECOND` and action read at :data:`ACTION_WORDS_PER_SECOND`.
    Parentheticals and transitions take no time of their own.

    Raises:
        ValueError: If ``fps`` is not positive.
    """
    if fps <= 0:
        raise ValueError(f'fps must be positive, got {fps!r}.')
    seconds = 0.0
    for line in lines:
        words = len(line.text.split())
        if line.kind == 'dialogue':
            seconds += words / DIALOGUE_WORDS_PER_SECOND + DIALOGUE_PAD_SECONDS
        elif line.kind == 'action':
            seconds += words / ACTION_WORDS_PER_SECOND
    return max(1, round(max(seconds, MINIMUM_SECONDS) * fps))


def load_script(path: str | Path) -> Script:
    """Read and parse a script file (UTF-8; undecodable bytes are replaced).

    Raises:
        FileNotFoundError: If the file does not exist.
    """
    return parse_script(Path(path).read_text(encoding='utf-8', errors='replace'))


def parse_script(text: str) -> Script:
    """Parse Fountain or plain text into a :class:`Script`."""
    normal = text.replace('\r\n', '\n').replace('\r', '\n')
    digest = hashlib.sha256(normal.encode('utf-8')).hexdigest()
    cleaned = re.sub(r'\[\[.*?\]\]', '', re.sub(r'/\*.*?\*/', '', normal, flags=re.DOTALL), flags=re.DOTALL)
    lines = cleaned.split('\n')
    meta, lines = _title_page(lines)
    script = Script(meta=meta, digest=digest)
    for block in _blocks(lines):
        _add_block(script, block)
    return script


def _add_block(script: Script, block: list[str]) -> None:
    first = block[0].strip()
    if re.fullmatch(r'={3,}', first) or first.startswith('#') or (first.startswith('=') and not first.startswith('==')):
        return
    heading = _heading(first)
    if heading is not None:
        scene = _new_scene(script, heading[0], heading[1])
        for text in block[1:]:
            _add_line(scene, 'action', text.strip())
        return
    scene = script.scenes[-1] if script.scenes else _new_scene(script, '', '')
    if first.startswith('!'):
        _add_line(scene, 'action', ' '.join(part.strip().lstrip('!') for part in block))
    elif len(block) == 1 and _is_transition(first):
        _add_line(scene, 'transition', first.lstrip('>').strip())
    elif len(block) > 1 and _is_cue(first):
        _add_dialogue(scene, first, block[1:])
    else:
        _add_line(scene, 'action', ' '.join(part.strip() for part in block))


def _add_dialogue(scene: Scene, cue: str, rest: list[str]) -> None:
    character = _EXTENSION.sub('', cue.lstrip('@').rstrip('^').strip()).strip()
    spoken: list[str] = []
    for text in rest:
        text = text.strip()
        if text.startswith('(') and text.endswith(')'):
            if spoken:
                _add_line(scene, 'dialogue', ' '.join(spoken), character)
                spoken = []
            _add_line(scene, 'parenthetical', text, character)
        else:
            spoken.append(text)
    if spoken:
        _add_line(scene, 'dialogue', ' '.join(spoken), character)


def _add_line(scene: Scene, kind: str, text: str, character: str = '') -> None:
    if text:
        scene.lines.append(ScriptLine(id=f'{scene.id}-L{len(scene.lines) + 1:03d}', kind=kind, text=text,
                                      character=character))


def _blocks(lines: list[str]) -> list[list[str]]:
    blocks: list[list[str]] = []
    current: list[str] = []
    for line in lines:
        if line.strip():
            current.append(line)
        elif current:
            blocks.append(current)
            current = []
    if current:
        blocks.append(current)
    return blocks


def _heading(first: str) -> tuple[str, str] | None:
    """Return ``(heading, scene number)`` if the line is a scene heading, else ``None``."""
    if first.startswith('.') and not first.startswith('..'):
        text = first[1:].strip()
    elif _HEADING.match(first):
        text = first
    else:
        return None
    number = ''
    found = _SCENE_NUMBER.search(text)
    if found:
        number, text = found.group(1).strip(), text[:found.start()].strip()
    return (text, number) if text else None


def _is_cue(line: str) -> bool:
    if line.startswith('@'):
        return len(line) > 1
    name = _EXTENSION.sub('', line.rstrip('^')).strip()
    return bool(name) and name == name.upper() and any(char.isalpha() for char in name)


def _is_transition(line: str) -> bool:
    return (line.startswith('>') and not line.endswith('<')) or (line == line.upper() and line.endswith('TO:'))


def _new_scene(script: Script, heading: str, number: str) -> Scene:
    scene = Scene(id=f'S{len(script.scenes) + 1:02d}', heading=heading, number=number)
    script.scenes.append(scene)
    return scene


def _title_page(lines: list[str]) -> tuple[dict[str, str], list[str]]:
    """Split off a title page (``Key: value`` lines at the top) and return it with the remaining lines."""
    start = next((index for index, line in enumerate(lines) if line.strip()), len(lines))
    if start >= len(lines) or not _TITLE_KEY.match(lines[start].strip()):
        return {}, lines
    meta: dict[str, str] = {}
    key = ''
    index = start
    while index < len(lines) and lines[index].strip():
        line = lines[index]
        # The first line was already recognised as a key (even if indented); later indented lines continue it.
        found = _TITLE_KEY.match(line.strip()) if (not line[:1].isspace() or not key) else None
        if found:
            key = found.group(1).lower()
            meta[key] = found.group(2).strip()
        else:
            meta[key] = f'{meta[key]}\n{line.strip()}'.strip()
        index += 1
    return meta, lines[index:]
