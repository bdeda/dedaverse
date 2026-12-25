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
"""Tests for the skinning and skeleton checks."""
import logging

import numpy as np
from pxr import Gf, UsdGeom, UsdSkel

from deda.core.validate import Severity, validate
from _validate_stages import run_repair, skinned_stage

CUBE = '/Asset/Cube'


def _issues(stage, pattern, profile='unreal'):
    return validate(stage, profile=profile, checks=[pattern]).issues


def _weights(mesh):
    return UsdSkel.BindingAPI(mesh.GetPrim()).GetJointWeightsPrimvar()


def _indices(mesh):
    return UsdSkel.BindingAPI(mesh.GetPrim()).GetJointIndicesPrimvar()


class TestBinding:
    def test_clean_skin_no_issues(self):
        stage, _ = skinned_stage()
        assert _issues(stage, 'sk*') == []

    def test_unbound_skeleton_error(self):
        stage, mesh = skinned_stage()
        UsdSkel.BindingAPI(mesh.GetPrim()).GetSkeletonRel().ClearTargets(True)
        [issue] = _issues(stage, 'skin.binding')
        assert issue.severity == Severity.ERROR and issue.prim == CUBE and 'skeleton' in issue.message

    def test_missing_geom_bind_transform_warning(self):
        stage, mesh = skinned_stage()
        mesh.GetPrim().RemoveProperty('primvars:skel:geomBindTransform')
        [issue] = _issues(stage, 'skin.binding')
        assert issue.severity == Severity.WARNING and 'geomBindTransform' in issue.message

    def test_unskinned_mesh_ignored(self):
        stage, _ = skinned_stage()
        UsdGeom.Mesh.Define(stage, '/Asset/Prop')
        UsdSkel.BindingAPI.Apply(UsdGeom.Mesh.Define(stage, '/Asset/Rigid').GetPrim())  # schema, no weights
        assert _issues(stage, 'skin.*') == []


class TestIndices:
    def test_joint_index_out_of_range(self):
        stage, mesh = skinned_stage()
        values = list(_indices(mesh).Get())
        values[3] = 7
        _indices(mesh).Set(values)
        [issue] = _issues(stage, 'skin.indices')
        assert issue.severity == Severity.ERROR and 'out of range' in issue.message and issue.data['joints'] == 3

    def test_weights_length_mismatch(self):
        stage, mesh = skinned_stage()
        _weights(mesh).Set(list(_weights(mesh).Get())[:-1])
        [issue] = _issues(stage, 'skin.indices')
        assert '15' in issue.message and '16' in issue.message
        assert _issues(stage, 'skin.weights') == [] and _issues(stage, 'skin.influences') == []

    def test_missing_weights(self):
        stage, mesh = skinned_stage()
        mesh.GetPrim().RemoveProperty('primvars:skel:jointWeights')
        assert 'jointWeights' in _issues(stage, 'skin.indices')[0].message

    def test_binding_joints_order_used(self):
        stage, mesh = skinned_stage()
        UsdSkel.BindingAPI(mesh.GetPrim()).CreateJointsAttr(['root'])
        [issue] = _issues(stage, 'skin.indices')                 # index 1 now out of range of 1 joint
        assert issue.data['joints'] == 1


class TestInfluences:
    def test_influences_trimmed_for_unity(self):
        stage, mesh = skinned_stage(element_size=6)
        [issue] = _issues(stage, 'skin.influences', profile='unity')
        assert issue.data == {'element_size': 6, 'max': 4, 'vertices': 8}
        assert run_repair(stage, 'skin.influences', profile='unity') == 1
        assert _weights(mesh).GetElementSize() == 4 and _indices(mesh).GetElementSize() == 4
        weights = np.asarray(_weights(mesh).Get()).reshape(-1, 4)
        assert np.allclose(weights.sum(axis=1), 1) and weights[0, 0] > weights[0, 3]
        assert np.asarray(_indices(mesh).Get()).reshape(-1, 4)[0].tolist() == [0, 1, 2, 0]
        assert _issues(stage, 'skin.*', profile='unity') == []

    def test_influences_ok_for_unreal_same_data(self):
        stage, _ = skinned_stage(element_size=6)
        assert _issues(stage, 'skin.influences') == []

    def test_wide_element_size_with_few_nonzero_weights_ok(self):
        stage, mesh = skinned_stage(element_size=6)
        _weights(mesh).Set([0.5, 0.5, 0, 0, 0, 0] * 8)
        assert _issues(stage, 'skin.influences', profile='unity') == []

    def test_influences_repair_skips_time_sampled(self, caplog):
        stage, mesh = skinned_stage(element_size=6)
        _weights(mesh).Set(_weights(mesh).Get(), 1.0)
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'skin.influences', profile='unity') == 0
        assert 'time-sampled' in caplog.text


class TestWeights:
    def test_weights_not_normalised_repaired(self):
        stage, mesh = skinned_stage()
        _weights(mesh).Set([0.6, 0.6] * 8)
        [issue] = _issues(stage, 'skin.weights')
        assert issue.severity == Severity.WARNING and issue.repairable and issue.data['vertices'] == 8
        assert run_repair(stage, 'skin.weights') == 8
        assert np.allclose(np.asarray(_weights(mesh).Get()), 0.5)

    def test_negative_and_zero_weights_errors(self):
        stage, mesh = skinned_stage()
        _weights(mesh).Set([0, 0] + [1.5, -0.5] + [0.75, 0.25] * 6)
        issues = {i.message.split(' ', 1)[1]: i for i in _issues(stage, 'skin.weights')}
        assert {i.severity for i in issues.values()} == {Severity.ERROR}
        assert not any(i.repairable for i in issues.values())
        assert any('negative' in k for k in issues) and any('no weight' in k for k in issues)
        assert run_repair(stage, 'skin.weights') == 0

    def test_weights_repair_skips_time_sampled(self, caplog):
        stage, mesh = skinned_stage()
        _weights(mesh).Set([0.6, 0.6] * 8, 1.0)
        mesh.GetPrim().GetAttribute('primvars:skel:jointWeights').ClearDefault()
        with caplog.at_level(logging.WARNING):
            assert run_repair(stage, 'skin.weights') == 0
        assert 'time-sampled' in caplog.text


class TestSkeleton:
    def test_skel_transforms_count_mismatch(self):
        stage, _ = skinned_stage()
        UsdSkel.Skeleton(stage.GetPrimAtPath('/Asset/Skel')).GetRestTransformsAttr().Set([Gf.Matrix4d(1)] * 2)
        [issue] = _issues(stage, 'skel.transforms')
        assert issue.severity == Severity.ERROR and issue.prim == '/Asset/Skel' and 'restTransforms' in issue.message

    def test_skel_transforms_unauthored_ok(self):
        stage, _ = skinned_stage()
        UsdSkel.Skeleton(stage.GetPrimAtPath('/Asset/Skel')).GetBindTransformsAttr().Clear()
        assert _issues(stage, 'skel.transforms') == []


class TestCopilotReviewSkin:
    def test_influence_trim_is_opt_in(self, tmp_path):
        from deda.core.validate import repair, select_checks  # pylint: disable=import-outside-toplevel
        assert select_checks(['skin.influences'])[0].repair_changes_appearance
        stage, _ = skinned_stage(element_size=6)
        src = tmp_path / 's.usda'
        stage.GetRootLayer().Export(str(src))
        assert 'skin.influences' not in repair(src, profile='unity').repaired
        assert 'skin.influences' in repair(src, tmp_path / 'b.usda', profile='unity',
                                           include_appearance=['skin.influences']).repaired
