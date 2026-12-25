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
"""Tests for deda.core.validate.repair()."""
import logging
import zipfile
from unittest.mock import patch

import pytest
from pxr import Gf, Sdf, Usd, UsdGeom, UsdShade, UsdUtils

from deda.core.validate import Severity, repair, validate
from deda.core.validate._runner import _localize_assets, default_repair_output
from _validate_stages import clean_mesh_stage, instanced_stage, textured_stage


def _break_cube(mesh):
    """Add a zero-area triangle and an unused point."""
    mesh.GetPointsAttr().Set(list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(9, 9, 9)])
    mesh.GetFaceVertexCountsAttr().Set(list(mesh.GetFaceVertexCountsAttr().Get()) + [3])
    mesh.GetFaceVertexIndicesAttr().Set(list(mesh.GetFaceVertexIndicesAttr().Get()) + [0, 1, 1])
    st = UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st')
    st.Set(list(st.Get()) + [Gf.Vec2f(0, 0), Gf.Vec2f(1, 0), Gf.Vec2f(0, 1)])
    mesh.GetNormalsAttr().Set(list(mesh.GetNormalsAttr().Get()) + [Gf.Vec3f(0, 0, 1)] * 3)


def write_broken_usda(tmp_path, name='broken.usda'):
    """The clean cube with a degenerate face, an unused point and no stage metadata, saved to disk."""
    stage = clean_mesh_stage()
    _break_cube(UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube')))
    layer = stage.GetRootLayer()
    layer.pseudoRoot.ClearInfo('upAxis')
    layer.pseudoRoot.ClearInfo('metersPerUnit')
    path = tmp_path / name
    layer.Export(str(path))
    return path


class TestRepair:
    def test_default_repair_output(self, tmp_path):
        assert default_repair_output(tmp_path / 'a.usdz') == tmp_path / 'a.repaired.usdz'

    def test_repair_writes_copy_and_leaves_source_byte_identical(self, tmp_path):
        src = write_broken_usda(tmp_path)
        before = src.read_bytes()
        result = repair(src)
        assert src.read_bytes() == before
        assert result.output == tmp_path / 'broken.repaired.usda' and result.output.is_file()
        assert result.repaired.keys() >= {'mesh.degenerate_faces', 'mesh.unused_vertices', 'stage.metadata'}
        assert not [i for i in result.after.issues if i.check in result.repaired]
        assert result.before.counts()['warning'] >= 3

    def test_repair_refuses_output_equal_to_source(self, tmp_path):
        src = write_broken_usda(tmp_path)
        with pytest.raises(ValueError, match='source'):
            repair(src, src)

    def test_repair_refuses_existing_output_unless_overwrite(self, tmp_path):
        src = write_broken_usda(tmp_path)
        out = tmp_path / 'out.usda'
        out.write_text('#usda 1.0\n')
        with pytest.raises(FileExistsError):
            repair(src, out)
        assert repair(src, out, overwrite=True).output == out

    def test_repair_is_idempotent(self, tmp_path):
        first = repair(write_broken_usda(tmp_path))
        second = repair(first.output, tmp_path / 'again.usda')
        assert second.repaired == {}

    def test_appearance_repair_needs_include(self, tmp_path):
        stage = clean_mesh_stage()
        UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube')).GetNormalsAttr().Clear()
        src = tmp_path / 'n.usda'
        stage.GetRootLayer().Export(str(src))
        assert 'mesh.normals_compute' not in repair(src).repaired
        result = repair(src, tmp_path / 'b.usda', include_appearance=['mesh.normals_compute'])
        assert result.repaired == {'mesh.normals_compute': 1}
        assert not [i for i in result.after.issues if i.check == 'mesh.normals']

    def test_repair_unknown_include_appearance_raises(self, tmp_path):
        with pytest.raises(ValueError, match='mesh.nope'):
            repair(write_broken_usda(tmp_path), include_appearance=['mesh.nope'])

    def test_repair_respects_check_selection(self, tmp_path):
        result = repair(write_broken_usda(tmp_path), checks=['stage.*'])
        assert result.repaired == {'stage.metadata': 2} and result.after.checks_run == result.before.checks_run

    def test_repair_fixes_instanced_prototype(self, tmp_path):
        stage = instanced_stage(3)
        _break_cube(UsdGeom.Mesh(stage.GetPrimAtPath('/Proto/Cube')))
        src = tmp_path / 'inst.usda'
        stage.GetRootLayer().Export(str(src))
        result = repair(src, checks=['mesh.*'])
        assert result.repaired.get('mesh.degenerate_faces') == 1
        assert not [i for i in result.after.issues if i.check == 'mesh.degenerate_faces']
        out = Usd.Stage.Open(str(result.output))
        assert len(out.GetPrimAtPath('/Asset/Inst2').GetPrototype().GetChild('Cube')
                   .GetAttribute('faceVertexCounts').Get()) == 6

    def test_repair_skips_time_sampled_mesh_with_warning(self, tmp_path, caplog):
        stage = clean_mesh_stage()
        mesh = UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube'))
        _break_cube(mesh)
        mesh.GetFaceVertexIndicesAttr().Set(mesh.GetFaceVertexIndicesAttr().Get(), 1.0)
        mesh.GetPointsAttr().Set(mesh.GetPointsAttr().Get(), 1.0)
        src = tmp_path / 'anim.usda'
        stage.GetRootLayer().Export(str(src))
        with caplog.at_level(logging.WARNING):
            result = repair(src, checks=['mesh.*'])
        assert 'time-sampled' in caplog.text
        assert 'mesh.degenerate_faces' not in result.repaired
        assert any(i.check == 'mesh.degenerate_faces' for i in result.after.issues)

    def test_repair_usda_keeps_relative_texture_paths(self, tmp_path):
        stage = textured_stage(tmp_path / 'a.usda')
        _break_cube(UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube')))
        stage.Save()
        out = repair(tmp_path / 'a.usda', tmp_path / 'sub' / 'b.usda').output
        repaired = Usd.Stage.Open(str(out))
        tex = UsdShade.Shader(repaired.GetPrimAtPath('/Asset/Mtl/M/Tex'))
        assert tex.GetInput('file').Get().path == '../tex.png'
        assert validate(out, checks=['material.textures']).issues == []

    def test_repair_usdz_keeps_textures(self, tmp_path):
        (tmp_path / 'src').mkdir()
        stage = textured_stage(tmp_path / 'src' / 'a.usda')
        _break_cube(UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube')))
        stage.Save()
        package = tmp_path / 'a.usdz'
        assert UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(tmp_path / 'src' / 'a.usda')), str(package))
        result = repair(package)
        names = zipfile.ZipFile(result.output).namelist()
        assert result.output == tmp_path / 'a.repaired.usdz'
        assert any(n.endswith('tex.png') for n in names) and not any(n.endswith('.usdz') for n in names)
        assert 'mesh.degenerate_faces' in result.repaired
        errors = [i for i in validate(result.output, checks=['material.textures', 'usd.builtin']).issues
                  if i.severity == Severity.ERROR]
        assert errors == []

    def test_repair_usdz_overwrite_and_package_failure(self, tmp_path):
        (tmp_path / 'src').mkdir()
        textured_stage(tmp_path / 'src' / 'a.usda')
        package = tmp_path / 'a.usdz'
        UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(tmp_path / 'src' / 'a.usda')), str(package))
        out = tmp_path / 'b.usdz'
        out.write_bytes(b'old')
        assert zipfile.is_zipfile(repair(package, out, overwrite=True).output)
        with patch('deda.core.validate._runner.UsdUtils.CreateNewUsdzPackage', return_value=False):
            with pytest.raises(RuntimeError, match='USDZ'):
                repair(package, tmp_path / 'c.usdz')


class TestLocalize:
    def test_nested_package_paths_left_alone(self, tmp_path):
        layer = Sdf.Layer.CreateAnonymous('.usda')
        prim = Sdf.PrimSpec(layer, 'A', Sdf.SpecifierDef)
        attr = Sdf.AttributeSpec(prim, 'file', Sdf.ValueTypeNames.Asset)
        attr.default = Sdf.AssetPath('/x/a.usdz[inner.usdz[t.png]]')
        _localize_assets(layer, tmp_path / 'out.usda', None)
        assert attr.default.path == '/x/a.usdz[inner.usdz[t.png]]'

    def test_package_member_outside_output_is_not_extracted(self, tmp_path, caplog):
        package = tmp_path / 'evil.usdz'
        with zipfile.ZipFile(package, 'w') as archive:
            archive.writestr('../../escaped.png', b'x')
        out = tmp_path / 'deep' / 'er' / 'out.usda'
        out.parent.mkdir(parents=True)
        layer = Sdf.Layer.CreateAnonymous('.usda')
        attr = Sdf.AttributeSpec(Sdf.PrimSpec(layer, 'A', Sdf.SpecifierDef), 'file', Sdf.ValueTypeNames.Asset)
        attr.default = Sdf.AssetPath(f'{package}[../../escaped.png]')
        with caplog.at_level(logging.WARNING):
            _localize_assets(layer, out, None)
        assert not list(tmp_path.rglob('escaped.png'))
        assert attr.default.path == f'{package}[../../escaped.png]' and 'outside' in caplog.text


class TestVariants:
    def test_repair_notes_flattened_variant_sets(self, tmp_path, caplog):
        stage = clean_mesh_stage()
        vset = stage.GetPrimAtPath('/Asset').GetVariantSets().AddVariantSet('lod')
        for name in ('high', 'low'):
            vset.AddVariant(name)
        vset.SetVariantSelection('high')
        src = tmp_path / 'v.usda'
        stage.GetRootLayer().Export(str(src))
        with caplog.at_level(logging.WARNING):
            result = repair(src)
        assert any('/Asset' in n and 'lod' in n and 'high' in n for n in result.notes)
        assert 'variant' in caplog.text and result.to_dict()['notes'] == result.notes
        assert repair(write_broken_usda(tmp_path)).notes == []


class TestCopilotReviewRepair:
    def test_repair_accepts_generator_of_check_patterns(self, tmp_path):
        result = repair(write_broken_usda(tmp_path), checks=(p for p in ['mesh.*']))
        assert result.before.checks_run and result.after.checks_run == result.before.checks_run
        assert 'mesh.degenerate_faces' in result.repaired

    def test_same_member_in_two_packages_extracted_separately(self, tmp_path):
        paths = []
        for name, data in (('a', b'AAAA'), ('b', b'BBBB')):
            (tmp_path / name).mkdir()
            package = tmp_path / name / 'pkg.usdz'
            with zipfile.ZipFile(package, 'w') as archive:
                archive.writestr('textures/albedo.png', data)
            paths.append(f'{package}[textures/albedo.png]')
        layer = Sdf.Layer.CreateAnonymous('.usda')
        prim = Sdf.PrimSpec(layer, 'A', Sdf.SpecifierDef)
        attrs = []
        for k, path in enumerate(paths):
            attr = Sdf.AttributeSpec(prim, f'file{k}', Sdf.ValueTypeNames.Asset)
            attr.default = Sdf.AssetPath(path)
            attrs.append(attr)
        out = tmp_path / 'out' / 'x.usda'
        out.parent.mkdir()
        _localize_assets(layer, out, None)
        resolved = [out.parent / a.default.path for a in attrs]
        assert resolved[0] != resolved[1]
        assert [r.read_bytes() for r in resolved] == [b'AAAA', b'BBBB']
