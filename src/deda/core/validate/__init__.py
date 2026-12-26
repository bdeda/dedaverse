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
"""Technical checks on USD assets before they go downstream (next pipestep, game engine or renderer).

Run :func:`validate` on a file or stage to get a :class:`Report`. Checks are registered classes; the
profile (``unreal``, ``unity``, ``godot``, ``render``) sets the target's limits and comes from the
current project's ``validation_profile`` unless given. See ``docs/VALIDATION.md``.
"""
from . import checks  # noqa: F401  # registers the built-in checks
from ._profiles import DEFAULT_PROFILE, PROFILES, Profile, get_profile, resolve_profile
from ._registry import all_checks, register_check, select_checks
from ._runner import repair, validate
from ._types import Check, CheckContext, Issue, RepairResult, Report, Severity

__all__ = ['Check', 'CheckContext', 'DEFAULT_PROFILE', 'Issue', 'PROFILES', 'Profile', 'RepairResult', 'Report',
           'Severity', 'all_checks', 'get_profile', 'register_check', 'repair', 'resolve_profile',
           'select_checks', 'validate']
