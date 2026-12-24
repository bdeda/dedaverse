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
"""Tests for deda.plugins.storyboard._audio and _timeline_edit."""
import numpy as np
import pytest

from deda.plugins.storyboard import (SAMPLE_RATE, AudioClip, Plate, add_audio_clip, drag_item, envelope,
                                     find_item, follow_shots, free_shot_id, get_audio_clip, hit_item, import_sound,
                                     mix_audio, move_audio_clip, record_inputs, remove_audio_clip,
                                     set_shot_duration, snap_delta, sound_frames, timeline_items, trim_audio_clip,
                                     update_audio_clip)
from storyboard_helpers import dissolve, make_cut, make_take

FRAME = SAMPLE_RATE // 24


def level(value, frames):
    return np.full((frames * FRAME, 2), value, dtype=np.int16)


def cut_with(*clips):
    cut = make_cut()
    cut.audio = [AudioClip(**{'id': f'a{index}', 'file': 'a.wav', **clip}) for index, clip in enumerate(clips)]
    return cut


class TestMix:
    def test_places_a_clip_on_its_frames(self):
        cut = cut_with({'start': 2, 'duration': 3})
        mix = mix_audio(cut, {'a.wav': level(100, 10)}, 0, 8 * FRAME)
        assert mix.shape == (8 * FRAME, 2) and mix.dtype == np.int16
        assert not mix[:2 * FRAME].any() and (mix[2 * FRAME:5 * FRAME] == 100).all() and not mix[5 * FRAME:].any()

    def test_any_split_gives_the_same_samples(self):
        cut = cut_with({'start': 1, 'duration': 4, 'in_offset': 2}, {'start': 3, 'duration': 9, 'file': 'b.wav'})
        ramp = np.repeat(np.arange(10 * FRAME, dtype=np.int16)[:, None], 2, axis=1)
        sounds = {'a.wav': ramp, 'b.wav': level(50, 10)}
        whole = mix_audio(cut, sounds, 0, 12 * FRAME)
        pieces = [mix_audio(cut, sounds, start, 777) for start in range(0, 12 * FRAME, 777)]
        assert np.array_equal(np.concatenate(pieces)[:len(whole)], whole)
        assert whole[FRAME, 0] == ramp[2 * FRAME, 0]

    def test_adds_applies_gain_and_clips(self):
        cut = cut_with({'start': 0, 'duration': 1}, {'start': 0, 'duration': 1, 'gain_db': -20.0})
        assert mix_audio(cut, {'a.wav': level(1000, 1)}, 0, 1)[0, 0] == 1100
        assert mix_audio(cut, {'a.wav': level(32000, 1)}, 0, 1)[0, 0] == 32767

    def test_missing_and_short_sounds_are_silent(self):
        cut = cut_with({'start': 0, 'duration': 5}, {'start': 0, 'duration': 5, 'file': 'none.wav'})
        mix = mix_audio(cut, {'a.wav': level(9, 2)}, 0, 5 * FRAME)
        assert (mix[:2 * FRAME] == 9).all() and not mix[2 * FRAME:].any()

    def test_envelope_and_length(self):
        sound = level(0, 2)
        sound[600] = -32768
        assert envelope(sound)[1] == 1.0 and envelope(sound).sum() == 1.0 and len(envelope(sound[:0])) == 0
        assert sound_frames(sound, 24) == 2 and sound_frames(sound[:-5], 24) == 2 and sound_frames(sound[:0], 24) == 1


class TestClipEdits:
    def test_add_find_move_update_remove(self):
        cut = make_cut()
        clip = add_audio_clip(cut, 'a.wav', 5, 10, 'effects')
        assert get_audio_clip(cut, clip.id) is clip
        move_audio_clip(cut, clip.id, -4)
        assert clip.start == 0
        update_audio_clip(cut, clip.id, gain_db=-6)
        update_audio_clip(cut, clip.id, kind='music')
        assert (cut.audio[0].gain_db, cut.audio[0].kind) == (-6.0, 'music')
        with pytest.raises(ValueError):
            update_audio_clip(cut, clip.id, kind='speech')
        remove_audio_clip(cut, clip.id)
        with pytest.raises(KeyError):
            remove_audio_clip(cut, clip.id)

    @pytest.mark.parametrize('trim, source, expected', [
        ({'head': 3}, None, (13, 5, 7)), ({'head': -1}, None, (9, 1, 11)), ({'head': -9}, None, (8, 0, 12)),
        ({'head': 99}, None, (19, 11, 1)), ({'tail': -4}, None, (10, 2, 6)), ({'tail': -99}, None, (10, 2, 1)),
        ({'tail': 5}, None, (10, 2, 15)), ({'tail': 5}, 14, (10, 2, 12))])
    def test_trim(self, trim, source, expected):
        cut = cut_with({'start': 10, 'duration': 10, 'in_offset': 2})
        trim_audio_clip(cut, 'a0', source_frames=source, **trim)
        clip = cut.audio[0]
        assert (clip.start, clip.in_offset, clip.duration) == expected

    def test_clips_follow_the_shot_they_started_in(self):
        cut = cut_with({'start': 50, 'duration': 5}, {'start': 50, 'duration': 5, 'kind': 'music'},
                       {'start': 500, 'duration': 5}, {'start': 10, 'duration': 90, 'kind': 'effects'})
        after = cut.copy()
        set_shot_duration(after, 'SH0010', 58)
        added = add_audio_clip(after, 'n.wav', 1, 1)
        follow_shots(cut, after)
        assert [clip.start for clip in after.audio] == [60, 50, 500, 10, 1] and added.start == 1
        del after.shots[1]
        follow_shots(cut, after)
        assert after.audio[0].start == 60


class TestImportSound:
    def test_uses_project_files_and_copies_others(self, tmp_path):
        root = tmp_path / 'project'
        inside = root / 'Audio' / 'x.wav'
        inside.parent.mkdir(parents=True)
        inside.write_bytes(b'1')
        assert import_sound(root, '/Sequences/SQ010', inside) == 'Audio/x.wav'
        outside = tmp_path / 'My take (2).WAV'
        outside.write_bytes(b'2')
        names = [import_sound(root, '/Sequences/SQ010', outside) for _ in range(2)]
        assert names == [f'Sequences/SQ010/audio/SQ010_audio_My-take-2_v00{number}.wav' for number in (1, 2)]
        assert (root / names[1]).read_bytes() == b'2'
        with pytest.raises(ValueError):
            import_sound(root, '/Sequences/SQ010', tmp_path / 'a.txt')
        with pytest.raises(OSError):
            import_sound(root, '/Sequences/SQ010', tmp_path / 'none.wav')


def full_cut():
    """Three shots (48, 72, 24); the second has two plates, a blockout and takes; one dialogue clip."""
    cut = cut_with({'start': 60, 'duration': 20})
    shot = cut.shots[1]
    shot.plates.append(Plate(id='q', file='q_v001.png', start=30))
    shot.blockout = make_take('b', 'blockout')
    record_inputs(shot, shot.blockout)
    shot.takes = [make_take('t1'), make_take('t2')]
    shot.transition_in = dissolve(12)
    return cut


class TestTimelineItems:
    def test_lists_everything(self):
        cut = full_cut()
        items = timeline_items(cut)
        assert [(item.id, item.start, item.end) for item in items if item.kind == 'plate'] == [
            ('p0', 0, 48), ('p1', 48, 78), ('q', 78, 120), ('p2', 120, 144)]
        assert find_item(items, 'shot', 'SH0020').label == 'SH0020  dissolve 12'
        assert find_item(items, 'take', 't2').label == '2 not picked' and not find_item(items, 'take', 'b').stale
        assert find_item(items, 'audio', 'a0').lane == 'dialogue' and find_item(items, 'audio', 'x') is None
        cut.shots[1].takes[0].status = 'picked'
        set_shot_duration(cut, 'SH0020', 80)
        items = timeline_items(cut)
        assert find_item(items, 'take', 't1').label == 'v001 picked' and find_item(items, 'take', 'b').stale

    @pytest.mark.parametrize('lane, frame, expected', [
        ('shots', 47, ('SH0010', 'right')), ('shots', 49, ('SH0010', 'right')), ('shots', 60, ('SH0020', 'body')),
        ('shots', 143, ('SH0030', 'right')), ('shots', 200, None), ('plates', 77, ('q', 'left')),
        ('plates', 48, ('p1', 'body')), ('plates', 100, ('q', 'body')), ('dialogue', 59, ('a0', 'left')),
        ('dialogue', 81, ('a0', 'right')), ('dialogue', 70, ('a0', 'body')), ('dialogue', 20, None),
        ('final', 60, ('t2', 'body'))])
    def test_hit(self, lane, frame, expected):
        hit = hit_item(timeline_items(full_cut()), lane, frame, 2)
        assert (hit and (hit[0].id, hit[1])) == expected


class TestDrag:
    def drag(self, cut, kind, item_id, part, delta, **kwargs):
        return drag_item(cut, find_item(timeline_items(cut), kind, item_id), part, delta, **kwargs)

    def test_changing_a_length_ripples_and_carries_the_sound(self):
        cut = full_cut()
        after = self.drag(cut, 'shot', 'SH0010', 'right', 10)
        assert [shot.duration for shot in after.shots] == [58, 72, 24] and after.audio[0].start == 70
        assert self.drag(cut, 'shot', 'SH0010', 'right', 10, follow=False).audio[0].start == 60
        assert self.drag(cut, 'shot', 'SH0030', 'right', -999).shots[2].duration == 1
        assert cut.shots[0].duration == 48

    def test_rolling_keeps_the_total(self):
        cut = full_cut()
        assert [shot.duration for shot in self.drag(cut, 'shot', 'SH0010', 'right', 10, roll=True).shots] == [58, 62, 24]
        assert [shot.duration for shot in self.drag(cut, 'shot', 'SH0010', 'right', 999, roll=True).shots] == [119, 1, 24]
        assert [shot.duration for shot in self.drag(cut, 'shot', 'SH0010', 'right', -99, roll=True).shots] == [1, 119, 24]
        assert self.drag(cut, 'shot', 'SH0030', 'right', 5, roll=True).shots[2].duration == 29

    def test_reordering(self):
        cut = full_cut()
        assert [shot.id for shot in self.drag(cut, 'shot', 'SH0010', 'body', 70).shots] == ['SH0020', 'SH0010', 'SH0030']
        assert [shot.id for shot in self.drag(cut, 'shot', 'SH0030', 'body', -999).shots] == ['SH0030', 'SH0010', 'SH0020']
        assert [shot.id for shot in self.drag(cut, 'shot', 'SH0010', 'body', 5).shots] == ['SH0010', 'SH0020', 'SH0030']
        assert self.drag(cut, 'shot', 'SH0010', 'body', 70).audio[0].start == 12

    def test_plates_stay_between_their_neighbours(self):
        cut = full_cut()
        starts = [self.drag(cut, 'plate', 'q', 'left', delta).shots[1].plates[1].start for delta in (5, -99, 99)]
        assert starts == [35, 1, 71]
        assert self.drag(cut, 'plate', 'q', 'body', 5).to_dict() == cut.to_dict()

    def test_first_plate_can_start_later(self):
        assert self.drag(full_cut(), 'plate', 'p0', 'left', 4).shots[0].plates[0].start == 4

    def test_sound(self):
        cut = full_cut()
        assert self.drag(cut, 'audio', 'a0', 'body', -5).audio[0].start == 55
        assert self.drag(cut, 'audio', 'a0', 'left', 5).audio[0].in_offset == 5
        assert self.drag(cut, 'audio', 'a0', 'right', 50, source_frames={'a.wav': 30}).audio[0].duration == 30

    def test_takes_and_no_movement_change_nothing(self):
        cut = full_cut()
        assert self.drag(cut, 'take', 'b', 'body', 9).to_dict() == cut.to_dict()
        assert self.drag(cut, 'shot', 'SH0010', 'right', 0).to_dict() == cut.to_dict()

    def test_snapping(self):
        cut = full_cut()
        items = timeline_items(cut)
        sound, plate, shot = (find_item(items, *key) for key in (('audio', 'a0'), ('plate', 'q'), ('shot', 'SH0010')))
        assert snap_delta(cut, sound, 'body', -11, 2) == -12
        assert snap_delta(cut, sound, 'body', 39, 2) == 40
        assert snap_delta(cut, sound, 'left', 20, 2) == 20
        assert snap_delta(cut, plate, 'left', 9, 2, playhead=88) == 10
        assert snap_delta(cut, shot, 'right', 71, 2) == 71
        assert snap_delta(cut, shot, 'right', 11, 2, playhead=60) == 12
        assert snap_delta(cut, shot, 'body', 71, 2, playhead=60) == 71


class TestFreeShotId:
    @pytest.mark.parametrize('ids, shot, expected', [
        (['SH0040', 'SH0050'], 'SH0040', 'SH0045'), (['SH0040'], 'SH0040', 'SH0050'),
        (['SH0040', 'SH0041'], 'SH0040', 'SH0040A'), (['SH0040', 'SH0041', 'SH0040A'], 'SH0040', 'SH0040B'),
        (['SH0040', 'SH0030', 'SH0050'], 'SH0040', 'SH0040A'), (['open', 'SH0010'], 'open', 'openA')])
    def test_names(self, ids, shot, expected):
        cut = make_cut((9,) * len(ids))
        for item, name in zip(cut.shots, ids):
            item.id = name
        assert free_shot_id(cut, shot) == expected

    def test_letters_continue_after_z(self):
        cut = make_cut((9,) * 28)
        for index, shot in enumerate(cut.shots):
            shot.id = 'x' if not index else 'x' + (chr(64 + index) if index < 27 else 'AA')
        assert free_shot_id(cut, 'x') == 'xAB'
