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
"""Tests for deda.plugins.storyboard._sketch."""
import json

import pytest

from deda.plugins.storyboard import (CutFormatError, PlateSketch, SketchHistory, SketchLayer, SketchStroke, add_layer,
                                     add_stroke, load_sketch, move_layer, new_sketch, next_layer_name, remove_layer,
                                     replace_layer, scale_layer, sketch_to_json)

STROKE = SketchStroke(points=((1, 2, 3), (4, 5, 6)), color='#c0392b')


def make_sketch(*ids) -> PlateSketch:
    return PlateSketch(width=200, height=100, plate_file='a.png',
                       layers=tuple(SketchLayer(id=item, name=item) for item in ids))


class TestValues:
    @pytest.mark.parametrize('kwargs', [{'points': ()}, {'points': ((1, 2),)}, {'points': ((1, 2, 0),)},
                                        {'points': ((float('nan'), 2, 1),)}, {'points': ((1, 2, 1),), 'color': 'red'}])
    def test_stroke_rejects_bad_values(self, kwargs):
        with pytest.raises(ValueError):
            SketchStroke(**kwargs)

    @pytest.mark.parametrize('kwargs', [{'id': ''}, {'opacity': 1.1}, {'scale': 0}, {'x': float('inf')},
                                        {'file': 'a.png'}])
    def test_layer_rejects_bad_values(self, kwargs):
        with pytest.raises(ValueError):
            SketchLayer(**{'id': 'a', 'name': 'a', **kwargs})

    @pytest.mark.parametrize('kwargs', [{'width': 0}, {'height': 1.5}, {'width': True}, {'width': 99999},
                                        {'plate_opacity': -1}])
    def test_sketch_rejects_bad_values(self, kwargs):
        with pytest.raises(ValueError):
            PlateSketch(**{'width': 10, 'height': 10, 'plate_file': 'a.png', **kwargs})

    def test_sketch_rejects_repeated_layer_ids(self):
        with pytest.raises(ValueError):
            make_sketch('a', 'a')

    def test_is_empty_until_something_is_drawn_or_placed(self):
        sketch = new_sketch('a.png', 20, 10)
        assert sketch.is_empty and [layer.name for layer in sketch.layers] == ['Sketch 1']
        assert not add_stroke(sketch, sketch.layers[0].id, STROKE).is_empty
        assert not add_layer(sketch, SketchLayer(id='i', name='i', file='b.png', width=1, height=1)).is_empty


class TestFile:
    def test_round_trip(self, tmp_path):
        sketch = add_stroke(make_sketch('a', 'b'), 'b', STROKE)
        sketch = add_layer(sketch, SketchLayer(id='i', name='Ref', file='b.png', width=3, height=2, visible=False))
        path = tmp_path / 's.json'
        path.write_text(sketch_to_json(sketch), encoding='utf-8')
        assert load_sketch(path) == sketch

    @pytest.mark.parametrize('text', ['{', '[]', '{}', '{"width": 1, "height": 1, "plate_file": "a", "layers": [1]}'])
    def test_bad_files_raise_format_errors(self, tmp_path, text):
        path = tmp_path / 's.json'
        path.write_text(text, encoding='utf-8')
        with pytest.raises(CutFormatError):
            load_sketch(path)

    def test_defaults_fill_missing_fields(self):
        sketch = PlateSketch.from_dict({'width': 4, 'height': 4, 'plate_file': 'a.png',
                                        'layers': [{'id': 'x', 'name': 'X', 'strokes': [{'points': [[0, 0, 1]]}]}]})
        assert sketch.layers[0].scale == 1.0 and not sketch.layers[0].strokes[0].erase
        assert json.loads(sketch_to_json(sketch))['plate_visible'] is True


class TestEdits:
    def test_add_layer_on_top_or_above(self):
        sketch = make_sketch('a', 'b')
        new = SketchLayer(id='n', name='n')
        assert [layer.id for layer in add_layer(sketch, new).layers] == ['a', 'b', 'n']
        assert [layer.id for layer in add_layer(sketch, new, above='a').layers] == ['a', 'n', 'b']
        assert [layer.id for layer in sketch.layers] == ['a', 'b']

    def test_move_layer_stops_at_the_ends(self):
        sketch = make_sketch('a', 'b', 'c')
        assert [layer.id for layer in move_layer(sketch, 'a', 1).layers] == ['b', 'a', 'c']
        assert [layer.id for layer in move_layer(sketch, 'a', -1).layers] == ['a', 'b', 'c']
        assert [layer.id for layer in move_layer(sketch, 'a', 9).layers] == ['b', 'c', 'a']

    def test_remove_and_replace(self):
        sketch = make_sketch('a', 'b')
        assert [layer.id for layer in remove_layer(sketch, 'a').layers] == ['b']
        assert replace_layer(sketch, 'a', opacity=0.5).get_layer('a').opacity == 0.5
        for edit in (lambda: remove_layer(sketch, 'x'), lambda: replace_layer(sketch, 'x', name='n')):
            with pytest.raises(KeyError):
                edit()

    def test_edits_share_what_did_not_change(self):
        sketch = add_stroke(make_sketch('a', 'b'), 'a', STROKE)
        assert add_stroke(sketch, 'b', STROKE).get_layer('a') is sketch.get_layer('a')

    def test_scale_keeps_the_centre(self):
        layer = scale_layer(make_sketch('a'), 'a', 2.0).get_layer('a')
        assert (layer.x + 100 * layer.scale, layer.y + 50 * layer.scale) == (100, 50)
        image = add_layer(make_sketch(), SketchLayer(id='i', name='i', file='b.png', width=40, height=20, x=10))
        layer = scale_layer(image, 'i', 0.5).get_layer('i')
        assert (layer.x + 20 * layer.scale, layer.y + 10 * layer.scale) == (30, 10)

    def test_next_layer_name_fills_gaps(self):
        sketch = make_sketch('Sketch 1', 'Sketch 3')
        assert next_layer_name(sketch) == 'Sketch 2'
        assert next_layer_name(sketch, 'Image') == 'Image 1'


class TestHistory:
    def test_undo_and_redo(self):
        first, second = make_sketch('a'), make_sketch('a', 'b')
        history = SketchHistory(first)
        assert not history.can_undo and not history.can_redo
        history.commit(second)
        assert history.undo() is first and history.can_redo
        assert history.redo() is second and history.can_undo

    def test_limits_raise(self):
        history = SketchHistory(make_sketch())
        for step in (history.undo, history.redo):
            with pytest.raises(IndexError):
                step()
        with pytest.raises(ValueError):
            SketchHistory(make_sketch(), limit=0)

    def test_commit_after_undo_drops_redo(self):
        history = SketchHistory(make_sketch('a'))
        history.commit(make_sketch('b'))
        history.undo()
        history.commit(make_sketch('c'))
        assert not history.can_redo and history.current.layers[0].id == 'c'

    def test_same_tag_is_one_step_until_ended(self):
        start = make_sketch('a')
        history = SketchHistory(start)
        for opacity in (0.9, 0.5):
            history.commit(replace_layer(start, 'a', opacity=opacity), 'opacity')
        history.end_merge()
        history.commit(replace_layer(start, 'a', opacity=0.1), 'opacity')
        assert history.undo().layers[0].opacity == 0.5
        assert history.undo() is start

    def test_tag_does_not_merge_across_an_undo(self):
        start = make_sketch('a')
        history = SketchHistory(start)
        history.commit(replace_layer(start, 'a', opacity=0.5), 'opacity')
        history.undo()
        history.commit(replace_layer(start, 'a', opacity=0.2), 'opacity')
        assert history.undo() is start

    def test_old_steps_are_dropped(self):
        history = SketchHistory(make_sketch('0'), limit=2)
        for name in '123':
            history.commit(make_sketch(name))
        history.undo()
        assert history.undo().layers[0].id == '1' and not history.can_undo
