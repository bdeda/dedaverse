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
"""Tests for deda.core.validate.validate()."""
import pytest

from deda.core.validate import Check, Severity, validate
from deda.core.validate._registry import _unregister, register_check
from _validate_stages import clean_mesh_stage


class _CountMeshes(Check):
    id = 'zz.count'
    description = 'one info per stage'

    def check(self, ctx):
        return [self.issue(Severity.INFO, '', f'profile {ctx.profile.name}', 'none')]


class _Crash(Check):
    id = 'zz.crash'
    description = 'always raises'

    def check(self, ctx):
        raise RuntimeError('boom')


@pytest.fixture
def checks():
    register_check(_CountMeshes)
    register_check(_Crash)
    yield
    _unregister('zz.count')
    _unregister('zz.crash')


class TestValidate:
    def test_validate_collects_issues_from_selected_checks(self, checks):
        report = validate(clean_mesh_stage(), profile='godot', checks=['zz.count'])
        assert report.checks_run == ['zz.count'] and report.profile == 'godot'
        assert [i.message for i in report.issues] == ['profile godot']
        assert report.source.endswith('clean.usda') and report.duration_s >= 0

    def test_validate_crashing_check_reported_and_others_run(self, checks):
        report = validate(clean_mesh_stage(), checks=['zz.*'])
        crashed = [i for i in report.issues if i.check == 'zz.crash.crashed']
        assert len(crashed) == 1 and crashed[0].severity == Severity.ERROR and 'boom' in crashed[0].message
        assert any(i.check == 'zz.count' for i in report.issues)

    def test_validate_path_and_bad_path(self, checks, tmp_path):
        path = tmp_path / 'a.usda'
        stage = clean_mesh_stage()
        stage.GetRootLayer().Export(str(path))
        assert validate(path, checks=['zz.count']).source == str(path)
        with pytest.raises(ValueError, match='missing.usda'):
            validate(tmp_path / 'missing.usda')

    def test_validate_uses_resolved_profile(self, checks):
        assert validate(clean_mesh_stage(), profile='unity', checks=['zz.count']).profile == 'unity'
