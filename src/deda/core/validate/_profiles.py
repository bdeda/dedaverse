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
"""Validation profiles: the limits of each downstream target (engine or renderer)."""
from __future__ import annotations

import logging
from dataclasses import dataclass

from deda.core._config import LayeredConfig

from ._types import Severity

__all__ = ['DEFAULT_PROFILE', 'PROFILES', 'Profile', 'get_profile', 'resolve_profile']

log = logging.getLogger(__name__)

DEFAULT_PROFILE = 'unreal'


@dataclass(frozen=True)
class Profile:  # pylint: disable=too-many-instance-attributes
    """Limits checked for one downstream target.

    Tolerances are relative to the mesh's bounding-box diagonal ``d``: areas compare against
    ``area_tolerance * d**2`` and distances against ``weld_tolerance * d``.

    Attributes:
        name: Profile name.
        max_influences: Most joint influences per vertex, or None for no limit.
        max_uv_sets: Most UV sets per mesh, or None for no limit.
        require_uvs: Missing UVs are an error (else a warning).
        require_normals: Polygonal meshes must carry normals.
        ngon_severity: Severity of faces with more than four vertices.
        max_triangles_per_mesh: Triangle budget per mesh, or None for no budget.
        area_tolerance: Faces below this relative area are degenerate.
        weld_tolerance: Vertices closer than this relative distance coincide.
        weight_tolerance: Allowed deviation of a vertex's skin weight sum from 1.
        uv_area_tolerance: Faces below this UV area are zero-area in UV space.
    """

    name: str
    max_influences: int | None
    max_uv_sets: int | None
    require_uvs: bool
    require_normals: bool
    ngon_severity: Severity
    max_triangles_per_mesh: int | None
    area_tolerance: float = 1e-12
    weld_tolerance: float = 1e-6
    weight_tolerance: float = 1e-3
    uv_area_tolerance: float = 1e-12


PROFILES: dict[str, Profile] = {
    'unreal': Profile('unreal', max_influences=8, max_uv_sets=8, require_uvs=True, require_normals=True,
                      ngon_severity=Severity.INFO, max_triangles_per_mesh=None),
    'unity': Profile('unity', max_influences=4, max_uv_sets=8, require_uvs=True, require_normals=True,
                     ngon_severity=Severity.INFO, max_triangles_per_mesh=None),
    'godot': Profile('godot', max_influences=4, max_uv_sets=2, require_uvs=True, require_normals=True,
                     ngon_severity=Severity.INFO, max_triangles_per_mesh=None),
    'render': Profile('render', max_influences=None, max_uv_sets=None, require_uvs=False, require_normals=False,
                      ngon_severity=Severity.INFO, max_triangles_per_mesh=None),
}


def get_profile(name: str) -> Profile:
    """Return the built-in profile called ``name``.

    Args:
        name: Profile name.

    Returns:
        The profile.

    Raises:
        ValueError: If there is no such profile.
    """
    try:
        return PROFILES[name]
    except KeyError:
        raise ValueError(f'unknown validation profile {name!r}; expected one of {sorted(PROFILES)}') from None


def resolve_profile(name: str | Profile | None = None) -> Profile:
    """Return the profile to validate with.

    Args:
        name: A profile or profile name. When None, the current project's ``validation_profile``
            is used, falling back to :data:`DEFAULT_PROFILE`.

    Returns:
        The profile.

    Raises:
        ValueError: If the named profile does not exist.
    """
    if isinstance(name, Profile):
        return name
    return get_profile(name or _project_profile_name() or DEFAULT_PROFILE)


def _project_profile_name() -> str | None:
    """Return the current project's validation profile name, or None when there is none."""
    try:
        return LayeredConfig.instance().current_project.validation_profile
    except (AttributeError, OSError, ValueError, KeyError) as err:
        log.debug('No project validation profile: %s', err)
        return None
