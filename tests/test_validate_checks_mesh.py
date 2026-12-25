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
"""Tests for the mesh checks."""
import dataclasses
import logging

import numpy as np
from pxr import Gf, Sdf, Usd, UsdGeom

from deda.core.validate import PROFILES, Severity, validate
from _validate_stages import blend_shape_stage, clean_mesh_stage, instanced_stage, run_repair, two_triangle_stage

CUBE = '/Asset/Geo/Cube'


def _issues(stage, pattern, profile='unreal'):
    return validate(stage, profile=profile, checks=[pattern]).issues


def _cube(stage):
    return UsdGeom.Mesh(stage.GetPrimAtPath(CUBE))


def _add_triangle(mesh, indices):
    """Append one triangle face (faceVarying st and normals kept in step)."""
    mesh.GetFaceVertexCountsAttr().Set(list(mesh.GetFaceVertexCountsAttr().Get()) + [len(indices)])
    mesh.GetFaceVertexIndicesAttr().Set(list(mesh.GetFaceVertexIndicesAttr().Get()) + list(indices))
    st = UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st')
    st.Set(list(st.Get()) + [Gf.Vec2f(0, 0), Gf.Vec2f(1, 0), Gf.Vec2f(0, 1)][:len(indices)] +
           [Gf.Vec2f(0, 0)] * max(0, len(indices) - 3))
    mesh.GetNormalsAttr().Set(list(mesh.GetNormalsAttr().Get()) + [Gf.Vec3f(0, 0, 1)] * len(indices))


class TestTopology:
    def test_clean_cube_has_no_mesh_issues(self):
        assert _issues(clean_mesh_stage(), 'mesh.*') == []

    def test_stage_without_meshes_is_clean(self):
        stage = Usd.Stage.CreateInMemory()
        stage.DefinePrim('/A', 'Xform')
        assert _issues(stage, 'mesh.*') == []

    def test_topology_out_of_range_index_reported_and_repaired(self):
        stage = clean_mesh_stage()
        _add_triangle(_cube(stage), [0, 1, 99])
        [issue] = _issues(stage, 'mesh.topology')
        assert issue.severity == Severity.ERROR and issue.repairable and issue.prim == CUBE
        assert issue.data['bad_faces'] == 1 and issue.data['first'] == [6]
        assert run_repair(stage, 'mesh.topology') == 1
        assert _issues(stage, 'mesh.*') == []

    def test_topology_short_face_repaired(self):
        stage = clean_mesh_stage()
        _add_triangle(_cube(stage), [0, 1])
        assert run_repair(stage, 'mesh.topology') == 1
        assert _issues(stage, 'mesh.topology') == []

    def test_topology_count_sum_mismatch_not_repairable(self):
        stage = clean_mesh_stage()
        _cube(stage).GetFaceVertexCountsAttr().Set([4, 4, 4, 4, 4, 5])
        [issue] = _issues(stage, 'mesh.topology')
        assert not issue.repairable and '25' in issue.message and '24' in issue.message
        assert run_repair(stage, 'mesh.topology') == 0

    def test_topology_missing_array_error(self):
        stage = clean_mesh_stage()
        _cube(stage).GetFaceVertexIndicesAttr().Clear()
        [issue] = _issues(stage, 'mesh.topology')
        assert issue.severity == Severity.ERROR and 'faceVertexIndices' in issue.message and not issue.repairable

    def test_empty_mesh_is_single_warning(self):
        stage = clean_mesh_stage()
        UsdGeom.Mesh.Define(stage, '/Asset/Geo/Empty')
        issues = [i for i in _issues(stage, 'mesh.*') if i.prim == '/Asset/Geo/Empty']
        assert [(i.check, i.severity) for i in issues] == [('mesh.topology', Severity.WARNING)]
        assert not issues[0].repairable

    def test_topology_repair_skips_time_sampled_mesh(self, caplog):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        _add_triangle(mesh, [0, 1, 99])
        mesh.GetFaceVertexIndicesAttr().Set(mesh.GetFaceVertexIndicesAttr().Get(), 1.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.topology') == 0
        assert 'time-sampled' in caplog.text and CUBE in caplog.text

    def test_instanced_prototype_reported_once(self):
        stage = instanced_stage(5)
        UsdGeom.Mesh(stage.GetPrimAtPath('/Proto/Cube')).GetFaceVertexIndicesAttr().Set([0, 1, 2] + [0] * 20 + [99])
        issues = [i for i in _issues(stage, 'mesh.topology')]
        assert len(issues) == 1 and issues[0].prim.startswith('/__Prototype')

    def test_all_points_coincident_does_not_crash(self):
        stage = clean_mesh_stage()
        _cube(stage).GetPointsAttr().Set([Gf.Vec3f(0, 0, 0)] * 8)
        report = validate(stage, checks=['mesh.*'])
        assert not any(i.check.endswith('.crashed') for i in report.issues)


class TestValues:
    def test_nonfinite_points_and_uvs(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        points = list(mesh.GetPointsAttr().Get())
        points[0] = Gf.Vec3f(float('nan'), 0, 0)
        mesh.GetPointsAttr().Set(points)
        st = UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st')
        st.Set([Gf.Vec2f(float('inf'), 0)] + list(st.Get())[1:])
        [issue] = _issues(stage, 'mesh.nonfinite')
        assert issue.severity == Severity.ERROR and set(issue.data['attributes']) == {'points', 'primvars:st'}

    def test_nonfinite_ignores_integer_and_string_primvars(self):
        stage = clean_mesh_stage()
        api = UsdGeom.PrimvarsAPI(_cube(stage))
        api.CreatePrimvar('ids', Sdf.ValueTypeNames.IntArray, 'uniform').Set([1] * 6)
        api.CreatePrimvar('tag', Sdf.ValueTypeNames.String, 'constant').Set('x')
        assert _issues(stage, 'mesh.nonfinite') == []

    def test_primvar_size_mismatch_and_bad_indices(self):
        stage = clean_mesh_stage()
        api = UsdGeom.PrimvarsAPI(_cube(stage))
        api.CreatePrimvar('short', Sdf.ValueTypeNames.FloatArray, 'uniform').Set([1.0] * 5)
        idx = api.CreatePrimvar('idx', Sdf.ValueTypeNames.FloatArray, 'vertex')
        idx.Set([1.0, 2.0])
        idx.SetIndices([0, 1, 2, 0, 1, 0, 1, 0])
        odd = api.CreatePrimvar('odd', Sdf.ValueTypeNames.FloatArray, 'vertex')
        odd.Set([1.0])
        odd.GetAttr().SetMetadata('interpolation', 'bogus')           # written by a broken exporter
        issues = {i.data['primvar']: i for i in _issues(stage, 'mesh.primvar_size')}
        assert set(issues) == {'short', 'idx', 'odd'}
        assert all(i.severity == Severity.ERROR and not i.repairable for i in issues.values())
        assert '5' in issues['short'].message and '6' in issues['short'].message

    def test_primvar_size_indexed_count_and_valid_indexed(self):
        stage = clean_mesh_stage()
        api = UsdGeom.PrimvarsAPI(_cube(stage))
        good = api.CreatePrimvar('good', Sdf.ValueTypeNames.FloatArray, 'vertex')
        good.Set([1.0, 2.0])
        good.SetIndices([0, 1] * 4)
        short = api.CreatePrimvar('shortidx', Sdf.ValueTypeNames.FloatArray, 'vertex')
        short.Set([1.0])
        short.SetIndices([0] * 7)
        [issue] = _issues(stage, 'mesh.primvar_size')
        assert issue.data['primvar'] == 'shortidx' and '7 indices for 8' in issue.message

    def test_primvar_size_counts_element_size_and_skips_constant(self):
        stage = clean_mesh_stage()
        api = UsdGeom.PrimvarsAPI(_cube(stage))
        api.CreatePrimvar('pair', Sdf.ValueTypeNames.FloatArray, 'vertex', 2).Set([0.5] * 16)
        api.CreatePrimvar('many', Sdf.ValueTypeNames.FloatArray, 'constant').Set([0.5] * 7)
        assert _issues(stage, 'mesh.primvar_size') == []


class TestExtentNgonsBudget:
    def test_extent_missing_repaired(self):
        stage = clean_mesh_stage()
        _cube(stage).GetExtentAttr().Clear()
        [issue] = _issues(stage, 'mesh.extent')
        assert issue.severity == Severity.WARNING and issue.repairable
        assert run_repair(stage, 'mesh.extent') == 1
        assert np.allclose(np.asarray(_cube(stage).GetExtentAttr().Get()), [[-1, -1, -1], [1, 1, 1]])

    def test_extent_repair_skips_time_sampled_points(self, caplog):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetExtentAttr().Clear()
        mesh.GetPointsAttr().Set(mesh.GetPointsAttr().Get(), 1.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.extent') == 0
        assert 'time-sampled' in caplog.text

    def test_extent_stale_reported(self):
        stage = clean_mesh_stage()
        _cube(stage).GetExtentAttr().Set([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 1, 1)])
        assert 'does not match' in _issues(stage, 'mesh.extent')[0].message

    def test_ngons_severity_follows_profile(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetFaceVertexCountsAttr().Set([4, 4, 4, 4, 8])
        mesh.GetFaceVertexIndicesAttr().Set(list(mesh.GetFaceVertexIndicesAttr().Get())[:16] + [0, 1, 2, 3, 4, 5, 6, 7])
        [issue] = _issues(stage, 'mesh.ngons')
        assert issue.severity == Severity.INFO and issue.data['ngons'] == 1
        strict = dataclasses.replace(PROFILES['unreal'], ngon_severity=Severity.WARNING)
        assert _issues(stage, 'mesh.ngons', profile=strict)[0].severity == Severity.WARNING

    def test_budget_only_when_profile_sets_limit(self):
        stage = clean_mesh_stage()
        assert _issues(stage, 'mesh.budget') == []
        tight = dataclasses.replace(PROFILES['unreal'], max_triangles_per_mesh=10)
        [issue] = _issues(stage, 'mesh.budget', profile=tight)
        assert issue.data == {'triangles': 12, 'budget': 10}


class TestSurface:
    def test_degenerate_faces_reported_and_deleted(self):
        stage = clean_mesh_stage()
        _add_triangle(_cube(stage), [0, 1, 1])
        [issue] = _issues(stage, 'mesh.degenerate_faces')
        assert issue.severity == Severity.WARNING and issue.data == {'faces': 1, 'first': [6]}
        assert run_repair(stage, 'mesh.degenerate_faces') == 1
        assert _issues(stage, 'mesh.*') == []

    def test_degenerate_repair_skips_time_sampled(self, caplog):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        _add_triangle(mesh, [0, 1, 1])
        mesh.GetFaceVertexCountsAttr().Set(mesh.GetFaceVertexCountsAttr().Get(), 2.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.degenerate_faces') == 0
        assert 'time-sampled' in caplog.text

    def test_all_coincident_points_are_degenerate_not_duplicate(self):
        stage = clean_mesh_stage()
        _cube(stage).GetPointsAttr().Set([Gf.Vec3f(0, 0, 0)] * 8)
        checks = {i.check for i in _issues(stage, 'mesh.*')}
        assert 'mesh.degenerate_faces' in checks and 'mesh.duplicate_vertices' not in checks

    def test_duplicate_vertices_welded_when_primvars_match(self):
        stage, mesh = two_triangle_stage(seam=False)
        [issue] = _issues(stage, 'mesh.duplicate_vertices')
        assert issue.data['points'] == 2
        assert run_repair(stage, 'mesh.duplicate_vertices') == 2
        assert len(mesh.GetPointsAttr().Get()) == 4
        assert list(mesh.GetFaceVertexIndicesAttr().Get()) == [0, 1, 2, 1, 3, 2]
        assert len(UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Get()) == 4
        assert _issues(stage, 'mesh.duplicate_vertices') == []

    def test_uv_seam_coincident_vertices_not_reported(self):
        stage, _ = two_triangle_stage(seam=True)
        assert _issues(stage, 'mesh.duplicate_vertices') == []

    def test_duplicate_repair_skips_time_sampled(self, caplog):
        stage, mesh = two_triangle_stage(seam=False)
        mesh.GetPointsAttr().Set(mesh.GetPointsAttr().Get(), 1.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.duplicate_vertices') == 0
        assert 'time-sampled' in caplog.text

    def test_duplicate_compares_indexed_vertex_primvars(self):
        stage, mesh = two_triangle_stage(seam=False)
        col = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar('col', Sdf.ValueTypeNames.Color3fArray, 'vertex')
        col.Set([Gf.Vec3f(1, 0, 0), Gf.Vec3f(0, 1, 0)])
        col.SetIndices([0, 0, 0, 1, 1, 1])                    # the coincident pairs differ in colour
        assert _issues(stage, 'mesh.duplicate_vertices') == []

    def test_duplicate_skips_mesh_with_malformed_vertex_primvar(self):
        stage, mesh = two_triangle_stage(seam=False)
        api = UsdGeom.PrimvarsAPI(mesh)
        bad = api.CreatePrimvar('badidx', Sdf.ValueTypeNames.FloatArray, 'vertex')
        bad.Set([1.0])
        bad.SetIndices([0, 0, 0, 0, 0, 5])
        assert _issues(stage, 'mesh.duplicate_vertices') == []
        mesh.GetPrim().RemoveProperty('primvars:badidx:indices')
        mesh.GetPrim().RemoveProperty('primvars:badidx')
        api.CreatePrimvar('short', Sdf.ValueTypeNames.FloatArray, 'vertex').Set([1.0] * 5)
        assert _issues(stage, 'mesh.duplicate_vertices') == []

    def test_unused_vertices_removed(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetPointsAttr().Set(list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(5, 5, 5)])
        [issue] = _issues(stage, 'mesh.unused_vertices')
        assert issue.data == {'points': 1, 'first': [8]}
        assert run_repair(stage, 'mesh.unused_vertices') == 1
        assert len(mesh.GetPointsAttr().Get()) == 8

    def test_unused_repair_skips_time_sampled(self, caplog):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        points = list(mesh.GetPointsAttr().Get()) + [Gf.Vec3f(5, 5, 5)]
        mesh.GetPointsAttr().ClearDefault()
        mesh.GetPointsAttr().Set(points, 1.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.unused_vertices') == 0
        assert 'time-sampled' in caplog.text and len(mesh.GetPointsAttr().Get(1.0)) == 9

    def test_nonmanifold_edge_three_faces(self):
        stage = clean_mesh_stage()
        _add_triangle(_cube(stage), [0, 1, 6])               # edge 0-1 already shared by two quads
        [issue] = _issues(stage, 'mesh.nonmanifold_edges')
        assert issue.data['edges'] == 1 and issue.data['first'] == [[0, 1]] and not issue.repairable


class TestNormals:
    def test_missing_normals_warned_for_polygonal_mesh(self):
        stage = clean_mesh_stage()
        _cube(stage).GetNormalsAttr().Clear()
        [issue] = _issues(stage, 'mesh.normals')
        assert issue.severity == Severity.WARNING and not issue.repairable and 'mesh.normals_compute' in issue.fix
        [hint] = _issues(stage, 'mesh.normals_compute')
        assert hint.severity == Severity.INFO and hint.repairable

    def test_normals_repair_does_nothing_for_missing_normals(self):
        stage = clean_mesh_stage()
        _cube(stage).GetNormalsAttr().Clear()
        assert run_repair(stage, 'mesh.normals') == 0

    def test_missing_normals_ignored_for_subdiv_meshes_and_render_profile(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetNormalsAttr().Clear()
        assert _issues(stage, 'mesh.normals', profile='render') == []
        mesh.GetSubdivisionSchemeAttr().Set(UsdGeom.Tokens.catmullClark)
        assert _issues(stage, 'mesh.normals') == [] and _issues(stage, 'mesh.normals_compute') == []

    def test_zero_length_and_unnormalised_normals(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        normals = list(mesh.GetNormalsAttr().Get())
        normals[0] = Gf.Vec3f(0, 0, 0)
        normals[1] = Gf.Vec3f(0, 0, -3)
        mesh.GetNormalsAttr().Set(normals)
        [issue] = _issues(stage, 'mesh.normals')
        assert issue.data == {'zero_length': 1, 'not_unit': 1} and issue.repairable
        assert run_repair(stage, 'mesh.normals') == 1
        fixed = np.asarray(mesh.GetNormalsAttr().Get())
        assert np.allclose(fixed[1], [0, 0, -1]) and np.allclose(fixed[0], 0)
        [left] = _issues(stage, 'mesh.normals')
        assert left.data == {'zero_length': 1, 'not_unit': 0} and not left.repairable

    def test_normals_repair_skips_time_sampled(self, caplog):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetNormalsAttr().Set([Gf.Vec3f(0, 0, 2)] * 24, 1.0)
        mesh.GetNormalsAttr().ClearDefault()
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.normals') == 0
        assert 'time-sampled' in caplog.text

    def test_normals_compute_authors_vertex_normals(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetNormalsAttr().Clear()
        assert run_repair(stage, 'mesh.normals_compute') == 1
        normals = np.asarray(mesh.GetNormalsAttr().Get())
        assert mesh.GetNormalsInterpolation() == UsdGeom.Tokens.vertex and normals.shape == (8, 3)
        assert np.allclose(normals[6], np.array([1, 1, 1]) / np.sqrt(3), atol=1e-6)
        assert _issues(stage, 'mesh.normals') == []

    def test_normals_compute_flagged_appearance_changing(self):
        from deda.core.validate import select_checks
        assert select_checks(['mesh.normals_compute'])[0].repair_changes_appearance
        assert not select_checks(['mesh.normals'])[0].repair_changes_appearance

    def test_normals_compute_skips_time_sampled(self, caplog):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetNormalsAttr().Clear()
        mesh.GetPointsAttr().Set(mesh.GetPointsAttr().Get(), 1.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.normals_compute') == 0
        assert 'time-sampled' in caplog.text


class TestUVs:
    def test_missing_uvs_error_for_unreal_warning_for_render(self):
        stage = clean_mesh_stage()
        _cube(stage).GetPrim().RemoveProperty('primvars:st')
        assert _issues(stage, 'mesh.uvs')[0].severity == Severity.ERROR
        assert _issues(stage, 'mesh.uvs', profile='render')[0].severity == Severity.WARNING

    def test_too_many_uv_sets_godot(self):
        stage = clean_mesh_stage()
        api = UsdGeom.PrimvarsAPI(_cube(stage))
        for name in ('uv1', 'uv2'):
            api.CreatePrimvar(name, Sdf.ValueTypeNames.TexCoord2fArray, 'vertex').Set([(0, 0)] * 8)
        assert not [i for i in _issues(stage, 'mesh.uvs', profile='unreal') if 'UV sets' in i.message]
        sets = [i for i in _issues(stage, 'mesh.uvs', profile='godot') if 'UV sets' in i.message]
        assert len(sets) == 1 and sets[0].data == {'uv_sets': 3, 'max': 2}

    def test_zero_uv_area_faces_counted(self):
        stage = clean_mesh_stage()
        st = UsdGeom.PrimvarsAPI(_cube(stage)).GetPrimvar('st')
        values = list(st.Get())
        values[0:4] = [Gf.Vec2f(0, 0)] * 4
        st.Set(values)
        [issue] = _issues(stage, 'mesh.uvs')
        assert issue.severity == Severity.WARNING and issue.data == {'uv_set': 'st', 'faces': 1, 'first': [0]}

    def test_zero_uv_area_uses_vertex_uvs_and_skips_bad_sizes(self):
        stage, mesh = two_triangle_stage(seam=False)
        assert _issues(stage, 'mesh.uvs') == []
        UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Set([Gf.Vec2f(0, 0)] * 6)
        assert _issues(stage, 'mesh.uvs')[0].data['faces'] == 2
        UsdGeom.PrimvarsAPI(mesh).GetPrimvar('st').Set([Gf.Vec2f(0, 0)] * 5)   # primvar_size owns this
        assert _issues(stage, 'mesh.uvs') == []


class TestRepairSafety:
    def test_weld_deletes_faces_it_collapses(self):
        stage = Usd.Stage.CreateInMemory()
        mesh = UsdGeom.Mesh.Define(stage, '/Sliver')
        mesh.CreatePointsAttr([Gf.Vec3f(0, 0, 0), Gf.Vec3f(1, 0, 0), Gf.Vec3f(0, 1, 0), Gf.Vec3f(1 + 1e-7, 0, 0)])
        mesh.CreateFaceVertexCountsAttr([3, 3])
        mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 1, 3, 2])     # face 1 is a real (tiny) sliver
        mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
        assert _issues(stage, 'mesh.degenerate_faces') == []
        assert run_repair(stage, 'mesh.duplicate_vertices') == 1
        assert list(mesh.GetFaceVertexCountsAttr().Get()) == [3]
        assert _issues(stage, 'mesh.degenerate_faces') == [] and _issues(stage, 'mesh.nonmanifold_edges') == []

    def test_degenerate_repair_keeps_mesh_when_every_face_degenerate(self, caplog):
        stage = clean_mesh_stage()
        _cube(stage).GetPointsAttr().Set([Gf.Vec3f(0, 0, 0)] * 8)
        [issue] = _issues(stage, 'mesh.degenerate_faces')
        assert not issue.repairable and issue.data['faces'] == 6
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.degenerate_faces') == 0
        assert len(_cube(stage).GetFaceVertexCountsAttr().Get()) == 6

    def test_blend_shape_mesh_not_welded(self, caplog):
        stage, mesh = blend_shape_stage()
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.duplicate_vertices') == 0
        assert 'blend shape' in caplog.text and len(mesh.GetPointsAttr().Get()) == 6


class TestSubdivisionScheme:
    def test_unauthored_scheme_warned_with_opt_in_repair(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetSubdivisionSchemeAttr().Clear()
        [issue] = _issues(stage, 'mesh.subdivision_scheme')
        assert issue.severity == Severity.WARNING and issue.repairable and 'catmullClark' in issue.message
        from deda.core.validate import select_checks
        assert select_checks(['mesh.subdivision_scheme'])[0].repair_changes_appearance
        assert run_repair(stage, 'mesh.subdivision_scheme') == 1
        assert mesh.GetSubdivisionSchemeAttr().Get() == UsdGeom.Tokens.none
        assert _issues(stage, 'mesh.subdivision_scheme') == []

    def test_authored_catmull_clark_is_deliberate(self):
        stage = clean_mesh_stage()
        _cube(stage).GetSubdivisionSchemeAttr().Set(UsdGeom.Tokens.catmullClark)
        assert _issues(stage, 'mesh.subdivision_scheme') == []


class TestCopilotReviewMesh:
    def test_duplicate_vertices_preserve_small_motion_differences(self):
        for name in ('velocities', 'accelerations'):
            stage, mesh = two_triangle_stage(seam=False)
            values = [Gf.Vec3f(0, 0, 0)] * 6
            values[3] = values[4] = Gf.Vec3f(1e-8, 0, 0)
            mesh.GetPrim().GetAttribute(name).Set(values)
            assert _issues(stage, 'mesh.duplicate_vertices') == []

    def test_duplicate_vertices_ignore_malformed_motion(self):
        for name in ('velocities', 'accelerations'):
            stage, mesh = two_triangle_stage(seam=False)
            mesh.GetPrim().GetAttribute(name).Set([Gf.Vec3f(0, 0, 0)] * 5)
            assert _issues(stage, 'mesh.duplicate_vertices') == []

    def test_normals_compute_skips_time_sampled_topology(self, caplog):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetNormalsAttr().Clear()
        mesh.GetFaceVertexIndicesAttr().Set(mesh.GetFaceVertexIndicesAttr().Get(), 1.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'mesh.normals_compute') == 0
        assert 'time-sampled' in caplog.text and not mesh.GetNormalsAttr().HasAuthoredValue()

    def test_normals_compute_respects_left_handed_orientation(self):
        stage = clean_mesh_stage()
        mesh = _cube(stage)
        mesh.GetNormalsAttr().Clear()
        mesh.CreateOrientationAttr(UsdGeom.Tokens.leftHanded)
        run_repair(stage, 'mesh.normals_compute')
        assert np.allclose(np.asarray(mesh.GetNormalsAttr().Get())[6], -np.array([1, 1, 1]) / np.sqrt(3), atol=1e-6)

    def test_duplicate_vertices_compare_velocities(self):
        stage, mesh = two_triangle_stage(seam=False)
        mesh.CreateVelocitiesAttr([Gf.Vec3f(0, 0, 0)] * 3 + [Gf.Vec3f(0, 0, 1)] * 2 + [Gf.Vec3f(0, 0, 0)])  # 3, 4 move
        assert _issues(stage, 'mesh.duplicate_vertices') == []
