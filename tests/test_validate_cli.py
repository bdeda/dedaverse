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
"""Tests for the ``dedaverse validate`` command."""
import json
import runpy
from unittest.mock import patch

import pytest
from click.testing import CliRunner
from pxr import Gf, UsdGeom

from deda.core.validate._cli import validate_command
from _validate_stages import clean_mesh_stage


def _write(stage, path):
    stage.GetRootLayer().Export(str(path))
    return path


@pytest.fixture
def clean(tmp_path):
    return _write(clean_mesh_stage(), tmp_path / 'clean.usda')


@pytest.fixture
def broken(tmp_path):
    """Clean cube plus an out-of-range face (error, repairable)."""
    stage = clean_mesh_stage()
    mesh = UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube'))
    mesh.GetFaceVertexCountsAttr().Set([4] * 6 + [3])
    mesh.GetFaceVertexIndicesAttr().Set(list(mesh.GetFaceVertexIndicesAttr().Get()) + [0, 1, 99])
    st = UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st')
    st.Set(list(st.Get()) + [(0, 0), (1, 0), (0, 1)])
    mesh.GetNormalsAttr().Set(list(mesh.GetNormalsAttr().Get()) + [Gf.Vec3f(0, 0, 1)] * 3)
    return _write(stage, tmp_path / 'broken.usda')


@pytest.fixture
def warned(tmp_path):
    """Clean cube plus a sphere with no material (warning only)."""
    stage = clean_mesh_stage()
    UsdGeom.Sphere.Define(stage, '/Asset/Geo/Ball')
    return _write(stage, tmp_path / 'warned.usda')


def _run(*args):
    return CliRunner().invoke(validate_command, [str(a) for a in args])


class TestValidateCommand:
    def test_clean_file_exits_zero_and_prints_summary(self, clean):
        result = _run(clean)
        assert result.exit_code == 0 and '0 errors, 0 warnings' in result.output and str(clean) in result.output

    def test_broken_file_exits_one(self, broken):
        result = _run(broken)
        assert result.exit_code == 1 and 'mesh.topology' in result.output

    def test_warnings_pass_unless_strict(self, warned):
        assert _run(warned).exit_code == 0
        assert _run(warned, '--strict').exit_code == 1

    def test_profile_and_check_options(self, clean):
        result = _run(clean, '--profile', 'godot', '--check', 'stage.*')
        assert result.exit_code == 0 and '[godot]' in result.output
        assert _run(clean, '--profile', 'cryengine').exit_code == 2

    def test_unknown_check_pattern_is_usage_error(self, clean):
        result = _run(clean, '--check', 'nope.*')
        assert result.exit_code == 2 and 'error:' in result.output

    def test_json_report(self, clean, broken, tmp_path):
        out = tmp_path / 'r.json'
        assert _run(clean, broken, '--json', out).exit_code == 1
        reports = json.loads(out.read_text())['reports']
        assert [r['counts']['error'] > 0 for r in reports] == [False, True]

    def test_repair_writes_copy_and_exits_zero_when_fixed(self, broken, tmp_path):
        out = tmp_path / 'r.json'
        result = _run(broken, '--repair', '--json', out)
        assert result.exit_code == 0
        assert (tmp_path / 'broken.repaired.usda').is_file()
        assert 'repaired mesh.topology: 1' in result.output and 'broken.repaired.usda' in result.output
        assert json.loads(out.read_text())['reports'][0]['repaired'] == {'mesh.topology': 1}

    def test_repair_output_and_overwrite(self, broken, tmp_path):
        target = tmp_path / 'fixed.usda'
        assert _run(broken, '--repair', '--output', target).exit_code == 0
        assert _run(broken, '--repair', '--output', target).exit_code == 2
        assert _run(broken, '--repair', '--output', target, '--overwrite').exit_code == 0

    def test_repair_include_appearance(self, clean, tmp_path):
        stage = clean_mesh_stage()
        UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube')).GetNormalsAttr().Clear()
        src = _write(stage, tmp_path / 'n.usda')
        result = _run(src, '--repair', '--include-appearance', 'mesh.normals_compute')
        assert 'repaired mesh.normals_compute: 1' in result.output

    def test_repair_prints_notes(self, tmp_path):
        stage = clean_mesh_stage()
        vset = stage.GetPrimAtPath('/Asset').GetVariantSets().AddVariantSet('lod')
        vset.AddVariant('a')
        vset.AddVariant('b')
        vset.SetVariantSelection('a')
        result = _run(_write(stage, tmp_path / 'v.usda'), '--repair')
        assert 'note: ' in result.output and 'lod' in result.output

    def test_json_cannot_overwrite_input_or_repaired_file(self, broken, tmp_path):
        before = broken.read_bytes()
        assert _run(broken, '--json', broken).exit_code == 2
        assert broken.read_bytes() == before
        repaired = tmp_path / 'broken.repaired.usda'
        assert _run(broken, '--repair', '--json', repaired).exit_code == 2
        assert not repaired.exists()
        assert _run(broken, '--repair', '--output', tmp_path / 'o.usda', '--json', tmp_path / 'o.usda').exit_code == 2

    def test_json_cannot_overwrite_hard_linked_asset(self, broken, tmp_path):
        link = tmp_path / 'report.json'
        link.hardlink_to(broken)
        before = broken.read_bytes()
        assert _run(broken, '--json', link).exit_code == 2
        assert broken.read_bytes() == before

    def test_json_cannot_overwrite_hard_linked_repair_output(self, broken, tmp_path):
        repaired = tmp_path / 'broken.repaired.usda'
        repaired.write_text('existing')
        link = tmp_path / 'report.json'
        link.hardlink_to(repaired)
        assert _run(broken, '--repair', '--overwrite', '--json', link).exit_code == 2
        assert repaired.read_text() == 'existing'

    def test_usage_errors(self, clean, broken, tmp_path):
        assert _run(clean, broken, '--repair', '--output', tmp_path / 'x.usda').exit_code == 2
        assert _run(clean, '--overwrite').exit_code == 2
        assert _run(clean, '--output', tmp_path / 'x.usda').exit_code == 2
        assert _run(clean, '--include-appearance', 'mesh.normals_compute').exit_code == 2
        assert _run(tmp_path / 'missing.usda').exit_code == 2

    def test_unreadable_file_is_usage_error(self, tmp_path):
        bad = tmp_path / 'bad.usda'
        bad.write_text('not usd at all')
        result = _run(bad)
        assert result.exit_code == 2 and 'error: cannot open' in result.output

    def test_registered_on_dedaverse_group(self):
        from dedaverse.__main__ import dedaverse  # pylint: disable=import-outside-toplevel
        result = CliRunner().invoke(dedaverse, ['validate', '--help'])
        assert result.exit_code == 0 and '--repair' in result.output

    def test_python_dash_m_entry(self, clean):
        with patch('sys.argv', ['python -m deda.core.validate', str(clean)]):
            with pytest.raises(SystemExit) as exit_info:
                runpy.run_module('deda.core.validate', run_name='__main__')
        assert exit_info.value.code == 0
