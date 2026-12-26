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
"""Tests for deda.plugins.storyboard._store."""
import errno
import json
import os

import pytest

from deda.plugins.storyboard import (AudioClip, Cut, CutFormatError, content_dir, cut_from_json, cut_to_json,
                                     latest_version, list_versions, load_cut, locate_cut, relative_media_path,
                                     resolve_media_path, save_cut, save_new_version, shot_prim_path, versioned_name)
from storyboard_helpers import dissolve, make_cut, make_take


class TestPaths:
    def test_content_dir_mirrors_the_prim_path(self, tmp_path):
        assert content_dir(tmp_path, '/Sequences/SQ010/SH0040') == tmp_path / 'Sequences' / 'SQ010' / 'SH0040'
        assert content_dir(tmp_path, '/Sequences/SQ010', 'edit') == tmp_path / 'Sequences' / 'SQ010' / 'edit'

    @pytest.mark.parametrize('prim', ['', '/', 'Sequences/SQ010', '/Sequences/../x', '/Se quences', '/1abc', '//a', '/a/', '/a//b'])
    def test_content_dir_rejects_bad_prim_paths(self, tmp_path, prim):
        with pytest.raises(ValueError):
            content_dir(tmp_path, prim)

    def test_content_dir_rejects_unknown_elements(self, tmp_path):
        with pytest.raises(ValueError):
            content_dir(tmp_path, '/Sequences', 'secrets')

    def test_shot_prim_path(self):
        assert shot_prim_path('/Sequences/SQ010', 'SH0040') == '/Sequences/SQ010/SH0040'
        for sequence, shot in (('/Sequences/SQ010', 'SH 40'), ('Sequences', 'SH0040'), ('/Sequences', '../x')):
            with pytest.raises(ValueError):
                shot_prim_path(sequence, shot)

    def test_versioned_name(self):
        assert versioned_name('SQ010', 'edit', 'cut', 12) == 'SQ010_edit_cut_v012.json'
        assert versioned_name('Hero', 'model', 'body', 1234, 'usd') == 'Hero_model_body_v1234.usd'
        for args in (('a/b', 'edit', 'cut', 1), ('SQ', 'edit', '', 1), ('SQ', 'e d', 'c', 1), ('SQ', 'edit', 'cut', 0),
                     ('SQ', 'edit', 'cut', 1, 'J.SON'), ('SQ', 'edit', 'cut', 1.5)):
            with pytest.raises(ValueError):
                versioned_name(*args)

    def test_relative_and_resolve_media_path(self, tmp_path):
        media = tmp_path / 'Sequences' / 'SQ010' / 'SH0010' / 'boards' / 'a.png'
        media.parent.mkdir(parents=True)
        media.write_bytes(b'x')
        rel = relative_media_path(tmp_path, media)
        assert rel == 'Sequences/SQ010/SH0010/boards/a.png'
        assert resolve_media_path(tmp_path, rel) == media.resolve()
        with pytest.raises(ValueError):
            relative_media_path(tmp_path / 'one', tmp_path / 'two' / 'a.png')

    @pytest.mark.parametrize('bad', ['', '/etc/passwd', '\\x', 'a\\b.png', '../x.png', 'a/../../x.png', 'C:/x.png'])
    def test_resolve_media_path_refuses_escapes(self, tmp_path, bad):
        with pytest.raises(ValueError):
            resolve_media_path(tmp_path, bad)

    def test_resolve_media_path_refuses_links_out_of_the_project(self, tmp_path):
        outside = tmp_path / 'outside'
        outside.mkdir()
        project = tmp_path / 'project'
        project.mkdir()
        (project / 'link').symlink_to(outside, target_is_directory=True)
        with pytest.raises(ValueError, match='outside'):
            resolve_media_path(project, 'link/a.png')
        assert resolve_media_path(project, 'ok.png') == project.resolve() / 'ok.png'


class TestJson:
    def test_round_trip_is_stable_text(self):
        cut = make_cut((10, 20), {1: dissolve(6)})
        cut.shots[0].blockout = make_take('b', stage='blockout', seed=3)
        cut.audio.append(AudioClip(id='a', file='x.wav', start=0, duration=5))
        text = cut_to_json(cut)
        assert text.endswith('\n') and cut_to_json(cut_from_json(text)) == text
        assert cut_from_json(text) == cut

    def test_unicode_is_kept_readable(self):
        cut = make_cut((10,))
        cut.shots[0].notes = 'café'
        assert 'café' in cut_to_json(cut)

    @pytest.mark.parametrize('text', ['', 'not json', '[1]', '{"sequence": "SQ", "schema": 5}'])
    def test_bad_text_raises_cut_format_error(self, text):
        with pytest.raises(CutFormatError):
            cut_from_json(text)


class TestFiles:
    def test_save_cut_replaces_atomically_and_creates_folders(self, tmp_path):
        path = tmp_path / 'a' / 'b' / 'work.json'
        cut = make_cut((10,))
        save_cut(cut, path)
        cut.shots[0].duration = 99
        assert save_cut(cut, path) == path
        assert load_cut(path).shots[0].duration == 99
        assert list(path.parent.iterdir()) == [path]                  # no leftover temporary file

    def test_load_cut_errors(self, tmp_path):
        with pytest.raises(FileNotFoundError):
            load_cut(tmp_path / 'missing.json')
        broken = tmp_path / 'broken.json'
        broken.write_text('{', encoding='utf-8')
        with pytest.raises(CutFormatError):
            load_cut(broken)

    def test_save_new_version_counts_up_and_never_overwrites(self, tmp_path):
        folder = tmp_path / 'Sequences' / 'SQ010' / 'edit'
        cut = make_cut((10,))
        first = save_new_version(cut, folder)
        second = save_new_version(cut, folder)
        assert (first.name, second.name) == ('SQ010_edit_cut_v001.json', 'SQ010_edit_cut_v002.json')
        assert cut.version == 2 and load_cut(first).version == 1
        assert first.read_text(encoding='utf-8') != second.read_text(encoding='utf-8')

    def test_save_new_version_refuses_a_version_that_appeared_meanwhile(self, tmp_path, monkeypatch):
        import deda.plugins.storyboard._store as store
        cut = make_cut((10,))
        save_new_version(cut, tmp_path)
        monkeypatch.setattr(store, 'latest_version', lambda *args, **kwargs: None)   # stale view of the folder
        with pytest.raises(FileExistsError):
            save_new_version(cut, tmp_path)
        assert load_cut(tmp_path / 'SQ010_edit_cut_v001.json').version == 1

    def test_list_and_latest_version(self, tmp_path):
        assert list_versions(tmp_path / 'nope', 'SQ010', 'edit', 'cut') == []
        assert latest_version(tmp_path, 'SQ010', 'edit', 'cut') is None
        for name in ('SQ010_edit_cut_v002.json', 'SQ010_edit_cut_v010.json', 'SQ010_edit_cut_v1000.json',
                     'SQ010_edit_cut_v003.txt', 'SQ020_edit_cut_v009.json', 'SQ010_edit_other_v009.json',
                     'SQ010_edit_cut_v1.json'):
            (tmp_path / name).write_text('{}', encoding='utf-8')
        (tmp_path / 'SQ010_edit_cut_v004.json').mkdir()                   # a folder is not a version
        assert [v for v, _ in list_versions(tmp_path, 'SQ010', 'edit', 'cut')] == [2, 10, 1000]
        assert latest_version(tmp_path, 'SQ010', 'edit', 'cut')[0] == 1000
        with pytest.raises(ValueError):
            list_versions(tmp_path, 'bad/name', 'edit', 'cut')

    def test_saved_file_is_plain_json(self, tmp_path):
        path = save_new_version(make_cut((10,)), tmp_path)
        data = json.loads(path.read_text(encoding='utf-8'))
        assert data['schema'] == 1 and data['sequence'] == 'SQ010' and Cut.from_dict(data).version == 1


class TestLocateCut:
    def test_finds_the_root_and_the_sequence(self, tmp_path):
        path = tmp_path / 'Sequences' / 'ACT1' / 'SQ010' / 'edit' / 'SQ010_edit_cut_v001.json'
        assert locate_cut(path) == (tmp_path.resolve(), '/Sequences/ACT1/SQ010')
        assert locate_cut(path, tmp_path) == (tmp_path.resolve(), '/Sequences/ACT1/SQ010')

    def test_rejects_files_that_are_not_in_a_sequence(self, tmp_path):
        with pytest.raises(ValueError):
            locate_cut(tmp_path / 'Sequences' / 'SQ010' / 'cut.json')
        with pytest.raises(ValueError):
            locate_cut(tmp_path / 'SQ010' / 'edit' / 'cut.json')
        with pytest.raises(ValueError):
            locate_cut(tmp_path / 'Sequences' / 'SQ010' / 'edit' / 'cut.json', tmp_path / 'other')


class TestSafeWrites:
    def test_save_cut_never_uses_a_shared_temporary_name(self, tmp_path):
        path = tmp_path / 'work.json'
        other_writers_file = tmp_path / 'work.json.tmp'
        other_writers_file.write_text('someone else, half written', encoding='utf-8')
        save_cut(make_cut((10,)), path)
        assert other_writers_file.read_text(encoding='utf-8') == 'someone else, half written'
        assert load_cut(path).shots[0].duration == 10

    def test_save_cut_failure_keeps_the_old_file_and_leaves_no_temporary_file(self, tmp_path, monkeypatch):
        path = tmp_path / 'work.json'
        save_cut(make_cut((10,)), path)
        before = path.read_text(encoding='utf-8')

        def refuse(source, destination):
            raise PermissionError(errno.EACCES, 'denied')
        monkeypatch.setattr(os, 'replace', refuse)
        with pytest.raises(PermissionError):
            save_cut(make_cut((99,)), path)
        assert path.read_text(encoding='utf-8') == before and list(tmp_path.iterdir()) == [path]

    def test_failed_write_of_the_temporary_file_is_cleaned_up(self, tmp_path):
        cut = make_cut((10,))
        cut.shots[0].notes = '\ud800'                       # a lone surrogate cannot be written as UTF-8
        with pytest.raises(UnicodeEncodeError):
            save_cut(cut, tmp_path / 'work.json')
        with pytest.raises(UnicodeEncodeError):
            save_new_version(cut, tmp_path)
        assert list(tmp_path.iterdir()) == []

    def test_a_failed_new_version_leaves_no_file_and_does_not_change_the_cut(self, tmp_path, monkeypatch):
        cut = make_cut((10,))
        cut.version = 7
        real_open = open

        def no_links(source, destination):
            raise OSError(errno.EPERM, 'links not supported')

        def refuse_final_file(path, mode='r', *args, **kwargs):
            if mode == 'x' and not str(path).endswith('.tmp'):
                raise PermissionError(errno.EACCES, 'denied')
            return real_open(path, mode, *args, **kwargs)
        monkeypatch.setattr(os, 'link', no_links)
        monkeypatch.setattr('builtins.open', refuse_final_file)
        with pytest.raises(PermissionError):
            save_new_version(cut, tmp_path)
        monkeypatch.undo()
        assert list(tmp_path.iterdir()) == [] and cut.version == 7

    def test_losing_the_race_for_a_version_does_not_change_the_cut(self, tmp_path, monkeypatch):
        import deda.plugins.storyboard._store as store
        save_new_version(make_cut((10,)), tmp_path)
        loser = make_cut((20,))
        loser.version = 5
        monkeypatch.setattr(store, 'latest_version', lambda *args, **kwargs: None)
        with pytest.raises(FileExistsError):
            save_new_version(loser, tmp_path)
        monkeypatch.undo()
        assert loser.version == 5 and [p.name for p in tmp_path.iterdir()] == ['SQ010_edit_cut_v001.json']
        assert load_cut(tmp_path / 'SQ010_edit_cut_v001.json').shots[0].duration == 10

    def test_new_version_is_complete_when_it_appears(self, tmp_path):
        cut = make_cut((10, 20))
        path = save_new_version(cut, tmp_path)
        assert load_cut(path) == cut and cut.version == 1 and list(tmp_path.iterdir()) == [path]

    def test_filesystems_without_hard_links_fall_back_to_an_exclusive_write(self, tmp_path, monkeypatch):
        def unsupported(source, destination):
            raise OSError(errno.EPERM, 'links not supported')
        monkeypatch.setattr(os, 'link', unsupported)
        cut = make_cut((10,))
        path = save_new_version(cut, tmp_path)
        monkeypatch.undo()
        assert load_cut(path).version == 1 and cut.version == 1 and list(tmp_path.iterdir()) == [path]
