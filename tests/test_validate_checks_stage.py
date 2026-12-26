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
"""Tests for the stage-level checks and the OpenUSD built-in validator check."""
from unittest.mock import MagicMock

from pxr import Usd, UsdGeom

from deda.core.validate import Severity, validate
from deda.core.validate._registry import select_checks
from deda.core.validate.checks._usd_builtin import _site_path
from _validate_stages import clean_mesh_stage, run_repair


def _issues(stage, pattern):
    return validate(stage, profile='unreal', checks=[pattern]).issues


class TestDefaultPrim:
    def test_clean_stage_has_no_stage_issues(self):
        assert validate(clean_mesh_stage(), checks=['stage.*', 'usd.builtin']).issues == []

    def test_missing_default_prim_reported_and_repaired_with_single_root(self):
        stage = clean_mesh_stage()
        stage.ClearDefaultPrim()
        [issue] = _issues(stage, 'stage.default_prim')
        assert issue.severity == Severity.ERROR and issue.repairable
        assert run_repair(stage, 'stage.default_prim') == 1
        assert stage.GetDefaultPrim().GetPath() == '/Asset'
        assert _issues(stage, 'stage.default_prim') == []

    def test_default_prim_not_repairable_with_two_roots(self):
        stage = clean_mesh_stage()
        stage.ClearDefaultPrim()
        stage.DefinePrim('/Other', 'Xform')
        stage.CreateClassPrim('/_class')                      # class prims do not count as roots
        assert run_repair(stage, 'stage.default_prim') == 0
        assert not stage.HasDefaultPrim()


class TestMetadata:
    def test_missing_metadata_repaired_to_fallbacks(self):
        stage = Usd.Stage.CreateInMemory()
        stage.SetDefaultPrim(stage.DefinePrim('/A', 'Xform'))
        [issue] = _issues(stage, 'stage.metadata')
        assert issue.severity == Severity.WARNING and set(issue.data['missing']) == {'upAxis', 'metersPerUnit'}
        assert run_repair(stage, 'stage.metadata') == 2
        assert UsdGeom.GetStageUpAxis(stage) == UsdGeom.GetFallbackUpAxis()
        assert UsdGeom.GetStageMetersPerUnit(stage) == UsdGeom.LinearUnits.centimeters
        assert _issues(stage, 'stage.metadata') == []


class TestBuiltin:
    def test_builtin_reports_missing_reference_and_skips_owned_errors(self):
        stage = clean_mesh_stage()
        stage.ClearDefaultPrim()
        stage.GetPrimAtPath('/Asset/Geo').GetReferences().AddReference('nope.usda')
        issues = _issues(stage, 'usd.builtin')
        validators = {i.data['validator'] for i in issues}
        assert 'usdUtilsValidators:MissingReferenceValidator' in validators
        assert all(i.data['error'] != 'MissingDefaultPrim' for i in issues)
        composition = [i for i in issues if i.data['error'] == 'CompositionError']
        assert composition and composition[0].prim == '/Asset/Geo' and composition[0].severity == Severity.ERROR
        assert not select_checks(['usd.builtin'])[0].can_repair()

    def test_site_path_prefers_prim_then_property_then_empty(self):
        prop = MagicMock(**{'IsPrim.return_value': False, 'IsProperty.return_value': True})
        prop.GetProperty.return_value.GetPath.return_value = '/A.size'
        layer = MagicMock(**{'IsPrim.return_value': False, 'IsProperty.return_value': False})
        assert _site_path(MagicMock(**{'GetSites.return_value': [layer, prop]})) == '/A.size'
        assert _site_path(MagicMock(**{'GetSites.return_value': [layer]})) == ''
