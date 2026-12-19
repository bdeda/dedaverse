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
from _validate_stages import clean_mesh_stage, instanced_stage, run_repair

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
