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
"""Tests for the material checks."""
from pxr import UsdGeom, UsdShade

from deda.core.validate import Severity, validate
from _validate_stages import clean_mesh_stage, instanced_stage, textured_stage


def _issues(stage, pattern):
    return validate(stage, checks=[pattern]).issues


class TestBinding:
    def test_clean_cube_material_ok(self):
        assert _issues(clean_mesh_stage(), 'material.*') == []

    def test_unbound_mesh_warned(self):
        stage = clean_mesh_stage()
        UsdShade.MaterialBindingAPI(stage.GetPrimAtPath('/Asset/Geo/Cube')).UnbindAllBindings()
        UsdGeom.Sphere.Define(stage, '/Asset/Geo/Ball')
        issues = _issues(stage, 'material.unbound')
        assert {i.prim for i in issues} == {'/Asset/Geo/Cube', '/Asset/Geo/Ball'}
        assert all(i.severity == Severity.WARNING and not i.repairable for i in issues)

    def test_guide_purpose_gprims_ignored(self):
        stage = clean_mesh_stage()
        UsdGeom.Sphere.Define(stage, '/Asset/Geo/Guide').CreatePurposeAttr(UsdGeom.Tokens.guide)
        assert _issues(stage, 'material.unbound') == []

    def test_mesh_bound_through_all_subsets_ok(self):
        stage = clean_mesh_stage()
        cube = stage.GetPrimAtPath('/Asset/Geo/Cube')
        api = UsdShade.MaterialBindingAPI(cube)
        api.UnbindAllBindings()
        material = UsdShade.Material(stage.GetPrimAtPath('/Asset/Mtl/M'))
        for name, faces in (('a', [0, 1, 2]), ('b', [3, 4, 5])):
            subset = api.CreateMaterialBindSubset(name, faces)
            UsdShade.MaterialBindingAPI.Apply(subset.GetPrim()).Bind(material)
        assert _issues(stage, 'material.unbound') == []
        UsdShade.MaterialBindingAPI(stage.GetPrimAtPath('/Asset/Geo/Cube/b')).UnbindAllBindings()
        assert [i.prim for i in _issues(stage, 'material.unbound')] == ['/Asset/Geo/Cube']

    def test_binding_on_instances_is_seen(self):
        stage = instanced_stage(3)
        material = UsdShade.Material(stage.GetPrimAtPath('/Asset/Mtl/M'))
        for i in range(3):
            UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath(f'/Asset/Inst{i}')).Bind(material)
        assert _issues(stage, 'material.unbound') == []

    def test_partly_bound_instances_reported_once_with_counts(self):
        stage = instanced_stage(3)
        material = UsdShade.Material(stage.GetPrimAtPath('/Asset/Mtl/M'))
        UsdShade.MaterialBindingAPI.Apply(stage.GetPrimAtPath('/Asset/Inst0')).Bind(material)
        [issue] = _issues(stage, 'material.unbound')
        assert issue.data == {'instances': 3, 'unbound': 2} and issue.prim.startswith('/__Prototype')

    def test_uncovered_holes_of_subdivision_mesh_ok(self):
        stage, mesh, _ = _subset_bound_cube([0, 1, 2, 3, 4])
        mesh.GetSubdivisionSchemeAttr().Set(UsdGeom.Tokens.catmullClark)
        mesh.GetHoleIndicesAttr().Set([5])
        assert _issues(stage, 'material.unbound') == []
        mesh.GetHoleIndicesAttr().Set([4])  # face 5 is rendered and unbound
        assert [i.prim for i in _issues(stage, 'material.unbound')] == ['/Asset/Geo/Cube']

    def test_uncovered_holes_of_polygonal_mesh_warned(self):
        stage, mesh, _ = _subset_bound_cube([0, 1, 2, 3, 4])
        mesh.GetSubdivisionSchemeAttr().Set(UsdGeom.Tokens.none)
        mesh.GetHoleIndicesAttr().Set([5])  # renderers need not honour holes on polygonal meshes
        assert [i.prim for i in _issues(stage, 'material.unbound')] == ['/Asset/Geo/Cube']

    def test_time_sampled_counts_and_subset_covering_every_face_ok(self):
        stage, mesh, subset = _subset_bound_cube([0, 1, 2, 3, 4, 5])
        for attr in (mesh.GetFaceVertexCountsAttr(), subset.GetIndicesAttr()):
            value = attr.Get()
            attr.Clear()
            attr.Set(value, 1.0)
        assert _issues(stage, 'material.unbound') == []

    def test_bound_subsets_must_cover_every_face(self):
        stage = clean_mesh_stage()
        cube = stage.GetPrimAtPath('/Asset/Geo/Cube')
        api = UsdShade.MaterialBindingAPI(cube)
        api.UnbindAllBindings()
        subset = api.CreateMaterialBindSubset('top', [0])
        UsdShade.MaterialBindingAPI.Apply(subset.GetPrim()).Bind(UsdShade.Material(stage.GetPrimAtPath('/Asset/Mtl/M')))
        assert [i.prim for i in _issues(stage, 'material.unbound')] == ['/Asset/Geo/Cube']

    def test_instanced_prototype_reported_once(self):
        stage = instanced_stage(4)
        assert [i.prim.startswith('/__Prototype') for i in _issues(stage, 'material.unbound')] == [True]


class TestTextures:
    def test_existing_texture_file_ok(self, tmp_path):
        stage = textured_stage(tmp_path / 'a.usda')
        assert _issues(stage, 'material.*') == []

    def test_missing_texture_file_error(self, tmp_path):
        stage = textured_stage(tmp_path / 'a.usda', 'gone.png', write_texture=False)
        [issue] = _issues(stage, 'material.textures')
        assert issue.severity == Severity.ERROR and issue.prim == '/Asset/Mtl/M/Tex'
        assert issue.data == {'file': 'gone.png'} and 'gone.png' in issue.message

    def test_unauthored_texture_file_error(self, tmp_path):
        stage = textured_stage(tmp_path / 'a.usda')
        stage.GetPrimAtPath('/Asset/Mtl/M/Tex').RemoveProperty('inputs:file')
        [issue] = _issues(stage, 'material.textures')
        assert issue.data == {'file': ''} and 'no file' in issue.message

    def test_udim_texture_skipped(self, tmp_path):
        stage = textured_stage(tmp_path / 'a.usda', 'tex.<UDIM>.png', write_texture=False)
        assert _issues(stage, 'material.textures') == []


def _subset_bound_cube(faces):
    """The clean cube with its only binding on one subset of ``faces``: (stage, mesh, subset)."""
    stage = clean_mesh_stage()
    prim = stage.GetPrimAtPath('/Asset/Geo/Cube')
    api = UsdShade.MaterialBindingAPI(prim)
    api.UnbindAllBindings()
    subset = api.CreateMaterialBindSubset('a', faces)
    UsdShade.MaterialBindingAPI.Apply(subset.GetPrim()).Bind(UsdShade.Material(stage.GetPrimAtPath('/Asset/Mtl/M')))
    return stage, UsdGeom.Mesh(prim), subset
