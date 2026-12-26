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
"""Tests for deda.plugins.storyboard._revisions and the fields it relies on."""
from unittest.mock import patch

import pytest

from deda.plugins.storyboard import (OutOfDate, Plate, ReferenceItem, StageTake, edit_impact, import_board_image,
                                     keep_take, load_sketch, new_sketch, out_of_date, plate_sketch_path, record_inputs,
                                     save_plate_version, set_shot_duration)
from deda.plugins.storyboard import _revisions
from storyboard_helpers import make_cut, make_take

PNG = b'\x89PNG\r\n\x1a\nrest'
BOARDS = 'Sequences/SQ010/SH0010/boards/'


def built_cut():
    """A cut whose first shot has a blockout and a final take built from it."""
    cut = make_cut()
    shot = cut.shots[0]
    shot.blockout = make_take('b1', 'blockout')
    record_inputs(shot, shot.blockout)
    shot.takes.append(make_take('t1'))
    record_inputs(shot, shot.takes[0])
    return cut, shot


def save(cut, root, **kwargs):
    return save_plate_version(cut, root, '/Sequences/SQ010', 'SH0010', 'p0', PNG, **kwargs)


class TestSavePlateVersion:
    def test_writes_the_next_version_and_points_the_shot_at_it(self, tmp_path):
        cut = make_cut()
        cut.shots[0].plates[0].status = 'approved'
        sketch = new_sketch(BOARDS + 'SH0010_boards_a_v001.png', 4, 4)
        path = save(cut, tmp_path, sketch=sketch)
        plate = cut.shots[0].plates[0]
        assert path == tmp_path / BOARDS / 'SH0010_boards_a_v002.png' and path.read_bytes() == PNG
        assert (plate.file, plate.version, plate.status) == (BOARDS + path.name, 2, 'draft')
        assert load_sketch(plate_sketch_path(tmp_path, plate)) == sketch

    def test_skips_versions_already_on_disk_in_any_format(self, tmp_path):
        folder = tmp_path / BOARDS
        folder.mkdir(parents=True)
        (folder / 'SH0010_boards_a_v004.png').write_bytes(b'other')
        (folder / 'SH0010_boards_a_v006.json').write_bytes(b'other')
        cut = make_cut()
        assert save(cut, tmp_path).name == 'SH0010_boards_a_v007.png'
        assert plate_sketch_path(tmp_path, cut.shots[0].plates[0]) is None
        cut.shots[0].plates[0].file = BOARDS + 'SH0010_boards_a_v001.jpg'
        (folder / 'SH0010_boards_a_v009.jpg').write_bytes(b'other')
        assert save(cut, tmp_path).name == 'SH0010_boards_a_v010.png'

    @pytest.mark.parametrize('file, plate_id, name', [
        ('Story/My board.png', 'p 0', 'SH0010_boards_p-0_v002.png'), ('noext', '//', 'SH0010_boards_plate_v002.png')])
    def test_names_plates_that_do_not_follow_the_convention(self, tmp_path, file, plate_id, name):
        cut = make_cut()
        cut.shots[0].plates = [Plate(id=plate_id, file=file)]
        path = save_plate_version(cut, tmp_path, '/Sequences/SQ010', 'SH0010', plate_id, PNG)
        assert path.name == name

    def test_rejects_bad_requests_without_changing_anything(self, tmp_path):
        cut = make_cut()
        before = cut.to_dict()
        with pytest.raises(ValueError):
            save_plate_version(cut, tmp_path, '/Sequences/SQ010', 'SH0010', 'p0', b'jpeg')
        with pytest.raises(KeyError):
            save_plate_version(cut, tmp_path, '/Sequences/SQ010', 'SH0010', 'p1', PNG)
        assert cut.to_dict() == before and not list(tmp_path.iterdir())

    @pytest.mark.parametrize('with_sketch', [True, False])
    def test_a_failed_write_leaves_no_files_and_the_cut_as_it_was(self, tmp_path, with_sketch):
        cut = make_cut()
        before = cut.to_dict()
        real = _revisions._write_new

        def fail_on_png(path, data):
            if path.suffix == '.png':
                raise OSError('disk full')
            real(path, data)

        with patch.object(_revisions, '_write_new', fail_on_png), pytest.raises(OSError):
            save(cut, tmp_path, sketch=new_sketch('a.png', 4, 4) if with_sketch else None)
        assert cut.to_dict() == before and not list((tmp_path / BOARDS).iterdir())

    def test_write_new_never_overwrites_and_cleans_up(self, tmp_path):
        path = tmp_path / 'a.bin'
        _revisions._write_new(path, b'1')
        with pytest.raises(FileExistsError):
            _revisions._write_new(path, b'2')
        assert path.read_bytes() == b'1'

        class Full:
            def __enter__(self):
                return self

            def __exit__(self, *_args):
                return False

            def write(self, _data):
                raise OSError('disk full')

            def close(self):
                pass

        partial = tmp_path / 'b.bin'
        partial.write_bytes(b'half')
        with patch.object(_revisions, 'open', lambda *_a: Full(), create=True), pytest.raises(OSError):
            _revisions._write_new(partial, b'2')
        assert not partial.exists()


class TestImportBoardImage:
    def test_an_image_in_the_project_is_used_in_place(self, tmp_path):
        image = tmp_path / 'Assets' / 'mara.png'
        image.parent.mkdir()
        image.write_bytes(b'x')
        assert import_board_image(tmp_path, '/Sequences/SQ010', 'SH0010', image) == 'Assets/mara.png'

    def test_an_outside_image_is_copied_as_a_new_version(self, tmp_path):
        source = tmp_path / 'out' / 'My ref (1).PNG'
        source.parent.mkdir()
        source.write_bytes(b'x')
        root = tmp_path / 'project'
        names = [import_board_image(root, '/Sequences/SQ010', 'SH0010', source) for _ in range(2)]
        assert names == [f'{BOARDS}SH0010_boards_ref-My-ref-1_v00{number}.png' for number in (1, 2)]
        assert (root / names[0]).read_bytes() == b'x' and source.exists()

    def test_missing_files_and_names_without_an_extension_fail(self, tmp_path):
        with pytest.raises(OSError):
            import_board_image(tmp_path / 'p', '/Sequences/SQ010', 'SH0010', tmp_path / 'none.png')
        with pytest.raises(ValueError):
            import_board_image(tmp_path / 'p', '/Sequences/SQ010', 'SH0010', tmp_path / 'none')


class TestOutOfDate:
    def test_new_takes_are_current(self):
        _, shot = built_cut()
        assert out_of_date(shot, shot.blockout) == [] and out_of_date(shot, shot.takes[0]) == []
        assert shot.takes[0].shot_frames == 48 and shot.blockout.file in shot.takes[0].inputs

    def test_takes_without_recorded_inputs_are_never_reported(self, tmp_path):
        cut = make_cut()
        cut.shots[0].takes.append(make_take())
        save(cut, tmp_path)
        set_shot_duration(cut, 'SH0010', 50)
        assert out_of_date(cut.shots[0], cut.shots[0].takes[0]) == []

    def test_a_new_plate_version_reaches_the_blockout_and_the_take(self, tmp_path):
        cut, shot = built_cut()
        old = shot.plates[0].file
        save(cut, tmp_path)
        assert out_of_date(shot, shot.blockout) == [OutOfDate('version', old, shot.plates[0].file)]
        assert [item.reason for item in out_of_date(shot, shot.takes[0])] == ['version', 'blockout']

    def test_retiming_and_new_references_are_reported(self):
        cut, shot = built_cut()
        shot.refs.items.append(ReferenceItem('/Assets/Mara', 'Assets/Mara/Mara_concept_sheet_v007.png', 'sheet'))
        record_inputs(shot, shot.takes[0])
        shot.refs.items[0].file = 'Assets/Mara/Mara_concept_sheet_v008.png'
        set_shot_duration(cut, 'SH0010', 60)
        reasons = out_of_date(shot, shot.takes[0])
        assert reasons[0].current.endswith('v008.png') and reasons[1] == OutOfDate('length', '48', '60')

    def test_only_the_used_version_of_a_blockout_counts(self):
        _, shot = built_cut()
        shot.blockout = make_take('b2', 'blockout')
        shot.blockout.file = 'x/SH0010_previz_blockout_v002.mp4'
        shot.takes[0].inputs = ['x/SH0010_previz_blockout_v001.mp4']
        assert [item.reason for item in out_of_date(shot, shot.takes[0])] == ['version']

    def test_kept_takes_are_reported_again_only_after_another_change(self, tmp_path):
        cut, shot = built_cut()
        save(cut, tmp_path)
        keep_take(shot, shot.blockout)
        assert out_of_date(shot, shot.blockout) == []
        assert [item.reason for item in out_of_date(shot, shot.takes[0])] == ['version']
        keep_take(shot, shot.takes[0])
        assert out_of_date(shot, shot.takes[0]) == []
        save(cut, tmp_path)
        assert out_of_date(shot, shot.blockout) and out_of_date(shot, shot.takes[0])
        record_inputs(shot, shot.blockout)
        assert out_of_date(shot, shot.blockout) == [] and shot.blockout.kept == []

    def test_fields_round_trip_and_old_files_still_load(self):
        take = make_take(shot_frames=48, kept=['length:50'])
        assert StageTake.from_dict(take.to_dict()) == take
        data = take.to_dict()
        del data['shot_frames'], data['kept']
        old = StageTake.from_dict(data)
        assert old.shot_frames is None and old.kept == []
        with pytest.raises(ValueError):
            make_take(shot_frames=0)


class TestEditImpact:
    def test_reports_what_would_change(self):
        cut, _ = built_cut()
        proposed = cut.copy()
        set_shot_duration(proposed, 'SH0010', 60)
        impact = edit_impact(cut, proposed)
        assert impact.out_of_date == (('SH0010', 'b1'), ('SH0010', 't1'))
        assert impact.moved == (('SH0020', 12), ('SH0030', 12)) and impact.duration_delta == 12
        assert out_of_date(cut.shots[0], cut.shots[0].blockout) == []

    def test_ignores_what_was_already_out_of_date_and_new_shots(self):
        cut, _ = built_cut()
        set_shot_duration(cut, 'SH0010', 60)
        proposed = cut.copy()
        proposed.shots[2].id = 'SH0040'
        assert edit_impact(cut, proposed) == ((), (), 0)
