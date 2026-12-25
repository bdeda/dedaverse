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
"""Tests for deda.core.validate._geom."""
import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

from deda.core.validate._geom import (MeshData, bbox_diagonal, face_areas, face_edges, is_time_sampled,
                                      mesh_primvars, primvar_expected_size, read_attr, topology_ok,
                                      traverse_meshes, uv_primvars)
from _validate_stages import clean_mesh_stage, instanced_stage


def _md(points, counts, indices):
    return MeshData(np.asarray(points, float), np.asarray(counts, np.int64), np.asarray(indices, np.int64))


class TestMeshData:
    def test_from_mesh_reads_arrays(self):
        stage = clean_mesh_stage()
        md = MeshData.from_mesh(UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube')))
        assert md.num_points == 8 and md.num_faces == 6 and len(md.indices) == 24
        assert md.face_starts.tolist() == [0, 4, 8, 12, 16, 20]
        assert md.points.dtype == np.float64 and md.points.shape == (8, 3)

    def test_from_mesh_missing_arrays_are_empty(self):
        stage = Usd.Stage.CreateInMemory()
        md = MeshData.from_mesh(UsdGeom.Mesh.Define(stage, '/M'))
        assert md.num_points == 0 and md.num_faces == 0 and md.points.shape == (0, 3)

    def test_face_areas_unit_quad_and_degenerate(self):
        md = _md([[0, 0, 0], [1, 0, 0], [1, 1, 0], [0, 1, 0], [2, 0, 0]], [4, 3], [0, 1, 2, 3, 0, 1, 4])
        assert np.allclose(face_areas(md), [1.0, 0.0])

    def test_face_areas_short_face_is_zero(self):
        md = _md([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [2, 3], [0, 1, 0, 1, 2])
        assert np.allclose(face_areas(md), [0.0, 0.5])

    def test_face_edges_sorted_pairs(self):
        md = _md([[0, 0, 0], [1, 0, 0], [0, 1, 0]], [3], [2, 0, 1])
        assert sorted(map(tuple, face_edges(md).tolist())) == [(0, 1), (0, 2), (1, 2)]

    def test_bbox_diagonal_empty_is_zero(self):
        assert bbox_diagonal(np.zeros((0, 3))) == 0.0
        assert np.isclose(bbox_diagonal(np.array([[0, 0, 0], [3, 4, 0]], float)), 5.0)

    def test_topology_ok(self):
        assert topology_ok(_md([[0, 0, 0]] * 3, [3], [0, 1, 2]))
        assert not topology_ok(_md([[0, 0, 0]] * 3, [3], [0, 1, 3]))      # out of range
        assert not topology_ok(_md([[0, 0, 0]] * 3, [3], [0, 1]))         # count mismatch
        assert not topology_ok(_md([[0, 0, 0]] * 3, [2], [0, 1]))         # short face
        assert not topology_ok(_md(np.zeros((0, 3)), [], []))             # empty


class TestAttributes:
    def test_read_attr_falls_back_to_first_time_sample(self):
        stage = Usd.Stage.CreateInMemory()
        attr = stage.DefinePrim('/P').CreateAttribute('x', Sdf.ValueTypeNames.Int)
        assert read_attr(attr) is None and not is_time_sampled(attr)
        attr.Set(5, 3.0)
        attr.Set(7, 1.0)
        assert read_attr(attr) == 7 and is_time_sampled(attr)
        attr.Set(9)
        assert read_attr(attr) == 9

    def test_primvar_expected_size_by_interpolation(self):
        md = _md([[0, 0, 0]] * 5, [3, 4], [0, 1, 2, 0, 1, 2, 3])
        assert [primvar_expected_size(i, md) for i in
                ('constant', 'uniform', 'vertex', 'varying', 'faceVarying', 'bogus')] == [1, 2, 5, 5, 7, None]

    def test_mesh_primvars_includes_normals_attr(self):
        stage = clean_mesh_stage()
        mesh = UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube'))
        pvs = {p.name: p for p in mesh_primvars(mesh)}
        assert set(pvs) == {'normals', 'st'}
        assert pvs['normals'].interpolation == 'faceVarying' and pvs['normals'].indices_attr is None
        assert pvs['st'].values_attr.GetName() == 'primvars:st' and pvs['st'].element_size == 1

    def test_mesh_primvars_prefers_primvars_normals(self):
        stage = clean_mesh_stage()
        mesh = UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube'))
        pv = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('normals', Sdf.ValueTypeNames.Normal3fArray, 'vertex')
        pv.Set([Gf.Vec3f(0, 0, 1)] * 8)
        pv.SetIndices([0] * 8)
        normals = [p for p in mesh_primvars(mesh) if p.name == 'normals']
        assert len(normals) == 1 and normals[0].values_attr.GetName() == 'primvars:normals'
        assert normals[0].interpolation == 'vertex' and normals[0].indices_attr is not None

    def test_uv_primvars_by_role_and_name(self):
        stage = clean_mesh_stage()
        mesh = UsdGeom.Mesh(stage.GetPrimAtPath('/Asset/Geo/Cube'))
        api = UsdGeom.PrimvarsAPI(mesh)
        api.CreatePrimvar('uv1', Sdf.ValueTypeNames.Float2Array, 'vertex').Set([(0, 0)] * 8)
        api.CreatePrimvar('lightmap', Sdf.ValueTypeNames.TexCoord2fArray, 'vertex').Set([(0, 0)] * 8)
        api.CreatePrimvar('offset', Sdf.ValueTypeNames.Float2Array, 'vertex').Set([(0, 0)] * 8)
        api.CreatePrimvar('st3', Sdf.ValueTypeNames.Float3Array, 'vertex').Set([(0, 0, 0)] * 8)
        assert sorted(p.name for p in uv_primvars(mesh)) == ['lightmap', 'st', 'uv1']


class TestTraverse:
    def test_traverse_meshes_yields_prototype_once(self):
        paths = [str(m.GetPath()) for m in traverse_meshes(instanced_stage())]
        assert len(paths) == 2 and '/Asset/Geo/Cube' in paths
        assert any(p.startswith('/__Prototype') for p in paths)

    def test_traverse_meshes_skips_inactive(self):
        stage = clean_mesh_stage()
        stage.GetPrimAtPath('/Asset/Geo').SetActive(False)
        assert list(traverse_meshes(stage)) == []
