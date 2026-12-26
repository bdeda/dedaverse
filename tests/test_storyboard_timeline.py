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
"""Tests for deda.plugins.storyboard._timeline."""
import pytest

from deda.plugins.storyboard import (AudioClip, CameraMove, EditHistory, Plate, ReferenceItem, ShotSpec, Transition,
                                     clamp_transitions, ease, frame_state, frames_to_timecode, max_transition_frames,
                                     merge_shots, move_plate, move_rect_at, move_shot, plate_at, plate_ranges,
                                     resolve_stage, roll_edit, set_shot_duration, set_transition, shot_at,
                                     shot_ranges, split_plate, split_shot, timecode_to_frames, validate_cut)
from storyboard_helpers import dissolve, make_cut, make_take


class TestRanges:
    def test_shots_are_back_to_back(self):
        ranges = shot_ranges(make_cut((10, 20, 30)))
        assert [(r.start, r.end, r.duration) for r in ranges] == [(0, 10, 10), (10, 30, 20), (30, 60, 30)]

    def test_shot_at_finds_boundaries_and_outside(self):
        cut = make_cut((10, 20))
        assert shot_at(cut, 0).shot.id == 'SH0010' and shot_at(cut, 9).shot.id == 'SH0010'
        assert shot_at(cut, 10).shot.id == 'SH0020' and shot_at(cut, 29).shot.id == 'SH0020'
        assert shot_at(cut, 30) is None and shot_at(cut, -1) is None


class TestEase:
    @pytest.mark.parametrize('curve', ['linear', 'ease_in', 'ease_out', 'ease_in_out'])
    def test_curves_start_at_zero_and_end_at_one(self, curve):
        assert ease(curve, 0) == 0 and ease(curve, 1) == pytest.approx(1)

    def test_values_and_clamping(self):
        assert ease('linear', 0.25) == 0.25
        assert ease('ease_in', 0.5) == 0.25 and ease('ease_out', 0.5) == 0.75 and ease('ease_in_out', 0.5) == 0.5
        assert ease('linear', -3) == 0 and ease('linear', 9) == 1

    def test_unknown_curve_raises(self):
        with pytest.raises(ValueError):
            ease('wobble', 0.5)


class TestMaxTransition:
    def test_first_shot_and_out_of_range_allow_none(self):
        cut = make_cut((10, 10))
        assert max_transition_frames(cut, 0) == 0 and max_transition_frames(cut, 2) == 0

    def test_limited_by_the_shorter_shot(self):
        # outgoing half <= 10 frames, incoming half <= 6 frames -> 12 frames
        assert max_transition_frames(make_cut((10, 6)), 1) == 12

    def test_neighbouring_transitions_share_the_room(self):
        cut = make_cut((20, 10, 20), {1: dissolve(10), 2: dissolve(10)})
        # shot index 1 holds 5 frames of its own incoming half and 5 of the next outgoing half
        assert max_transition_frames(cut, 1) == 10 and max_transition_frames(cut, 2) == 11

    @pytest.mark.parametrize('previous,current,into_previous,into_next', [
        (5, 5, 0, 0), (6, 3, 4, 2), (1, 1, 0, 0), (9, 4, 7, 4), (2, 8, 1, 6), (12, 12, 12, 11)])
    def test_matches_brute_force(self, previous, current, into_previous, into_next):
        cut = make_cut((30, previous, current, 40))
        cut.shots[1].transition_in = dissolve(into_previous) if into_previous else Transition()
        cut.shots[3].transition_in = dissolve(into_next) if into_next else Transition()
        best = max(f for f in range(0, 200) if _fits(cut, 2, f))
        assert max_transition_frames(cut, 2) == best


def _fits(cut, index, frames):
    """True if a transition of `frames` into shot `index` obeys the room rules, worked out independently."""
    before, after = frames // 2, frames - frames // 2
    previous, current = cut.shots[index - 1], cut.shots[index]
    used_prev = after_of(previous.transition_in)
    used_cur = before_of(cut.shots[index + 1].transition_in) if index + 1 < len(cut.shots) else 0
    return before <= previous.duration - used_prev and after <= current.duration - used_cur


def before_of(transition):
    return transition.frames // 2 if transition.kind == 'dissolve' else 0


def after_of(transition):
    return transition.frames - transition.frames // 2 if transition.kind == 'dissolve' else 0


class TestFrameState:
    def test_outside_the_cut_has_no_layers(self):
        assert frame_state(make_cut((10,)), 99).layers == ()

    def test_plain_cut_is_one_solo_layer(self):
        state = frame_state(make_cut((10, 10)), 12)
        assert state.transition is None and state.progress == 0
        (layer,) = state.layers
        assert (layer.shot_id, layer.local_frame, layer.raw_frame, layer.weight, layer.role) == ('SH0020', 2, 2, 1.0, 'solo')

    def test_dissolve_is_centred_on_the_cut(self):
        cut = make_cut((20, 20), {1: dissolve(6)})   # frames 17 to 22 (3 before the cut, 3 after)
        assert frame_state(cut, 16).transition is None
        assert frame_state(cut, 17).transition is not None and frame_state(cut, 22).transition is not None
        assert frame_state(cut, 23).transition is None
        outgoing, incoming = frame_state(cut, 17).layers
        assert (outgoing.shot_id, incoming.shot_id) == ('SH0010', 'SH0020')
        assert incoming.raw_frame == -3 and incoming.local_frame == 0     # held before its first frame
        assert outgoing.raw_frame == 17

    def test_dissolve_mix_steps_never_reach_the_ends(self):
        cut = make_cut((20, 20), {1: dissolve(3)})
        mixes = [frame_state(cut, frame).progress for frame in range(19, 22)]
        assert mixes == pytest.approx([0.25, 0.5, 0.75])
        first = frame_state(cut, 19).layers
        assert first[0].weight == pytest.approx(0.75) and first[1].weight == pytest.approx(0.25)

    def test_held_frames_after_the_outgoing_end(self):
        cut = make_cut((20, 20), {1: dissolve(6)})
        outgoing = frame_state(cut, 21).layers[0]
        assert outgoing.raw_frame == 21 and outgoing.local_frame == 19

    def test_dip_goes_through_empty_in_the_middle(self):
        cut = make_cut((20, 20), {1: Transition(kind='dip', frames=3)})
        early, middle, late = (frame_state(cut, f).layers for f in (19, 20, 21))
        assert [layer.role for layer in early] == ['outgoing'] and early[0].weight == pytest.approx(0.5)
        assert middle == ()
        assert [layer.role for layer in late] == ['incoming'] and late[0].weight == pytest.approx(0.5)

    def test_easing_is_applied(self):
        cut = make_cut((20, 20), {1: Transition(kind='dissolve', frames=3, curve='ease_in')})
        assert frame_state(cut, 19).progress == pytest.approx(0.0625)

    def test_match_cut_is_instant(self):
        cut = make_cut((20, 20), {1: Transition(kind='match')})
        assert frame_state(cut, 19).transition is None and frame_state(cut, 20).transition is None


class TestPlates:
    def _shot(self):
        shot = ShotSpec(id='SH', duration=30)
        shot.plates = [Plate(id='b', file='b.png', start=10), Plate(id='a', file='a.png', start=0),
                       Plate(id='c', file='c.png', start=20), Plate(id='late', file='l.png', start=30),
                       Plate(id='no', file='n.png', start=5, status='rejected')]
        return shot

    def test_holds_run_to_the_next_plate_and_skip_rejected_and_late(self):
        holds = plate_ranges(self._shot())
        assert [(h.plate.id, h.start, h.end, h.duration) for h in holds] == [
            ('a', 0, 10, 10), ('b', 10, 20, 10), ('c', 20, 30, 10)]

    def test_same_start_later_plate_wins(self):
        shot = ShotSpec(id='SH', duration=10, plates=[Plate(id='x', file='x.png'), Plate(id='y', file='y.png')])
        assert [h.plate.id for h in plate_ranges(shot)] == ['y']

    def test_plate_at(self):
        shot = self._shot()
        assert plate_at(shot, 0).plate.id == 'a' and plate_at(shot, 19).plate.id == 'b'
        assert plate_at(shot, 29).plate.id == 'c' and plate_at(shot, 30) is None

    def test_no_plate_before_the_first_one(self):
        shot = ShotSpec(id='SH', duration=10, plates=[Plate(id='x', file='x.png', start=4)])
        assert plate_at(shot, 2) is None and plate_at(ShotSpec(id='E', duration=5), 0) is None

    def test_progress_through_a_hold(self):
        hold = plate_ranges(self._shot())[0]
        assert hold.progress(0) == 0 and hold.progress(9) == 1 and hold.progress(99) == 1
        one = plate_ranges(ShotSpec(id='S', duration=1, plates=[Plate(id='x', file='x.png')]))[0]
        assert one.progress(0) == 0

    def test_move_rect_interpolates(self):
        move = CameraMove(kind='push', end_rect=(0.25, 0.25, 0.5, 0.5))
        assert move_rect_at(move, 0) == (0, 0, 1, 1)
        assert move_rect_at(move, 0.5) == pytest.approx((0.125, 0.125, 0.75, 0.75))
        assert move_rect_at(move, 1) == pytest.approx((0.25, 0.25, 0.5, 0.5))


class TestResolveStage:
    def test_best_picks_the_highest_available(self):
        shot = ShotSpec(id='S', duration=10, plates=[Plate(id='p', file='p.png')])
        assert resolve_stage(shot) == 'boards'
        shot.blockout = make_take('b', stage='blockout')
        assert resolve_stage(shot) == 'blockout'
        shot.takes = [make_take('t', status='picked')]
        assert resolve_stage(shot) == 'final'

    def test_rejected_and_unpicked_work_does_not_count(self):
        shot = ShotSpec(id='S', duration=10, plates=[Plate(id='p', file='p.png')],
                        blockout=make_take('b', stage='blockout', status='rejected'), takes=[make_take('t')])
        assert resolve_stage(shot) == 'boards'

    def test_named_stage_falls_back_down_but_never_up(self):
        shot = ShotSpec(id='S', duration=10, plates=[Plate(id='p', file='p.png')])
        assert resolve_stage(shot, 'final') == 'boards' and resolve_stage(shot, 'blockout') == 'boards'
        shot2 = ShotSpec(id='S2', duration=10, blockout=make_take('b', stage='blockout'))
        assert resolve_stage(shot2, 'boards') is None and resolve_stage(shot2, 'blockout') == 'blockout'

    def test_uses_the_shots_own_setting_and_rejects_unknown_stages(self):
        shot = ShotSpec(id='S', duration=10, plates=[Plate(id='p', file='p.png')], stage_active='boards')
        assert resolve_stage(shot) == 'boards'
        assert resolve_stage(ShotSpec(id='E', duration=5)) is None
        with pytest.raises(ValueError):
            resolve_stage(shot, 'hologram')


class TestDurations:
    def test_set_shot_duration_ripples(self):
        cut = make_cut((10, 20))
        assert set_shot_duration(cut, 'SH0010', 15) == []
        assert shot_ranges(cut)[1].start == 15 and cut.duration == 35

    @pytest.mark.parametrize('frames', [0, -2, 1.5, True])
    def test_set_shot_duration_rejects_bad_lengths(self, frames):
        with pytest.raises(ValueError):
            set_shot_duration(make_cut(), 'SH0010', frames)

    def test_shortening_a_shot_shortens_a_transition_that_no_longer_fits(self):
        cut = make_cut((20, 20), {1: dissolve(10)})
        assert set_shot_duration(cut, 'SH0010', 3) == ['SH0020']
        assert cut.shots[1].transition_in.frames == 7          # outgoing half is 3 frames: 2*3+1

    def test_a_transition_with_no_room_becomes_a_cut(self):
        cut = make_cut((20, 20), {1: dissolve(4)})
        set_shot_duration(cut, 'SH0020', 1)
        assert cut.shots[1].transition_in.frames == 2

    def test_first_shot_cannot_keep_a_durational_transition(self):
        cut = make_cut((20, 20))
        cut.shots[0].transition_in = dissolve(4)
        assert clamp_transitions(cut) == ['SH0010'] and cut.shots[0].transition_in.kind == 'cut'

    def test_roll_edit_keeps_total_length(self):
        cut = make_cut((10, 20, 5))
        roll_edit(cut, 'SH0010', 4)
        assert [s.duration for s in cut.shots] == [14, 16, 5]
        roll_edit(cut, 'SH0010', -9)
        assert [s.duration for s in cut.shots] == [5, 25, 5]

    def test_roll_edit_refuses_bad_rolls(self):
        cut = make_cut((10, 20))
        with pytest.raises(ValueError):
            roll_edit(cut, 'SH0020', 1)
        with pytest.raises(ValueError):
            roll_edit(cut, 'SH0010', 20)
        with pytest.raises(ValueError):
            roll_edit(cut, 'SH0010', -10)
        with pytest.raises(KeyError):
            roll_edit(cut, 'nope', 1)

    def test_roll_edit_reports_shortened_transitions(self):
        cut = make_cut((20, 10), {1: dissolve(10)})
        assert roll_edit(cut, 'SH0010', -17) == ['SH0020']


class TestSetTransition:
    def test_sets_a_fitting_transition(self):
        cut = make_cut((10, 10))
        set_transition(cut, 'SH0020', dissolve(8))
        assert cut.shots[1].transition_in.frames == 8
        set_transition(cut, 'SH0020', Transition())
        assert cut.shots[1].transition_in.kind == 'cut'

    def test_too_long_or_first_shot_is_refused(self):
        cut = make_cut((4, 4))
        with pytest.raises(ValueError):
            set_transition(cut, 'SH0020', dissolve(9))
        with pytest.raises(ValueError):
            set_transition(cut, 'SH0010', dissolve(2))
        set_transition(cut, 'SH0010', Transition(kind='match'))
        with pytest.raises(KeyError):
            set_transition(cut, 'nope', Transition())


class TestMoveShot:
    def test_moves_and_clamps(self):
        cut = make_cut((10, 10, 10), {1: dissolve(6)})
        move_shot(cut, 'SH0020', 0)
        assert [s.id for s in cut.shots] == ['SH0020', 'SH0010', 'SH0030']
        assert cut.shots[0].transition_in.kind == 'cut'          # first shot cannot have one

    def test_bad_targets(self):
        cut = make_cut()
        with pytest.raises(ValueError):
            move_shot(cut, 'SH0010', 3)
        with pytest.raises(KeyError):
            move_shot(cut, 'nope', 0)


class TestPlateEdits:
    def test_move_plate(self):
        cut = make_cut((30,))
        move_plate(cut, 'SH0010', 'p0', 12)
        assert cut.shots[0].plates[0].start == 12
        for start in (-1, 30):
            with pytest.raises(ValueError):
                move_plate(cut, 'SH0010', 'p0', start)
        with pytest.raises(KeyError):
            move_plate(cut, 'SH0010', 'nope', 1)

    def test_split_plate_adds_a_copy_without_the_move(self):
        cut = make_cut((30,))
        cut.shots[0].plates[0].move = CameraMove(kind='push', end_rect=(0.1, 0.1, 0.8, 0.8))
        cut.shots[0].plates[0].status = 'approved'
        new = split_plate(cut, 'SH0010', 'p0', 10, new_plate_id='p0b')
        assert new.id == 'p0b' and new.start == 10 and new.file == cut.shots[0].plates[0].file
        assert new.status == 'draft' and new.move.kind == 'none'
        assert [(h.plate.id, h.start, h.end) for h in plate_ranges(cut.shots[0])] == [('p0', 0, 10), ('p0b', 10, 30)]

    def test_split_plate_makes_an_id_when_none_given(self):
        cut = make_cut((30,))
        assert split_plate(cut, 'SH0010', 'p0', 5).id.startswith('plate_')

    def test_split_plate_refusals(self):
        cut = make_cut((30,))
        with pytest.raises(ValueError):
            split_plate(cut, 'SH0010', 'p0', 0)
        with pytest.raises(ValueError):
            split_plate(cut, 'SH0010', 'p0', 30)
        cut.shots[0].plates[0].status = 'rejected'
        with pytest.raises(ValueError):
            split_plate(cut, 'SH0010', 'p0', 5)


class TestSplitAndMerge:
    def _shot_with_plates(self):
        cut = make_cut((40, 10))
        shot = cut.shots[0]
        shot.plates = [Plate(id='a', file='a.png', start=0), Plate(id='b', file='b.png', start=30)]
        shot.script_lines, shot.assets = ['L1', 'L2'], ['/Assets/Mara']
        shot.refs.items.append(ReferenceItem('/Assets/Mara', 'sheet.png', 'character_sheet', 1))
        return cut

    def test_split_copies_the_plate_that_crosses_the_split(self):
        cut = self._shot_with_plates()
        second = split_shot(cut, 'SH0010', 10, 'SH0015')
        first = cut.shots[0]
        assert [s.id for s in cut.shots] == ['SH0010', 'SH0015', 'SH0020']
        assert (first.duration, second.duration) == (10, 30) and cut.duration == 50
        assert [p.id for p in first.plates] == ['a']
        assert [(p.file, p.start) for p in second.plates] == [('a.png', 0), ('b.png', 20)]
        assert second.plates[0].id != 'a' and second.script_lines == ['L1', 'L2'] and second.assets == ['/Assets/Mara']
        assert second.refs.items[0].file == 'sheet.png' and second.refs.items is not first.refs.items

    def test_split_exactly_on_a_plate_start_does_not_copy(self):
        cut = self._shot_with_plates()
        second = split_shot(cut, 'SH0010', 30, 'SH0015')
        assert [(p.id, p.start) for p in second.plates] == [('b', 0)]

    def test_split_with_no_plate_across(self):
        cut = make_cut((20,))
        cut.shots[0].plates = []
        assert split_shot(cut, 'SH0010', 5, 'SH0011').plates == []

    def test_split_refusals(self):
        cut = self._shot_with_plates()
        for frame in (0, 40):
            with pytest.raises(ValueError):
                split_shot(cut, 'SH0010', frame, 'X')
        with pytest.raises(ValueError):
            split_shot(cut, 'SH0010', 5, 'SH0020')
        cut.shots[0].blockout = make_take('b', stage='blockout')
        with pytest.raises(ValueError, match='blockout or takes'):
            split_shot(cut, 'SH0010', 5, 'X')

    def test_split_keeps_transition_on_first_half_and_clamps(self):
        cut = make_cut((20, 20), {1: dissolve(10)})
        split_shot(cut, 'SH0010', 3, 'SH0011')            # SH0010 is now only 3 frames: outgoing half no longer fits
        assert cut.shots[2].id == 'SH0020' and cut.shots[1].id == 'SH0011'
        assert cut.shots[2].transition_in.frames <= max_transition_frames(cut, 2)

    def test_merge_joins_plates_and_metadata(self):
        cut = make_cut((10, 20))
        first, second = cut.shots
        first.script_lines, second.script_lines = ['L1'], ['L1', 'L2']
        first.assets, second.assets = ['/A'], ['/A', '/B']
        first.refs.items.append(ReferenceItem('/A', 'a.png', 'palette'))
        second.refs.items += [ReferenceItem('/A', 'a.png', 'palette'), ReferenceItem('/B', 'b.png', 'palette')]
        second.refs.edited = True
        second.description, first.notes, second.notes = 'second', 'one', 'two'
        merged = merge_shots(cut, 'SH0010', 'SH0020')
        assert merged is first and len(cut.shots) == 1 and merged.duration == 30
        assert [(p.id, p.start) for p in merged.plates] == [('p0', 0), ('p1', 10)]
        assert merged.script_lines == ['L1', 'L2'] and merged.assets == ['/A', '/B']
        assert [i.file for i in merged.refs.items] == ['a.png', 'b.png'] and merged.refs.edited
        assert merged.description == 'second' and merged.notes == 'one\ntwo'

    def test_merge_refusals(self):
        cut = make_cut((10, 10, 10))
        with pytest.raises(ValueError, match='directly follow'):
            merge_shots(cut, 'SH0010', 'SH0030')
        cut.shots[1].takes.append(make_take())
        with pytest.raises(ValueError, match='blockout or takes'):
            merge_shots(cut, 'SH0010', 'SH0020')
        with pytest.raises(KeyError):
            merge_shots(cut, 'SH0010', 'nope')

    def test_merge_clamps_following_transition(self):
        cut = make_cut((10, 10, 10), {2: dissolve(8)})
        merge_shots(cut, 'SH0010', 'SH0020')
        assert validate_cut(cut) == []


class TestTimecode:
    def test_round_trip(self):
        for frame in (0, 23, 24, 86399, 24 * 3600 + 5):
            assert timecode_to_frames(frames_to_timecode(frame, 24), 24) == frame

    def test_values(self):
        assert frames_to_timecode(24 * 61 + 3, 24) == '00:01:01:03'
        assert frames_to_timecode(30 * 3600, 29.97) == '01:00:00:00'
        assert timecode_to_frames('00:00:01;05', 24) == 29

    @pytest.mark.parametrize('text', ['1:2:3', 'aa:00:00:00', '00:60:00:00', '00:00:60:00', '00:00:00:24', ''])
    def test_bad_timecodes(self, text):
        with pytest.raises(ValueError):
            timecode_to_frames(text, 24)

    @pytest.mark.parametrize('call', [lambda: frames_to_timecode(-1, 24), lambda: frames_to_timecode(1, 0),
                                      lambda: frames_to_timecode(1, True), lambda: timecode_to_frames('00:00:00:00', 'x')])
    def test_bad_arguments(self, call):
        with pytest.raises(ValueError):
            call()


class TestValidate:
    def test_a_good_cut_has_no_problems(self):
        assert validate_cut(make_cut((20, 20), {1: dissolve(6)})) == []

    def test_reports_each_kind_of_problem(self):
        cut = make_cut((10, 10))
        first, second = cut.shots
        second.id = first.id                                       # duplicate shot id
        first.plates.append(Plate(id='p0', file='/abs/a.png', start=0))   # duplicate plate id, absolute path
        first.plates.append(Plate(id='late', file='../up.png', start=50))
        second.plates[0].start = 4                                 # nothing before frame 4
        second.plates.append(Plate(id='nofile', file='', start=6))
        second.transition_in = dissolve(40)
        first.blockout = make_take('b', stage='final')
        first.takes = [make_take('t1', status='picked'), make_take('t2', status='picked'),
                       make_take('t3', stage='blockout')]
        first.takes[0].file = 'C:/x.mp4'
        first.refs.items.append(ReferenceItem('/A', 'back\\slash.png', 'palette'))
        cut.audio.append(AudioClip(id='a', file='ok.wav', start=0, duration=5))
        cut.audio.append(AudioClip(id='a', file='/etc/x.wav', start=0, duration=5))
        text = '\n'.join(validate_cut(cut))
        for expected in ('Duplicate shot id', 'Duplicate plate id', 'Duplicate audio clip id', "must be a relative path",
                         'starts at frame 50', 'nothing playing before frame 4', 'has no file', 'does not fit',
                         'has stage', 'not a final take', 'more than one picked take'):
            assert expected in text, expected


class TestEditHistory:
    def test_undo_and_redo_walk_through_snapshots(self):
        cut = make_cut((10,))
        history = EditHistory()
        assert not history.can_undo and not history.can_redo
        history.push(cut)
        edited = cut.copy()
        edited.shots[0].duration = 99
        assert history.can_undo
        back = history.undo(edited)
        assert back.shots[0].duration == 10 and history.can_redo
        forward = history.redo(back)
        assert forward.shots[0].duration == 99 and history.can_undo

    def test_a_new_edit_clears_redo_and_limit_is_enforced(self):
        history = EditHistory(limit=2)
        cut = make_cut((10,))
        for _ in range(5):
            history.push(cut)
        assert len(history._undo) == 2
        history.undo(cut)
        history.push(cut)
        assert not history.can_redo

    def test_nothing_to_undo_or_redo(self):
        history = EditHistory()
        with pytest.raises(IndexError):
            history.undo(make_cut())
        with pytest.raises(IndexError):
            history.redo(make_cut())
        with pytest.raises(ValueError):
            EditHistory(limit=0)


class TestRejectBadArgumentsBeforeChanging:
    """Bad arguments must raise without leaving the cut half edited."""

    @pytest.mark.parametrize('index', [1.5, True, '1'])
    def test_move_shot_rejects_non_integer_positions_and_keeps_every_shot(self, index):
        cut = make_cut((10, 10, 10))
        with pytest.raises(ValueError):
            move_shot(cut, 'SH0020', index)
        assert [s.id for s in cut.shots] == ['SH0010', 'SH0020', 'SH0030']

    @pytest.mark.parametrize('start', [1.5, True, '3'])
    def test_move_plate_rejects_non_integer_starts(self, start):
        cut = make_cut((30,))
        with pytest.raises(ValueError):
            move_plate(cut, 'SH0010', 'p0', start)
        assert cut.shots[0].plates[0].start == 0

    @pytest.mark.parametrize('delta', [0.5, True, '1'])
    def test_roll_edit_rejects_non_integer_deltas(self, delta):
        cut = make_cut((10, 20))
        with pytest.raises(ValueError):
            roll_edit(cut, 'SH0010', delta)
        assert [s.duration for s in cut.shots] == [10, 20]

    @pytest.mark.parametrize('frame,new_id', [(1.5, 'SH0015'), (True, 'SH0015'), (5, ''), (5, None)])
    def test_split_shot_rejects_bad_arguments_without_moving_plates(self, frame, new_id):
        cut = make_cut((20,))
        cut.shots[0].plates.append(Plate(id='b', file='b.png', start=10))
        with pytest.raises(ValueError):
            split_shot(cut, 'SH0010', frame, new_id)
        assert [p.start for p in cut.shots[0].plates] == [0, 10] and len(cut.shots) == 1

    @pytest.mark.parametrize('frame', [5.5, True])
    def test_split_plate_rejects_non_integer_frames(self, frame):
        cut = make_cut((30,))
        with pytest.raises(ValueError):
            split_plate(cut, 'SH0010', 'p0', frame)
        assert len(cut.shots[0].plates) == 1

    def test_split_plate_rejects_ids_already_used_anywhere_in_the_cut(self):
        cut = make_cut((30, 30))
        with pytest.raises(ValueError, match='already used'):
            split_plate(cut, 'SH0010', 'p0', 10, new_plate_id='p0')       # the source plate itself
        with pytest.raises(ValueError, match='already used'):
            split_plate(cut, 'SH0010', 'p0', 10, new_plate_id='p1')       # a plate in another shot
        assert len(cut.shots[0].plates) == 1 and validate_cut(cut) == []
