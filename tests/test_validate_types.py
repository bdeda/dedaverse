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
"""Tests for deda.core.validate core types and the check registry."""
import json

import pytest

from deda.core.validate import Check, CheckContext, Issue, RepairResult, Report, Severity
from deda.core.validate._registry import _unregister, register_check, select_checks


class _Plain(Check):
    id = 'test.plain'
    description = 'no repair'

    def check(self, ctx):
        return []


class _Fixable(Check):
    id = 'test.fixable'
    description = 'has repair'

    def check(self, ctx):
        return []

    def repair(self, ctx, issues):
        return len(issues)


@pytest.fixture
def registered():
    """Register the two throwaway checks for one test."""
    register_check(_Plain)
    register_check(_Fixable)
    yield
    _unregister('test.plain')
    _unregister('test.fixable')


class TestReport:
    def test_report_ok_strict_and_counts(self):
        r = Report('a.usda', 'unreal', [Issue('x', Severity.WARNING, '/A', 'm', 'f')], ['x'], 0.1)
        assert r.ok() and not r.ok(strict=True)
        assert r.counts() == {'error': 0, 'warning': 1, 'info': 0}

    def test_report_not_ok_with_error(self):
        r = Report('a.usda', 'unreal', [Issue('x', Severity.ERROR, '/A', 'm', 'f')], ['x'], 0.1)
        assert not r.ok()

    def test_report_summary_groups_errors_first(self):
        r = Report('a.usda', 'unreal', [Issue('b', Severity.WARNING, '/A', 'warn', 'f'),
                                        Issue('a', Severity.ERROR, '/B', 'err', 'f', repairable=True)],
                   ['a', 'b'], 0.0)
        s = r.summary()
        assert s.index('err') < s.index('warn')
        assert 'a.usda' in s and 'unreal' in s and 'auto-repair available' in s
        assert '1 errors, 1 warnings, 0 info' in s

    def test_report_to_json_round_trips(self):
        d = json.loads(Report('a', 'unity', [Issue('x', Severity.INFO, '', 'm', 'f', data={'n': 1})],
                              ['x'], 0).to_json())
        assert d['issues'][0]['severity'] == 'info' and d['issues'][0]['data'] == {'n': 1}
        assert d['profile'] == 'unity' and d['counts'] == {'error': 0, 'warning': 0, 'info': 1}


class TestCheck:
    def test_check_issue_sets_repairable_from_override(self):
        assert _Fixable().issue(Severity.ERROR, '/A', 'm', 'f', n=2) == Issue(
            'test.fixable', Severity.ERROR, '/A', 'm', 'f', True, {'n': 2})
        assert _Plain().issue(Severity.ERROR, '/A', 'm', 'f').repairable is False

    def test_base_check_methods_raise_not_implemented(self):
        ctx = CheckContext(stage=None, profile=None)
        with pytest.raises(NotImplementedError):
            Check().check(ctx)
        with pytest.raises(TypeError, match='no repair'):
            Check().repair(ctx, [])


class TestRegistry:
    def test_register_duplicate_id_raises(self, registered):
        with pytest.raises(ValueError, match='test.plain'):
            register_check(_Plain)

    def test_select_checks_glob_and_unknown_pattern(self, registered):
        assert [c.id for c in select_checks(['test.*'])] == ['test.fixable', 'test.plain']
        with pytest.raises(ValueError, match='nope'):
            select_checks(['nope.*'])

    def test_select_checks_none_returns_all(self, registered):
        ids = [c.id for c in select_checks(None)]
        assert {'test.fixable', 'test.plain'} <= set(ids)

    def test_unregister_unknown_is_noop(self):
        _unregister('does.not.exist')


class TestRepairResult:
    def test_repair_result_to_dict(self, tmp_path):
        before = Report('a', 'unreal', [Issue('x', Severity.ERROR, '', 'm', 'f')], ['x'], 0)
        after = Report('b', 'unreal', [], ['x'], 0)
        d = RepairResult(tmp_path / 'b.usda', {'x': 3}, before, after).to_dict()
        assert d['output'] == str(tmp_path / 'b.usda') and d['repaired'] == {'x': 3}
        assert d['before']['counts']['error'] == 1 and d['after']['issues'] == []
