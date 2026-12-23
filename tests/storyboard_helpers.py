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
"""Builders shared by the storyboard tests."""
import wave

import numpy as np

from deda.plugins.storyboard import Cut, Plate, ShotSpec, StageTake, Transition


def make_cut(durations=(48, 72, 24), transitions=None) -> Cut:
    """A cut of shots SH0010, SH0020 ... with one plate each at frame 0."""
    cut = Cut(sequence='SQ010', fps=24)
    for position, duration in enumerate(durations):
        shot_id = f'SH{(position + 1) * 10:04d}'
        shot = ShotSpec(id=shot_id, duration=duration)
        shot.plates.append(Plate(id=f'p{position}', file=f'Sequences/SQ010/{shot_id}/boards/{shot_id}_boards_a_v001.png'))
        cut.shots.append(shot)
    for index, transition in (transitions or {}).items():
        cut.shots[index].transition_in = transition
    return cut


def make_take(take_id='t1', stage='final', status='candidate', **kwargs) -> StageTake:
    return StageTake(id=take_id, stage=stage, file=f'Sequences/SQ010/SH0010/{stage}/{take_id}.mp4', status=status, **kwargs)


def dissolve(frames: int) -> Transition:
    return Transition(kind='dissolve', frames=frames)


def make_wav(path, seconds=1.0, level=8000, rate=48000):
    """Write a stereo WAV of constant level, so a mix can be checked by value."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(np.full((int(seconds * rate), 2), level, dtype='<i2').tobytes())
    return path
