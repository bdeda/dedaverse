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
"""Tests for deda.plugins.storyboard._model."""
import pytest

from deda.plugins.storyboard import (AudioClip, CameraMove, Cut, CutFormatError, Plate, ReferenceItem, ReferencePack,
                                     ShotSpec, StageTake, Transition, new_id)
from storyboard_helpers import make_cut, make_take


class TestTransition:
    def test_defaults_to_a_cut(self):
        assert Transition().kind == 'cut' and Transition().frames == 0

    @pytest.mark.parametrize('kwargs', [
        {'kind': 'spin'}, {'curve': 'bouncy'}, {'frames': -1}, {'frames': 1.5}, {'frames': True},
        {'kind': 'cut', 'frames': 4}, {'kind': 'match', 'frames': 2}, {'kind': 'dissolve', 'frames': 0},
    ])
    def test_invalid_values_are_rejected(self, kwargs):
        with pytest.raises(ValueError):
            Transition(**kwargs)

    def test_round_trip_keeps_params(self):
        original = Transition(kind='wipe', frames=12, curve='ease_in_out', params={'direction': 'left'})
        assert Transition.from_dict(original.to_dict()) == original


class TestCameraMove:
    def test_round_trip_turns_lists_back_into_tuples(self):
        move = CameraMove(kind='push', end_rect=(0.1, 0.1, 0.5, 0.5), curve='ease_out')
        again = CameraMove.from_dict(move.to_dict())
        assert again == move and isinstance(again.end_rect, tuple)

    @pytest.mark.parametrize('rect', [(0, 0, 0, 1), (0, 0, 1), (0.5, 0, 0.6, 1), (-0.1, 0, 1, 1), ('a', 0, 1, 1)])
    def test_bad_rectangles_are_rejected(self, rect):
        with pytest.raises(ValueError):
            CameraMove(start_rect=rect)

    def test_bad_curve_is_rejected(self):
        with pytest.raises(ValueError):
            CameraMove(curve='nope')


class TestPlate:
    def test_round_trip(self):
        plate = Plate(id='p1', file='a/b.png', version=3, start=12, role='end', status='proposed', prompt='x',
                      note='y', move=CameraMove(kind='pan', end_rect=(0.2, 0, 0.8, 1)))
        assert Plate.from_dict(plate.to_dict()) == plate

    @pytest.mark.parametrize('kwargs', [{'version': 0}, {'start': -1}, {'role': 'x'}, {'status': 'x'}])
    def test_invalid_values_are_rejected(self, kwargs):
        with pytest.raises(ValueError):
            Plate(id='p', file='a.png', **kwargs)

    def test_file_must_be_text(self):
        with pytest.raises(CutFormatError):
            Plate.from_dict({'id': 'p', 'file': 3})


class TestStageTake:
    def test_round_trip_keeps_provenance(self):
        take = make_take(provider='comfyui', template='v2v', seed=7, recipe={'prompt': 'x'}, inputs=['a.png'],
                         gpu_seconds=12.5, cost_usd=0.1)
        assert StageTake.from_dict(take.to_dict()) == take

    @pytest.mark.parametrize('kwargs', [{'stage': 'boards'}, {'status': 'x'}, {'version': 0}])
    def test_invalid_values_are_rejected(self, kwargs):
        values = {'id': 't', 'stage': 'final', 'file': 'a.mp4'} | kwargs
        with pytest.raises(ValueError):
            StageTake(**values)


class TestReferences:
    def test_round_trip(self):
        pack = ReferencePack(items=[ReferenceItem('/Assets/Characters/Mara', 'x/sheet.png', 'character_sheet', 7)],
                             edited=True)
        assert ReferencePack.from_dict(pack.to_dict()) == pack

    def test_item_version_is_optional_but_checked(self):
        assert ReferenceItem('/A', 'f.png', 'palette').version is None
        with pytest.raises(ValueError):
            ReferenceItem('/A', 'f.png', 'palette', 0)

    def test_items_must_be_a_list(self):
        with pytest.raises(CutFormatError):
            ReferencePack.from_dict({'items': 'nope'})


class TestAudioClip:
    def test_end_and_round_trip(self):
        clip = AudioClip(id='a', file='x.wav', start=10, duration=20, in_offset=2, gain_db=-3.0, kind='music')
        assert clip.end == 30
        assert AudioClip.from_dict(clip.to_dict()) == clip

    @pytest.mark.parametrize('kwargs', [{'start': -1}, {'duration': 0}, {'in_offset': -1}, {'kind': 'x'}])
    def test_invalid_values_are_rejected(self, kwargs):
        values = {'id': 'a', 'file': 'x.wav', 'start': 0, 'duration': 5} | kwargs
        with pytest.raises(ValueError):
            AudioClip(**values)


class TestShotSpec:
    def test_picked_take_finds_the_picked_one(self):
        shot = ShotSpec(id='SH0010', duration=24, takes=[make_take('a'), make_take('b', status='picked')])
        assert shot.picked_take().id == 'b'
        assert ShotSpec(id='SH0020', duration=24).picked_take() is None

    def test_round_trip_with_everything(self):
        shot = ShotSpec(
            id='SH0010', duration=24, plates=[Plate(id='p', file='a.png')], transition_in=Transition('dissolve', 6),
            script_scene='S01', script_lines=['S01-L001'], description='d', stage_active='blockout',
            blockout=make_take('b', stage='blockout'), takes=[make_take('t')],
            refs=ReferencePack([ReferenceItem('/A', 'f.png', 'palette')]), assets=['/A'], notes='n')
        assert ShotSpec.from_dict(shot.to_dict()) == shot

    @pytest.mark.parametrize('kwargs', [{'id': ''}, {'duration': 0}, {'stage_active': 'x'}])
    def test_invalid_values_are_rejected(self, kwargs):
        with pytest.raises(ValueError):
            ShotSpec(**({'id': 'SH', 'duration': 5} | kwargs))


class TestCut:
    def test_duration_adds_the_shots(self):
        assert make_cut((10, 20, 30)).duration == 60

    def test_get_shot_and_index_of(self):
        cut = make_cut()
        assert cut.get_shot('SH0020').duration == 72 and cut.index_of('SH0030') == 2
        with pytest.raises(KeyError):
            cut.get_shot('nope')
        with pytest.raises(KeyError):
            cut.index_of('nope')

    def test_copy_is_independent(self):
        cut = make_cut()
        copy = cut.copy()
        copy.shots[0].duration = 1
        assert cut.shots[0].duration == 48 and copy == copy.copy()

    def test_round_trip_keeps_audio_and_digest(self):
        cut = make_cut()
        cut.audio.append(AudioClip(id='a', file='x.wav', start=0, duration=10))
        cut.script_digest = 'abc'
        assert Cut.from_dict(cut.to_dict()) == cut

    @pytest.mark.parametrize('kwargs', [{'sequence': ''}, {'fps': 0}, {'fps': True}, {'fps': 'x'}, {'width': 0},
                                        {'height': 1.5}, {'version': 0}])
    def test_invalid_values_are_rejected(self, kwargs):
        with pytest.raises(ValueError):
            Cut(**({'sequence': 'SQ010'} | kwargs))

    @pytest.mark.parametrize('data', [
        [], 'x', {'schema': 99, 'sequence': 'SQ'}, {'schema': 0, 'sequence': 'SQ'}, {'schema': True, 'sequence': 'SQ'},
        {}, {'sequence': 5}, {'sequence': 'SQ', 'shots': 'x'}, {'sequence': 'SQ', 'shots': [{'id': 'a'}]},
        {'sequence': 'SQ', 'shots': [{'id': 'a', 'duration': 0}]}, {'sequence': 'SQ', 'shots': [5]},
        {'sequence': 'SQ', 'audio': [{'id': 'a', 'file': 'f', 'start': 'x', 'duration': 1}]},
    ])
    def test_malformed_data_raises_cut_format_error(self, data):
        with pytest.raises(CutFormatError):
            Cut.from_dict(data)

    def test_missing_schema_is_treated_as_current(self):
        assert Cut.from_dict({'sequence': 'SQ010'}).sequence == 'SQ010'


def test_new_id_is_unique_and_prefixed():
    first, second = new_id('plate'), new_id('plate')
    assert first.startswith('plate_') and first != second


class TestIndependentCopies:
    def test_copy_does_not_share_nested_recipes_or_transition_params(self):
        cut = make_cut((10, 10))
        cut.shots[0].takes.append(make_take('t', recipe={'nodes': {'seed': {'value': 1}}}, inputs=['a.png']))
        cut.shots[1].transition_in = Transition(kind='wipe', frames=4, params={'edge': {'soft': [1]}})
        copy = cut.copy()
        copy.shots[0].takes[0].recipe['nodes']['seed']['value'] = 99
        copy.shots[0].takes[0].inputs.append('b.png')
        copy.shots[1].transition_in.params['edge']['soft'].append(2)
        assert cut.shots[0].takes[0].recipe['nodes']['seed']['value'] == 1
        assert cut.shots[0].takes[0].inputs == ['a.png'] and cut.shots[1].transition_in.params['edge']['soft'] == [1]

    def test_to_dict_does_not_alias_the_live_objects(self):
        take = make_take('t', recipe={'a': {'b': 1}})
        snapshot = take.to_dict()
        take.recipe['a']['b'] = 2
        assert snapshot['recipe']['a']['b'] == 1
        transition = Transition(kind='wipe', frames=4, params={'a': [1]})
        snapshot = transition.to_dict()
        transition.params['a'].append(2)
        assert snapshot['params']['a'] == [1]
