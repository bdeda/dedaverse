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
"""Scratch audio for a cut: clip edits, mixing and waveforms. No Qt.

A **sound** is a decoded file: an ``int16`` array of shape ``(samples, 2)`` at :data:`SAMPLE_RATE`. ``_sound_library``
decodes them. The mix is worked out from the cut for any range of samples, so it is always in step with the picture.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import Path

import numpy as np

from ._model import AUDIO_KINDS, AudioClip, Cut, new_id
from ._store import content_dir, list_versions, relative_media_path, versioned_name
from ._timeline import shot_ranges

__all__ = ['AUDIO_EXTENSIONS', 'CHANNELS', 'ENVELOPE_STEP', 'SAMPLE_RATE', 'add_audio_clip', 'envelope',
           'follow_shots', 'get_audio_clip', 'import_sound', 'mix_audio', 'move_audio_clip', 'remove_audio_clip',
           'sound_frames', 'trim_audio_clip', 'update_audio_clip']

SAMPLE_RATE = 48000
CHANNELS = 2
#: Samples per value of :func:`envelope` (10 ms).
ENVELOPE_STEP = SAMPLE_RATE // 100
AUDIO_EXTENSIONS = ('.wav', '.mp3', '.flac', '.ogg', '.m4a', '.aac', '.aif', '.aiff')

_NOT_NAME = re.compile(r'[^A-Za-z0-9_-]+')


def add_audio_clip(cut: Cut, file: str, start: int, duration: int, kind: str = 'dialogue') -> AudioClip:
    """Add a clip to the cut and return it.

    Raises:
        ValueError: If a value is not valid.
    """
    clip = AudioClip(id=new_id('audio'), file=file, start=start, duration=duration, kind=kind)
    cut.audio.append(clip)
    return clip


def envelope(sound: np.ndarray) -> np.ndarray:
    """Return the loudest level (0 to 1) of every :data:`ENVELOPE_STEP` samples, for drawing a waveform."""
    if len(sound) == 0:
        return np.zeros(0, dtype=np.float32)
    level = np.abs(sound.astype(np.int32)).max(axis=1)
    return np.maximum.reduceat(level, np.arange(0, len(level), ENVELOPE_STEP)).astype(np.float32) / 32768.0


def follow_shots(before: Cut, after: Cut) -> None:
    """Move dialogue and effects in ``after`` so they stay with the shot they started in.

    Music keeps its place on the timeline. A clip whose shot is gone, or that starts past the last shot, is not moved.

    Args:
        before: The cut before its shots were edited.
        after: The edited cut, changed in place.
    """
    old = shot_ranges(before)
    new = {covered.shot.id: covered for covered in shot_ranges(after)}
    starts = {clip.id: clip.start for clip in before.audio}
    for clip in after.audio:
        start = starts.get(clip.id)
        if clip.kind == 'music' or start is None:
            continue
        home = next((covered for covered in old if covered.start <= start < covered.end), None)
        if home is not None and home.shot.id in new:
            clip.start = start - home.start + new[home.shot.id].start


def get_audio_clip(cut: Cut, clip_id: str) -> AudioClip:
    """Return a clip by id.

    Raises:
        KeyError: If there is no such clip.
    """
    for clip in cut.audio:
        if clip.id == clip_id:
            return clip
    raise KeyError(f'No audio clip {clip_id!r} in cut {cut.sequence}.')


def import_sound(project_root: str | Path, sequence_prim: str, source: str | Path) -> str:
    """Return the project-relative path of a sound file, copying it into the project if it is outside.

    A file already inside the project is used where it is. Any other is copied to the sequence's ``audio`` folder as
    ``<sequence>_audio_<name>_v###.<ext>``.

    Raises:
        ValueError: If the file type is not supported.
        OSError: If the file cannot be read or copied.
    """
    path = Path(source)
    if path.suffix.lower() not in AUDIO_EXTENSIONS:
        raise ValueError(f'{path.name} is not a supported sound file ({", ".join(AUDIO_EXTENSIONS)}).')
    try:
        return relative_media_path(project_root, path)
    except ValueError:
        pass
    folder = content_dir(project_root, sequence_prim, 'audio')
    sequence, ext = sequence_prim.rpartition('/')[2], path.suffix[1:].lower()
    descriptor = _NOT_NAME.sub('-', path.stem).strip('-_') or 'sound'
    taken = list_versions(folder, sequence, 'audio', descriptor, ext)
    target = folder / versioned_name(sequence, 'audio', descriptor, taken[-1][0] + 1 if taken else 1, ext)
    data = path.read_bytes()
    folder.mkdir(parents=True, exist_ok=True)
    with open(target, 'xb') as handle:
        handle.write(data)
    return relative_media_path(project_root, target)


def mix_audio(cut: Cut, sounds: Mapping[str, np.ndarray], start: int, count: int) -> np.ndarray:
    """Mix every clip that plays in a range of samples.

    Args:
        cut: The cut.
        sounds: Decoded sounds by file. Clips whose sound is not there yet are silent.
        start: First sample, counted from the start of the cut.
        count: Number of samples.

    Returns:
        ``int16`` array of shape ``(count, 2)``. Levels that are too loud are clipped, not wrapped.
    """
    total = np.zeros((count, CHANNELS), dtype=np.float32)
    for clip in cut.audio:
        sound = sounds.get(clip.file)
        if sound is None:
            continue
        clip_start, clip_end = _samples(clip.start, cut.fps), _samples(clip.end, cut.fps)
        shift = _samples(clip.in_offset, cut.fps) - clip_start
        first = max(start, clip_start, -shift)
        last = min(start + count, clip_end, len(sound) - shift)
        if first < last:
            gain = 10.0 ** (clip.gain_db / 20.0)
            total[first - start:last - start] += sound[first + shift:last + shift] * np.float32(gain)
    return np.clip(np.rint(total), -32768, 32767).astype(np.int16)


def move_audio_clip(cut: Cut, clip_id: str, start: int) -> None:
    """Move a clip on the timeline, stopping at the start of the cut.

    Raises:
        KeyError: If the clip does not exist.
    """
    get_audio_clip(cut, clip_id).start = max(0, start)


def remove_audio_clip(cut: Cut, clip_id: str) -> None:
    """Remove a clip from the cut. The sound file is not touched.

    Raises:
        KeyError: If the clip does not exist.
    """
    cut.audio.remove(get_audio_clip(cut, clip_id))


def sound_frames(sound: np.ndarray, fps: float) -> int:
    """Return how many frames a sound covers, at least 1."""
    return max(1, int(np.ceil(len(sound) / SAMPLE_RATE * fps - 1e-6)))


def trim_audio_clip(cut: Cut, clip_id: str, *, head: int = 0, tail: int = 0, source_frames: int | None = None) -> None:
    """Move the start or end of a clip while its sound stays where it is on the timeline.

    Trims that go too far stop at one frame, at the start of the file or cut, or at the end of the file.

    Args:
        cut: The cut to change.
        clip_id: The clip.
        head: Frames to take off the start (negative to extend it).
        tail: Frames to add to the end (negative to shorten it).
        source_frames: Length of the sound file, if known.

    Raises:
        KeyError: If the clip does not exist.
    """
    clip = get_audio_clip(cut, clip_id)
    head = min(max(head, -clip.in_offset, -clip.start), clip.duration - 1)
    clip.start += head
    clip.in_offset += head
    clip.duration = max(1, clip.duration - head + tail)
    if source_frames is not None:
        clip.duration = max(1, min(clip.duration, source_frames - clip.in_offset))


def update_audio_clip(cut: Cut, clip_id: str, *, gain_db: float | None = None, kind: str | None = None) -> None:
    """Change a clip's level or kind.

    Raises:
        KeyError: If the clip does not exist.
        ValueError: If ``kind`` is not one of the audio kinds.
    """
    clip = get_audio_clip(cut, clip_id)
    if kind is not None and kind not in AUDIO_KINDS:
        raise ValueError(f'Audio kind must be one of {AUDIO_KINDS}, got {kind!r}.')
    cut.audio[cut.audio.index(clip)] = replace(clip, gain_db=clip.gain_db if gain_db is None else float(gain_db),
                                               kind=kind or clip.kind)


def _samples(frame: int, fps: float) -> int:
    return round(frame * SAMPLE_RATE / fps)
