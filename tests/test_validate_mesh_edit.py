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
"""Tests for deda.core.validate._mesh_edit."""
import numpy as np
import pytest
from pxr import Gf, Sdf, UsdGeom

from deda.core.validate._mesh_edit import (EditRefusedError, TimeSampledError, delete_faces, remove_unused_points,
                                           weld_points)
from _validate_stages import blend_shape_stage, strip_stage


def _get(mesh, name):
    return np.asarray(mesh.GetPrim().GetAttribute(name).Get())


class TestDeleteFaces:
    def test_delete_faces_remaps_facevarying_uniform_and_subsets(self):
        stage, mesh = strip_stage()
        assert delete_faces(mesh, [1]) == 1
        assert _get(mesh, 'faceVertexCounts').tolist() == [4, 4]
        assert _get(mesh, 'faceVertexIndices').tolist() == [0, 1, 5, 4, 2, 3, 7, 6]
        assert _get(mesh, 'primvars:faceId').tolist() == [10, 12]
        subset = UsdGeom.Subset(stage.GetPrimAtPath('/Strip/mid'))
        assert list(subset.GetIndicesAttr().Get()) == [1]

    def test_delete_faces_remaps_indexed_primvar_indices_not_values(self):
        _, mesh = strip_stage()
        delete_faces(mesh, [0])
        assert len(_get(mesh, 'primvars:st')) == 4
        indices = _get(mesh, 'primvars:st:indices')
        assert len(indices) == 8 and indices.max() < 4

    def test_delete_faces_leaves_vertex_primvars_and_points(self):
        _, mesh = strip_stage()
        delete_faces(mesh, [0, 2])
        assert len(_get(mesh, 'points')) == 8 and len(_get(mesh, 'primvars:ptId')) == 8

    def test_delete_faces_leaves_wrong_sized_primvar_unchanged(self, caplog):
        _, mesh = strip_stage()
        UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('bad', Sdf.ValueTypeNames.IntArray, UsdGeom.Tokens.uniform).Set(
            [1, 2])
        delete_faces(mesh, [0])
        assert _get(mesh, 'primvars:bad').tolist() == [1, 2]
        assert 'primvars:bad has 2 values for 3 elements' in caplog.text

    def test_delete_faces_empties_subset_and_ignores_bad_ids(self):
        stage, mesh = strip_stage()
        assert delete_faces(mesh, [1, 2, 7, -1]) == 2
        assert list(UsdGeom.Subset(stage.GetPrimAtPath('/Strip/mid')).GetIndicesAttr().Get()) == []
        assert delete_faces(mesh, []) == 0

    def test_delete_faces_time_sampled_raises_without_writing(self):
        _, mesh = strip_stage()
        mesh.GetFaceVertexIndicesAttr().Set([0, 1, 5, 4, 1, 2, 6, 5, 2, 3, 7, 6], 1.0)
        with pytest.raises(TimeSampledError, match='/Strip'):
            delete_faces(mesh, [0])
        assert _get(mesh, 'faceVertexCounts').tolist() == [4, 4, 4]


class TestPoints:
    def test_remove_unused_points_slices_skin_primvars_with_element_size(self):
        _, mesh = strip_stage()
        delete_faces(mesh, [2])                       # points 3 and 7 become unused
        assert remove_unused_points(mesh) == 2
        assert len(_get(mesh, 'points')) == 6
        assert _get(mesh, 'primvars:ptId').tolist() == [0, 1, 2, 4, 5, 6]
        assert len(_get(mesh, 'primvars:skel:jointIndices')) == 12
        assert len(_get(mesh, 'primvars:skel:jointWeights')) == 12
        assert _get(mesh, 'faceVertexIndices').tolist() == [0, 1, 4, 3, 1, 2, 5, 4]
        assert np.allclose(_get(mesh, 'extent'), [[0, 0, 0], [2, 1, 0]])

    def test_remove_unused_points_noop_returns_zero(self):
        _, mesh = strip_stage()
        assert remove_unused_points(mesh) == 0

    def test_remove_unused_points_remaps_indexed_vertex_primvar(self):
        _, mesh = strip_stage()
        pv = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('col', Sdf.ValueTypeNames.Color3fArray, UsdGeom.Tokens.vertex)
        pv.Set([Gf.Vec3f(1, 0, 0), Gf.Vec3f(0, 1, 0)])
        pv.SetIndices([0, 1] * 4)
        delete_faces(mesh, [2])
        remove_unused_points(mesh)
        assert _get(mesh, 'primvars:col:indices').tolist() == [0, 1, 0, 0, 1, 0]
        assert len(_get(mesh, 'primvars:col')) == 2

    def test_weld_points_merges_and_compacts(self):
        _, mesh = strip_stage()
        representative = np.arange(8)
        representative[5] = 4                         # weld point 5 onto 4
        assert weld_points(mesh, representative) == 1
        assert len(_get(mesh, 'points')) == 7
        assert _get(mesh, 'faceVertexIndices').tolist()[:4] == [0, 1, 4, 4]

    def test_remove_unused_points_time_sampled_raises(self):
        _, mesh = strip_stage()
        delete_faces(mesh, [2])
        mesh.GetPointsAttr().Set(mesh.GetPointsAttr().Get(), 1.0)
        with pytest.raises(TimeSampledError):
            remove_unused_points(mesh)

    def test_weld_refuses_time_sampled_vertex_primvar_without_writing(self):
        _, mesh = strip_stage()
        before = _get(mesh, 'faceVertexIndices').tolist()
        mesh.GetPrim().GetAttribute('primvars:ptId').Set(list(range(8)), 1.0)
        representative = np.arange(8)
        representative[5] = 4
        with pytest.raises(TimeSampledError, match='primvars:ptId'):
            weld_points(mesh, representative)
        assert _get(mesh, 'faceVertexIndices').tolist() == before


class TestRefusals:
    def test_delete_faces_refuses_time_sampled_points(self):
        _, mesh = strip_stage()
        mesh.GetPointsAttr().Set(mesh.GetPointsAttr().Get(), 1.0)
        with pytest.raises(TimeSampledError, match='points'):
            delete_faces(mesh, [0])
        assert _get(mesh, 'faceVertexCounts').tolist() == [4, 4, 4]

    def test_point_edits_refuse_blend_shape_meshes(self):
        _, mesh = blend_shape_stage()
        mesh.GetPointsAttr().Set(list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(7, 7, 7)])
        with pytest.raises(EditRefusedError, match='blend shape'):
            remove_unused_points(mesh)
        with pytest.raises(EditRefusedError, match='blend shape'):
            weld_points(mesh, np.arange(7))
        assert len(_get(mesh, 'points')) == 7
        assert issubclass(TimeSampledError, EditRefusedError)

    def test_remove_unused_points_slices_velocities(self):
        _, mesh = strip_stage()
        mesh.CreateVelocitiesAttr([Gf.Vec3f(k, 0, 0) for k in range(8)])
        mesh.CreateAccelerationsAttr([Gf.Vec3f(0, k, 0) for k in range(8)])
        delete_faces(mesh, [2])
        remove_unused_points(mesh)
        assert _get(mesh, 'velocities')[:, 0].tolist() == [0, 1, 2, 4, 5, 6]
        assert _get(mesh, 'accelerations')[:, 1].tolist() == [0, 1, 2, 4, 5, 6]


class TestCopilotReview:
    def test_delete_faces_remaps_hole_indices(self):
        _, mesh = strip_stage()
        mesh.CreateHoleIndicesAttr([0, 2])
        delete_faces(mesh, [0])
        assert list(mesh.GetHoleIndicesAttr().Get()) == [1]

    def test_delete_faces_refuses_time_sampled_hole_indices(self):
        _, mesh = strip_stage()
        mesh.CreateHoleIndicesAttr().Set([2], 1.0)
        with pytest.raises(TimeSampledError, match='holeIndices'):
            delete_faces(mesh, [0])

    def test_point_edits_refuse_subdivision_corners_and_creases(self):
        for attr, value in (('cornerIndices', [7]), ('creaseIndices', [6, 7])):
            _, mesh = strip_stage()
            mesh.GetPrim().GetAttribute(attr).Set(value)
            mesh.GetPointsAttr().Set(list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(9, 9, 9)])
            with pytest.raises(EditRefusedError, match='crease'):
                remove_unused_points(mesh)
            assert len(_get(mesh, 'points')) == 9

    @pytest.mark.parametrize('name', ['cornerIndices', 'creaseIndices'])
    def test_point_edits_refuse_animated_subdivision_indices(self, name):
        _, mesh = strip_stage()
        attr = mesh.GetPrim().GetAttribute(name)
        attr.Set([])
        attr.Set([6, 7], 1.0)
        mesh.GetPointsAttr().Set(list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(9, 9, 9)])
        before = _get(mesh, 'points').tolist()
        with pytest.raises(EditRefusedError):
            remove_unused_points(mesh)
        assert _get(mesh, 'points').tolist() == before

    @pytest.mark.parametrize('element_type, indices', [('point', [7]), ('edge', [6, 7])])
    def test_point_edits_refuse_point_indexed_subsets(self, element_type, indices):
        _, mesh = strip_stage()
        _point_indexed_subset(mesh, element_type).Set(indices)
        mesh.GetPointsAttr().Set([Gf.Vec3f(9, 9, 9)] + list(mesh.GetPointsAttr().Get()))
        mesh.GetFaceVertexIndicesAttr().Set([i + 1 for i in mesh.GetFaceVertexIndicesAttr().Get()])
        before = _get(mesh, 'points').tolist(), _get(mesh, 'faceVertexIndices').tolist()
        with pytest.raises(EditRefusedError, match='subset'):
            remove_unused_points(mesh)
        with pytest.raises(EditRefusedError, match='subset'):
            weld_points(mesh, np.array([0, 1, 2, 3, 4, 1, 2, 7, 8]))
        assert (_get(mesh, 'points').tolist(), _get(mesh, 'faceVertexIndices').tolist()) == before

    def test_point_edits_refuse_animated_point_subset(self):
        _, mesh = strip_stage()
        indices = _point_indexed_subset(mesh, 'point')
        indices.Clear()
        indices.Set([7], 1.0)
        mesh.GetPointsAttr().Set(list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(9, 9, 9)])
        with pytest.raises(EditRefusedError, match='subset'):
            remove_unused_points(mesh)

    def test_point_edits_allow_empty_point_subset(self):
        _, mesh = strip_stage()
        _point_indexed_subset(mesh, 'point').Set([])
        mesh.GetPointsAttr().Set(list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(9, 9, 9)])
        assert remove_unused_points(mesh) == 1

    def test_weld_refuses_animated_values_of_indexed_vertex_primvar(self):
        _, mesh = strip_stage()
        col = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('col', Sdf.ValueTypeNames.Color3fArray, 'vertex')
        col.SetIndices([0] * 8)
        col.Set([Gf.Vec3f(1, 0, 0)], 1.0)
        representative = np.arange(8)
        representative[5] = 4
        with pytest.raises(TimeSampledError, match='primvars:col'):
            weld_points(mesh, representative)

    def test_weld_deletes_collapsed_faces(self):
        _, mesh = strip_stage()
        representative = np.arange(8)
        representative[5] = 1                       # face 0 (0,1,5,4) keeps 3 corners; face 1 (1,2,6,5) keeps 3
        representative[4] = 0                       # face 0 -> (0,1,1,0): collapsed
        weld_points(mesh, representative)
        assert _get(mesh, 'faceVertexCounts').tolist() == [4, 4]

    def test_weld_refused_atomically_when_face_cleanup_would_be(self):
        _, mesh = strip_stage()
        before = _get(mesh, 'faceVertexIndices').tolist()
        mesh.GetPrim().GetAttribute('primvars:faceId').Set([10, 11, 12], 1.0)
        representative = np.arange(8)
        representative[4] = 0
        representative[5] = 1
        with pytest.raises(TimeSampledError, match='primvars:faceId'):
            weld_points(mesh, representative)
        assert _get(mesh, 'faceVertexIndices').tolist() == before


def _point_indexed_subset(mesh, element_type):
    """Add an empty subset of ``element_type`` to ``mesh`` and return its indices attribute."""
    return UsdGeom.Subset.CreateGeomSubset(mesh, 'sel', element_type, []).GetIndicesAttr()
