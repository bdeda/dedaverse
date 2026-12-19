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
"""Mesh checks: topology, values, primvar sizes, extent, n-gons, budget, surface quality, normals and UVs."""
from __future__ import annotations

import dataclasses
import logging
from collections.abc import Iterator

import numpy as np
from pxr import Gf, UsdGeom

from .._geom import (MeshData, bbox_diagonal, is_time_sampled, mesh_primvars, primvar_expected_size, read_attr,
                     traverse_meshes)
from .._mesh_edit import TimeSampledError, delete_faces
from .._registry import register_check
from .._types import Check, CheckContext, Issue, Severity

log = logging.getLogger(__name__)

_FIRST = 10  # offending indices listed in an issue's data


@register_check
class BudgetCheck(Check):
    """Triangle count per mesh against the profile's budget."""

    id = 'mesh.budget'
    description = 'Triangles per mesh within the profile budget.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        budget = ctx.profile.max_triangles_per_mesh
        if budget is None:
            return []
        issues = []
        for mesh, md in _meshes(ctx):
            tris = int(np.maximum(md.counts - 2, 0).sum())
            if tris > budget:
                issues.append(self.issue(Severity.WARNING, mesh.GetPath(), f'{tris} triangles; budget is {budget}',
                                         'reduce the mesh (e.g. the Game Asset Optimizer) or split it',
                                         triangles=tris, budget=budget))
        return issues


@register_check
class ExtentCheck(Check):
    """The authored extent must bound the points (renderers and engines cull with it)."""

    id = 'mesh.extent'
    description = 'extent is authored and matches the points.'
    repair_order = 90

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx):
            if not md.num_points:
                continue
            authored = read_attr(mesh.GetExtentAttr())
            if authored is None:
                issues.append(self.issue(Severity.WARNING, mesh.GetPath(), 'extent is not authored',
                                         'author extent (UsdGeom.Boundable.ComputeExtentFromPlugins)'))
                continue
            tolerance = max(bbox_diagonal(md.points) * 1e-6, 1e-9)
            if not np.allclose(np.asarray(authored, np.float64), _extent(md), atol=tolerance, rtol=0):
                issues.append(self.issue(Severity.WARNING, mesh.GetPath(), 'extent does not match the points',
                                         'recompute extent after editing points'))
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        for mesh, md in _meshes_for(ctx, issues):
            if is_time_sampled(mesh.GetExtentAttr()) or is_time_sampled(mesh.GetPointsAttr()):
                log.warning('%s: time-sampled points or extent; extent not recomputed', mesh.GetPath())
                continue
            lo, hi = _extent(md)
            mesh.GetExtentAttr().Set([Gf.Vec3f(*lo), Gf.Vec3f(*hi)])
            fixed += 1
        return fixed


@register_check
class NgonCheck(Check):
    """Faces with more than four vertices (engines triangulate them, sometimes badly)."""

    id = 'mesh.ngons'
    description = 'Faces with more than four vertices.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx):
            ngons = np.flatnonzero(md.counts > 4)
            if len(ngons):
                issues.append(self.issue(ctx.profile.ngon_severity, mesh.GetPath(),
                                         f'{len(ngons)} faces with more than 4 vertices',
                                         'triangulate or split them in the DCC so the result is predictable',
                                         ngons=len(ngons), first=ngons[:_FIRST].tolist()))
        return issues


@register_check
class NonFiniteCheck(Check):
    """NaN or infinite values in points or float primvars."""

    id = 'mesh.nonfinite'
    description = 'No NaN or infinite values in points or primvars.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx):
            bad = ['points'] if not np.isfinite(md.points).all() else []
            for pv in mesh_primvars(mesh):
                values = np.asarray(read_attr(pv.values_attr))
                if values.dtype.kind == 'f' and not np.isfinite(values).all():
                    bad.append(pv.values_attr.GetName())
            if bad:
                issues.append(self.issue(Severity.ERROR, mesh.GetPath(), f'NaN or infinite values in {", ".join(bad)}',
                                         're-export the mesh; NaNs usually come from a failed normalisation or '
                                         'a bad conversion', attributes=bad))
        return issues


@register_check
class PrimvarSizeCheck(Check):
    """Every primvar must hold one element per face, point or corner, as its interpolation says."""

    id = 'mesh.primvar_size'
    description = 'Primvar sizes match their interpolation; indices in range.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx):
            if not md.num_faces or len(md.indices) != int(md.counts.sum()):
                continue  # mesh.topology reports these
            for pv in mesh_primvars(mesh):
                problem = _primvar_problem(pv, md)
                if problem:
                    issues.append(self.issue(Severity.ERROR, mesh.GetPath(), f'{pv.name}: {problem}',
                                             'rebuild the primvar for the current topology', primvar=pv.name))
        return issues


@register_check
class TopologyCheck(Check):
    """Points, face counts and face indices must exist and agree."""

    id = 'mesh.topology'
    description = 'Mesh topology is present and consistent.'
    repair_order = 20

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx):
            issue = self._check_mesh(mesh, md)
            if issue:
                issues.append(issue)
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        for mesh, md in _meshes_for(ctx, issues):
            if len(md.indices) != int(md.counts.sum()):
                continue
            try:
                fixed += delete_faces(mesh, np.flatnonzero(_bad_faces(md)))
            except TimeSampledError as err:
                log.warning('%s', err)
        return fixed

    def _check_mesh(self, mesh: UsdGeom.Mesh, md: MeshData) -> Issue | None:
        path = mesh.GetPath()
        arrays = {'points': md.num_points, 'faceVertexCounts': md.num_faces, 'faceVertexIndices': len(md.indices)}
        missing = [name for name, size in arrays.items() if not size]
        if len(missing) == 3:
            return _unfixable(self.issue(Severity.WARNING, path, 'empty mesh (no points or faces)',
                                         'delete the prim or export the geometry'))
        if missing:
            return _unfixable(self.issue(Severity.ERROR, path, f'missing or empty {", ".join(missing)}',
                                         're-export the mesh'))
        if len(md.indices) != int(md.counts.sum()):
            return _unfixable(self.issue(
                Severity.ERROR, path, f'faceVertexCounts sum to {int(md.counts.sum())} but there are '
                f'{len(md.indices)} faceVertexIndices', 're-export the mesh'))
        bad = np.flatnonzero(_bad_faces(md))
        if len(bad):
            return self.issue(Severity.ERROR, path, f'{len(bad)} faces with fewer than 3 vertices or point '
                              'indices out of range', 'delete those faces (auto-repair) or re-export',
                              bad_faces=len(bad), first=bad[:_FIRST].tolist())
        return None


def _bad_faces(md: MeshData) -> np.ndarray:
    """Boolean per face: fewer than 3 corners or a corner index out of range (needs matching counts)."""
    bad_corner = (md.indices < 0) | (md.indices >= md.num_points)
    face_of = np.repeat(np.arange(md.num_faces), md.counts)
    return (np.bincount(face_of, weights=bad_corner, minlength=md.num_faces) > 0) | (md.counts < 3)


def _extent(md: MeshData) -> np.ndarray:
    """Axis-aligned bounds of the points as ``[[min], [max]]``."""
    return np.stack([md.points.min(axis=0), md.points.max(axis=0)])


def _meshes(ctx: CheckContext) -> Iterator[tuple[UsdGeom.Mesh, MeshData]]:
    """Every mesh of the stage with its arrays."""
    for mesh in traverse_meshes(ctx.stage):
        yield mesh, MeshData.from_mesh(mesh)


def _meshes_for(ctx: CheckContext, issues: list[Issue]) -> Iterator[tuple[UsdGeom.Mesh, MeshData]]:
    """The meshes named by ``issues``, with their current arrays."""
    for path in dict.fromkeys(i.prim for i in issues):
        mesh = UsdGeom.Mesh(ctx.stage.GetPrimAtPath(path))
        if mesh:
            yield mesh, MeshData.from_mesh(mesh)


def _primvar_problem(pv, md: MeshData) -> str:
    """Describe what is wrong with the primvar's size or indices ('' when fine)."""
    if pv.interpolation == UsdGeom.Tokens.constant:
        return ''
    expected = primvar_expected_size(pv.interpolation, md)
    if expected is None:
        return f'unknown interpolation {pv.interpolation!r}'
    values = read_attr(pv.values_attr)
    size = len(values) if hasattr(values, '__len__') else 1
    if pv.indices_attr is not None:
        indices = np.asarray(read_attr(pv.indices_attr), np.int64)
        if len(indices) != expected * pv.element_size:
            return f'{len(indices)} indices for {expected * pv.element_size} {pv.interpolation} elements'
        if len(indices) and (indices.min() < 0 or indices.max() >= size):
            return f'indices out of range for {size} values'
        return ''
    if size != expected * pv.element_size:
        return f'{size} values for {expected * pv.element_size} {pv.interpolation} elements'
    return ''


def _unfixable(issue: Issue) -> Issue:
    """Mark an issue as not auto-repairable (its check repairs other cases)."""
    return dataclasses.replace(issue, repairable=False)
