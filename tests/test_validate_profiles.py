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
"""Tests for deda.core.validate profiles."""
from unittest.mock import MagicMock, patch

import pytest

from deda.core.validate import DEFAULT_PROFILE, PROFILES, Severity, get_profile, resolve_profile
from deda.core.validate._profiles import _project_profile_name


class TestProfiles:
    def test_builtin_profiles_values(self):
        assert set(PROFILES) == {'unreal', 'unity', 'godot', 'render'}
        assert DEFAULT_PROFILE == 'unreal'
        assert PROFILES['unreal'].max_influences == 8 and PROFILES['unity'].max_influences == 4
        assert PROFILES['godot'].max_influences == 4 and PROFILES['render'].max_influences is None
        assert PROFILES['godot'].max_uv_sets == 2 and PROFILES['unreal'].max_uv_sets == 8
        assert PROFILES['render'].require_uvs is False and PROFILES['render'].require_normals is False
        assert all(p.ngon_severity == Severity.INFO for p in PROFILES.values())
        assert PROFILES['unreal'].weld_tolerance == 1e-6 and PROFILES['unreal'].weight_tolerance == 1e-3

    def test_get_profile_unknown_lists_names(self):
        with pytest.raises(ValueError, match='unreal'):
            get_profile('cryengine')

    def test_resolve_profile_order(self):
        with patch('deda.core.validate._profiles._project_profile_name', return_value='unity'):
            assert resolve_profile().name == 'unity'
            assert resolve_profile('godot').name == 'godot'
            assert resolve_profile(PROFILES['render']).name == 'render'
        with patch('deda.core.validate._profiles._project_profile_name', return_value=None):
            assert resolve_profile().name == 'unreal'

    def test_project_profile_name_reads_current_project(self):
        config = MagicMock()
        config.current_project.validation_profile = 'godot'
        with patch('deda.core.validate._profiles.LayeredConfig.instance', return_value=config):
            assert _project_profile_name() == 'godot'

    def test_project_profile_name_survives_missing_project(self):
        config = MagicMock()
        config.current_project = None
        with patch('deda.core.validate._profiles.LayeredConfig.instance', return_value=config):
            assert _project_profile_name() is None
        with patch('deda.core.validate._profiles.LayeredConfig.instance', side_effect=OSError('no home')):
            assert _project_profile_name() is None
