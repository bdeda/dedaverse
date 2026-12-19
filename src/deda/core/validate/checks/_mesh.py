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

from .._geom import (MeshData, PrimvarData, bbox_diagonal, face_areas, face_edges, is_time_sampled, mesh_primvars,
                     primvar_expected_size, read_attr, topology_ok, traverse_meshes, uv_primvars)
from .._mesh_edit import EditRefusedError, delete_faces, remove_unused_points, weld_points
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
class DegenerateFacesCheck(Check):
    """Faces with (near) zero area: they break normals, tangents and lightmap UVs."""

    id = 'mesh.degenerate_faces'
    description = 'No zero-area faces.'
    repair_order = 30

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx, valid=True):
            faces = np.flatnonzero(self._degenerate(md, ctx))
            if len(faces):
                issue = self.issue(Severity.WARNING, mesh.GetPath(), f'{len(faces)} zero-area faces',
                                   'delete them (auto-repair) or fix them in the DCC',
                                   faces=len(faces), first=faces[:_FIRST].tolist())
                issues.append(issue if len(faces) < md.num_faces else _unfixable(issue))
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        for mesh, md in _meshes_for(ctx, issues):  # issues come from check() on this stage: topology is sound
            faces = np.flatnonzero(self._degenerate(md, ctx))
            if len(faces) == md.num_faces:
                log.warning('%s: every face is zero-area; not deleting the whole mesh', mesh.GetPath())
                continue
            fixed += _logged(delete_faces, mesh, faces)
        return fixed

    @staticmethod
    def _degenerate(md: MeshData, ctx: CheckContext) -> np.ndarray:
        """Boolean per face: area at or below the profile's tolerance."""
        return face_areas(md) <= ctx.profile.area_tolerance * bbox_diagonal(md.points) ** 2


@register_check
class DuplicateVerticesCheck(Check):
    """Points at the same position whose per-point data (UVs, normals, skin...) also match.

    Coincident points that differ in any vertex-interpolated primvar are legitimate (UV seams) and
    are not reported.
    """

    id = 'mesh.duplicate_vertices'
    description = 'No redundant coincident vertices.'
    repair_order = 40

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx, valid=True):
            representative = _representatives(mesh, md, ctx)
            if representative is None:
                continue
            merged = int((representative != np.arange(md.num_points)).sum())
            if merged:
                issues.append(self.issue(Severity.WARNING, mesh.GetPath(),
                                         f'{merged} vertices duplicate another vertex (position and data)',
                                         'weld them (auto-repair) or merge by distance in the DCC', points=merged))
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        for mesh, md in _meshes_for(ctx, issues):  # issues come from check() on this stage: representatives exist
            welded = _logged(weld_points, mesh, _representatives(mesh, md, ctx))
            if welded:
                _delete_collapsed_faces(mesh)
            fixed += welded
        return fixed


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
class NonManifoldCheck(Check):
    """Edges shared by more than two faces."""

    id = 'mesh.nonmanifold_edges'
    description = 'No edges shared by more than two faces.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx, valid=True):
            edges, counts = np.unique(face_edges(md), axis=0, return_counts=True)
            bad = edges[counts > 2]
            if len(bad):
                issues.append(self.issue(Severity.WARNING, mesh.GetPath(),
                                         f'{len(bad)} edges shared by more than two faces',
                                         'separate or delete the extra faces in the DCC',
                                         edges=len(bad), first=bad[:_FIRST].tolist()))
        return issues


@register_check
class NormalsCheck(Check):
    """Normals must exist on polygonal meshes (when the profile requires them) and be unit length."""

    id = 'mesh.normals'
    description = 'Normals present (polygonal meshes) and unit length.'
    repair_order = 60

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, _ in _meshes(ctx, valid=True):
            normals = _normals(mesh)
            if normals is None:
                if _needs_normals(mesh, ctx):
                    issues.append(_unfixable(self.issue(
                        Severity.WARNING, mesh.GetPath(), 'polygonal mesh has no normals',
                        'export normals from the DCC, or repair with include_appearance=["mesh.normals_compute"] '
                        '(smooth normals; changes shading)')))
                continue
            lengths = np.linalg.norm(_vectors(normals), axis=1)
            zero = int((lengths < 1e-12).sum())
            not_unit = int(((lengths >= 1e-12) & (np.abs(lengths - 1) > 1e-3)).sum())
            if zero or not_unit:
                issue = self.issue(Severity.WARNING, mesh.GetPath(),
                                   f'{zero} zero-length and {not_unit} non-unit normals',
                                   'normalise (auto-repair); zero-length normals must be re-exported',
                                   zero_length=zero, not_unit=not_unit)
                issues.append(issue if not_unit else _unfixable(issue))
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        for mesh, _ in _meshes_for(ctx, issues):
            normals = _normals(mesh)
            if normals is None:
                continue
            if is_time_sampled(normals.values_attr):
                log.warning('%s: time-sampled %s; not normalising', mesh.GetPath(), normals.values_attr.GetName())
                continue
            stored = np.asarray(read_attr(normals.values_attr))
            vectors = _vectors(normals)
            lengths = np.linalg.norm(vectors, axis=1, keepdims=True)
            vectors = np.where(lengths >= 1e-12, vectors / np.maximum(lengths, 1e-12), vectors)
            normals.values_attr.Set(normals.values_attr.GetTypeName().type.pythonClass.FromNumpy(
                np.ascontiguousarray(vectors.astype(stored.dtype))))
            fixed += 1
        return fixed


@register_check
class NormalsComputeCheck(Check):
    """Offers computed smooth normals for polygonal meshes without normals (changes shading; opt-in)."""

    id = 'mesh.normals_compute'
    description = 'Smooth normals can be computed for meshes without normals.'
    repair_order = 61
    repair_changes_appearance = True

    def check(self, ctx: CheckContext) -> list[Issue]:
        return [self.issue(Severity.INFO, mesh.GetPath(), 'smooth vertex normals can be computed',
                           'repair with include_appearance=["mesh.normals_compute"]; hard edges are lost')
                for mesh, _ in _meshes(ctx, valid=True)
                if _normals(mesh) is None and _needs_normals(mesh, ctx)]

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        for mesh, md in _meshes_for(ctx, issues):
            if is_time_sampled(mesh.GetPointsAttr()):
                log.warning('%s: time-sampled points; normals not computed', mesh.GetPath())
                continue
            mesh.GetNormalsAttr().Set(_vertex_normals(md).astype(np.float32).tolist())
            mesh.SetNormalsInterpolation(UsdGeom.Tokens.vertex)
            fixed += 1
        return fixed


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
class SubdivisionSchemeCheck(Check):
    """``subdivisionScheme`` should be authored: USD's fallback makes every mesh a Catmull-Clark surface.

    Converters (e.g. GLB to USD) often leave it unauthored, so renderers subdivide polygonal meshes and
    normals are treated as optional. Authoring ``none`` changes how renderers draw the mesh, so the
    repair is opt-in.
    """

    id = 'mesh.subdivision_scheme'
    description = 'subdivisionScheme is authored.'
    repair_order = 59
    repair_changes_appearance = True

    def check(self, ctx: CheckContext) -> list[Issue]:
        return [self.issue(Severity.WARNING, mesh.GetPath(),
                           'subdivisionScheme not authored; USD treats the mesh as a catmullClark subdivision surface',
                           'author subdivisionScheme = "none" on polygonal (game, scan, generated) meshes; repair '
                           'with include_appearance=["mesh.subdivision_scheme"]')
                for mesh, md in _meshes(ctx) if md.num_faces and not mesh.GetSubdivisionSchemeAttr().HasAuthoredValue()]

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        for mesh, _ in _meshes_for(ctx, issues):
            mesh.GetSubdivisionSchemeAttr().Set(UsdGeom.Tokens.none)
            fixed += 1
        return fixed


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
            except EditRefusedError as err:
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


@register_check
class UnusedVerticesCheck(Check):
    """Points that no face uses."""

    id = 'mesh.unused_vertices'
    description = 'Every point is used by a face.'
    repair_order = 50

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx, valid=True):
            unused = np.setdiff1d(np.arange(md.num_points), md.indices)
            if len(unused):
                issues.append(self.issue(Severity.WARNING, mesh.GetPath(), f'{len(unused)} unused vertices',
                                         'remove them (auto-repair) or delete loose vertices in the DCC',
                                         points=len(unused), first=unused[:_FIRST].tolist()))
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        return sum(_logged(remove_unused_points, mesh) for mesh, md in _meshes_for(ctx, issues) if topology_ok(md))


@register_check
class UVCheck(Check):
    """UV sets: present when the profile requires them, within the profile's count, no zero-area faces."""

    id = 'mesh.uvs'
    description = 'UVs present, within the UV set limit, with no zero-area UV faces.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for mesh, md in _meshes(ctx, valid=True):
            uvs = uv_primvars(mesh)
            path = mesh.GetPath()
            if not uvs:
                issues.append(self.issue(Severity.ERROR if ctx.profile.require_uvs else Severity.WARNING, path,
                                         'no UV set', 'unwrap the mesh (texturing and lightmaps need UVs)'))
                continue
            limit = ctx.profile.max_uv_sets
            if limit is not None and len(uvs) > limit:
                issues.append(self.issue(Severity.WARNING, path, f'{len(uvs)} UV sets; the target allows {limit}',
                                         'remove the unused UV sets', uv_sets=len(uvs), max=limit))
            first = next((pv for pv in uvs if pv.name == 'st'), uvs[0])
            corners = _corner_values(first, md)
            if corners is None:
                continue
            faces = np.flatnonzero(_uv_areas(corners, md) <= ctx.profile.uv_area_tolerance)
            if len(faces):
                issues.append(self.issue(Severity.WARNING, path, f'{len(faces)} faces with zero UV area in '
                                         f'{first.name}', 'unwrap those faces (they break tangents and baking)',
                                         uv_set=first.name, faces=len(faces), first=faces[:_FIRST].tolist()))
        return issues


def _bad_faces(md: MeshData) -> np.ndarray:
    """Boolean per face: fewer than 3 corners or a corner index out of range (needs matching counts)."""
    bad_corner = (md.indices < 0) | (md.indices >= md.num_points)
    face_of = np.repeat(np.arange(md.num_faces), md.counts)
    return (np.bincount(face_of, weights=bad_corner, minlength=md.num_faces) > 0) | (md.counts < 3)


def _corner_values(pv: PrimvarData, md: MeshData) -> np.ndarray | None:
    """The primvar's value at every face corner, or None for other interpolations or wrong sizes."""
    values = _flat_values(pv)
    if pv.interpolation == UsdGeom.Tokens.faceVarying and len(values) == len(md.indices):
        return values
    if pv.interpolation in (UsdGeom.Tokens.vertex, UsdGeom.Tokens.varying) and len(values) == md.num_points:
        return values[md.indices]
    return None


def _delete_collapsed_faces(mesh: UsdGeom.Mesh) -> None:
    """Delete faces left with fewer than 3 distinct corners (e.g. by welding), then their unused points."""
    md = MeshData.from_mesh(mesh)
    edges = face_edges(md)
    repeated = np.bincount(np.repeat(np.arange(md.num_faces), md.counts), weights=edges[:, 0] == edges[:, 1],
                           minlength=md.num_faces)
    collapsed = np.flatnonzero(md.counts - repeated < 3)
    if len(collapsed) and _logged(delete_faces, mesh, collapsed):
        _logged(remove_unused_points, mesh)

def _extent(md: MeshData) -> np.ndarray:
    """Axis-aligned bounds of the points as ``[[min], [max]]``."""
    return np.stack([md.points.min(axis=0), md.points.max(axis=0)])


def _flat_values(pv: PrimvarData) -> np.ndarray:
    """The primvar's values with indices applied (one row per element)."""
    values = np.asarray(read_attr(pv.values_attr))
    if pv.indices_attr is not None:
        indices = np.asarray(read_attr(pv.indices_attr), np.int64)
        if len(indices) and (indices.min() < 0 or indices.max() >= len(values)):
            return np.zeros((0,) + values.shape[1:])
        values = values[indices]
    return values


def _logged(edit, mesh: UsdGeom.Mesh, *args) -> int:
    """Run a mesh edit; a refused edit (animated or blend-shape mesh) is logged and skipped (0)."""
    try:
        return edit(mesh, *args)
    except EditRefusedError as err:
        log.warning('%s', err)
        return 0


def _meshes(ctx: CheckContext, valid: bool = False) -> Iterator[tuple[UsdGeom.Mesh, MeshData]]:
    """Every mesh of the stage with its arrays; with ``valid``, only meshes whose topology is sound."""
    for mesh in traverse_meshes(ctx.stage):
        md = MeshData.from_mesh(mesh)
        if not valid or topology_ok(md):
            yield mesh, md


def _meshes_for(ctx: CheckContext, issues: list[Issue]) -> Iterator[tuple[UsdGeom.Mesh, MeshData]]:
    """The meshes named by ``issues``, with their current arrays."""
    for path in dict.fromkeys(i.prim for i in issues):
        mesh = UsdGeom.Mesh(ctx.stage.GetPrimAtPath(path))
        if mesh:
            yield mesh, MeshData.from_mesh(mesh)


def _needs_normals(mesh: UsdGeom.Mesh, ctx: CheckContext) -> bool:
    """True when the profile requires normals and the mesh is polygonal (subdivision meshes compute their own)."""
    return ctx.profile.require_normals and mesh.GetSubdivisionSchemeAttr().Get() == UsdGeom.Tokens.none


def _normals(mesh: UsdGeom.Mesh) -> PrimvarData | None:
    """The mesh's normals (``primvars:normals`` or ``normals``), or None."""
    return next((pv for pv in mesh_primvars(mesh) if pv.name == 'normals'), None)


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


def _representatives(mesh: UsdGeom.Mesh, md: MeshData, ctx: CheckContext) -> np.ndarray | None:
    """For every point, the lowest-index point it duplicates (position and vertex data), or None if undefined."""
    diagonal = bbox_diagonal(md.points)
    if diagonal == 0.0:
        return None  # every point coincides: mesh.degenerate_faces reports it
    columns = [np.round(md.points / (ctx.profile.weld_tolerance * diagonal))]
    for pv in mesh_primvars(mesh):
        if pv.interpolation not in (UsdGeom.Tokens.vertex, UsdGeom.Tokens.varying):
            continue
        values = _flat_values(pv)
        if len(values) != md.num_points * pv.element_size:
            return None  # mesh.primvar_size reports it
        columns.append(np.round(values.astype(np.float64).reshape(md.num_points, -1), 6))
    _, inverse = np.unique(np.concatenate(columns, axis=1), axis=0, return_inverse=True)
    inverse = inverse.ravel()
    lowest = np.full(inverse.max() + 1, md.num_points)
    np.minimum.at(lowest, inverse, np.arange(md.num_points))
    return lowest[inverse]


def _unfixable(issue: Issue) -> Issue:
    """Mark an issue as not auto-repairable (its check repairs other cases)."""
    return dataclasses.replace(issue, repairable=False)


def _uv_areas(corners: np.ndarray, md: MeshData) -> np.ndarray:
    """Area of every face in UV space (shoelace formula over the face's corners)."""
    nxt = np.arange(1, len(md.indices) + 1)
    ends = md.face_starts + md.counts - 1
    nxt[ends] = md.face_starts
    uv = corners.astype(np.float64).reshape(len(corners), -1)[:, :2]
    cross = uv[:, 0] * uv[nxt, 1] - uv[nxt, 0] * uv[:, 1]
    face_of = np.repeat(np.arange(md.num_faces), md.counts)
    return 0.5 * np.abs(np.bincount(face_of, weights=cross, minlength=md.num_faces))


def _vectors(normals: PrimvarData) -> np.ndarray:
    """The normals' stored vectors (not expanded through indices) as ``(N, 3)`` floats."""
    return np.asarray(read_attr(normals.values_attr)).astype(np.float64).reshape(-1, 3)


def _vertex_normals(md: MeshData) -> np.ndarray:
    """Area-weighted smooth normals per point."""
    nxt = np.arange(1, len(md.indices) + 1)
    nxt[md.face_starts + md.counts - 1] = md.face_starts
    corners = md.points[md.indices]
    face_of = np.repeat(np.arange(md.num_faces), md.counts)
    crosses = np.cross(corners, corners[nxt])
    face_vectors = np.stack([np.bincount(face_of, weights=crosses[:, k], minlength=md.num_faces)
                             for k in range(3)], axis=1)
    point_vectors = np.zeros_like(md.points)
    np.add.at(point_vectors, md.indices, face_vectors[face_of])
    lengths = np.linalg.norm(point_vectors, axis=1, keepdims=True)
    return np.where(lengths > 0, point_vectors / np.maximum(lengths, 1e-30), point_vectors)
