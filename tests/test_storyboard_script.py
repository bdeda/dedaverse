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
"""Tests for deda.plugins.storyboard._script."""
import pytest

from deda.plugins.storyboard import (ScriptLine, cut_from_script, estimate_duration_frames, load_script, parse_script,
                                     validate_cut)

FOUNTAIN = """Title: The Late Shift
Author: Test Author
Credit: written by
    second line

INT. CLEANING SUPPLY ROOM - NIGHT #1#

Mop buckets and a flickering tube light. HERO sits on a crate.
He holds a cold coffee.

HERO (V.O.)
(quietly)
I should leave.
Not yet.

CUT TO:

/* a cut paragraph
spanning lines */
.MARA'S CORRIDOR

The door opens. [[check the light here]] Light spills in.

@mara
You said midnight.

!shouting from outside.

> FADE OUT.

# Act Two
= a synopsis
===

EXT. ROOFTOP - DAWN

Rain.
"""


class TestParse:
    def test_title_page(self):
        script = parse_script(FOUNTAIN)
        assert script.meta == {'title': 'The Late Shift', 'author': 'Test Author', 'credit': 'written by\nsecond line'}

    def test_scenes_and_ids(self):
        script = parse_script(FOUNTAIN)
        assert [(s.id, s.heading, s.number) for s in script.scenes] == [
            ('S01', 'INT. CLEANING SUPPLY ROOM - NIGHT', '1'), ('S02', "MARA'S CORRIDOR", ''),
            ('S03', 'EXT. ROOFTOP - DAWN', '')]

    def test_lines_of_the_first_scene(self):
        lines = parse_script(FOUNTAIN).scenes[0].lines
        assert [(line.id, line.kind, line.character) for line in lines] == [
            ('S01-L001', 'action', ''), ('S01-L002', 'parenthetical', 'HERO'), ('S01-L003', 'dialogue', 'HERO'),
            ('S01-L004', 'transition', '')]
        assert lines[0].text == 'Mop buckets and a flickering tube light. HERO sits on a crate. He holds a cold coffee.'
        assert lines[2].text == 'I should leave. Not yet.' and lines[3].text == 'CUT TO:'

    def test_forced_elements_notes_boneyard_and_skips(self):
        lines = parse_script(FOUNTAIN).scenes[1].lines
        assert [(line.kind, line.character, line.text) for line in lines] == [
            ('action', '', 'The door opens.  Light spills in.'), ('dialogue', 'mara', 'You said midnight.'),
            ('action', '', 'shouting from outside.'), ('transition', '', 'FADE OUT.')]
        assert parse_script(FOUNTAIN).scenes[2].lines[0].text == 'Rain.'

    def test_dialogue_continues_after_a_parenthetical(self):
        script = parse_script('INT. A - DAY\n\nBOB\nHello there.\n(beat)\nGoodbye.\n')
        assert [(line.kind, line.text) for line in script.scenes[0].lines] == [
            ('dialogue', 'Hello there.'), ('parenthetical', '(beat)'), ('dialogue', 'Goodbye.')]

    def test_text_before_the_first_heading_gets_an_unnamed_scene(self):
        script = parse_script('Black screen.\n\nINT. ROOM - DAY\n\nA man.\n')
        assert script.scenes[0].heading == '' and script.scenes[0].lines[0].text == 'Black screen.'
        assert script.scenes[1].id == 'S02'

    def test_heading_followed_directly_by_action(self):
        script = parse_script('EXT. YARD - DAY\nA dog barks.\n\nI/E. CAR - DAY\n\nPlain action.\n')
        assert [scene.heading for scene in script.scenes] == ['EXT. YARD - DAY', 'I/E. CAR - DAY']
        assert script.scenes[0].lines[0].text == 'A dog barks.'

    def test_plain_text_is_all_action(self):
        script = parse_script('just words\nover two lines\n\nand another thought')
        assert len(script.scenes) == 1
        assert [line.text for line in script.scenes[0].lines] == ['just words over two lines', 'and another thought']

    def test_empty_and_whitespace_input(self):
        assert parse_script('').scenes == [] and parse_script('  \n\n').scenes == []

    def test_title_like_text_in_the_body_is_not_a_title_page(self):
        assert parse_script('INT. A - DAY\n\nTitle: not a title\n').meta == {}

    def test_single_uppercase_line_is_action_and_a_lone_at_sign_is_not_a_cue(self):
        script = parse_script('INT. A - DAY\n\nBANG\n\n@\nhello\n')
        assert [(line.kind, line.text) for line in script.scenes[0].lines] == [('action', 'BANG'), ('action', '@ hello')]

    def test_digits_only_uppercase_is_not_a_cue(self):
        script = parse_script('INT. A - DAY\n\n1234\nfoo\n')
        assert script.scenes[0].lines[0].kind == 'action'

    def test_windows_line_endings_and_blank_dot_heading(self):
        script = parse_script('INT. A - DAY\r\n\r\nHi.\r\n\r\n.\r\n\r\nthere\r\n')
        assert len(script.scenes) == 1 and len(script.scenes[0].lines) == 3

    def test_digest_tracks_the_text(self):
        assert parse_script('a\r\nb').digest == parse_script('a\nb').digest != parse_script('a\nc').digest


class TestLookup:
    def test_find_and_iterate(self):
        script = parse_script(FOUNTAIN)
        assert script.find_scene('S02').heading == "MARA'S CORRIDOR"
        assert script.find_line('S01-L003').kind == 'dialogue'
        assert len(list(script.lines())) == sum(len(s.lines) for s in script.scenes)
        with pytest.raises(KeyError):
            script.find_scene('S99')
        with pytest.raises(KeyError):
            script.find_line('S01-L999')


class TestEstimate:
    def test_dialogue_action_and_floor(self):
        talk = ScriptLine('a', 'dialogue', 'one two three four five')          # 2 s + 0.5 s
        act = ScriptLine('b', 'action', ' '.join(['w'] * 9))                    # 3 s
        assert estimate_duration_frames([talk], 24) == 60
        assert estimate_duration_frames([act], 24) == 72
        assert estimate_duration_frames([talk, act], 24) == 132
        assert estimate_duration_frames([], 24) == 36                           # 1.5 s minimum
        assert estimate_duration_frames([ScriptLine('c', 'parenthetical', '(x)')], 24) == 36

    def test_bad_fps(self):
        with pytest.raises(ValueError):
            estimate_duration_frames([], 0)


class TestCutFromScript:
    def test_one_shot_per_scene(self):
        script = parse_script(FOUNTAIN)
        cut = cut_from_script(script, 'SQ010', fps=25, first_shot=10, step=10)
        assert [s.id for s in cut.shots] == ['SH0010', 'SH0020', 'SH0030']
        assert cut.shots[0].script_scene == 'S01' and cut.shots[0].script_lines == ['S01-L001', 'S01-L002',
                                                                                   'S01-L003', 'S01-L004']
        assert cut.shots[0].description.startswith('INT. CLEANING')
        assert cut.fps == 25 and cut.script_digest == script.digest and validate_cut(cut) == []

    def test_numbering_options_and_errors(self):
        script = parse_script('INT. A - DAY\n\nx\n\nINT. B - DAY\n\ny\n')
        assert [s.id for s in cut_from_script(script, 'SQ', first_shot=5, step=5).shots] == ['SH0005', 'SH0010']
        for kwargs in ({'step': 0}, {'first_shot': 0}):
            with pytest.raises(ValueError):
                cut_from_script(script, 'SQ', **kwargs)


def test_load_script_reads_a_file(tmp_path):
    path = tmp_path / 'script.fountain'
    path.write_bytes('INT. CAFÉ - DAY\n\nCrème \xff.\n'.encode('utf-8', 'surrogateescape'))
    script = load_script(path)
    assert script.scenes[0].heading == 'INT. CAFÉ - DAY' and 'Crème' in script.scenes[0].lines[0].text
    with pytest.raises(FileNotFoundError):
        load_script(tmp_path / 'missing.fountain')


class TestIndentedTitleKey:
    def test_indented_first_title_key_is_read_not_a_crash(self):
        script = parse_script('    Title: Test\n\nINT. A - DAY\n')
        assert script.meta == {'title': 'Test'} and script.scenes[0].heading == 'INT. A - DAY'

    def test_later_indented_lines_still_continue_the_value(self):
        assert parse_script('  Title: A\n   B\n\nINT. A - DAY\n').meta == {'title': 'A\nB'}
