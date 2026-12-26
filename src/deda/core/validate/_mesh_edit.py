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
"""Topology edits that keep every per-face, per-corner and per-point array in step.

All edits write at the default time code. They refuse (:class:`EditRefusedError`) to touch a mesh whose
affected attributes are animated, so a repair can never hide animation behind a default value, and refuse
point edits on meshes with blend shapes, subdivision corners/creases or point/edge subsets, which are
indexed by point.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence

import numpy as np
from pxr import Usd, UsdGeom, UsdSkel

from ._geom import MeshData, PrimvarData, face_edges, is_time_sampled, mesh_primvars, read_attr

__all__ = ['EditRefusedError', 'TimeSampledError', 'delete_faces', 'remove_unused_points', 'weld_points']

log = logging.getLogger(__name__)


class EditRefusedError(RuntimeError):
    """An edit was refused before anything was written."""


class TimeSampledError(EditRefusedError):
    """An attribute an edit would rewrite is time-sampled."""


def delete_faces(mesh: UsdGeom.Mesh, faces: Sequence[int]) -> int:
    """Delete faces, remapping uniform and faceVarying primvars, face subsets and hole indices.

    Points are kept; call :func:`remove_unused_points` afterwards to drop the ones no longer used.

    Args:
        mesh: The mesh to edit.
        faces: Face indices to delete; out-of-range indices are ignored.

    Returns:
        The number of faces deleted.

    Raises:
        TimeSampledError: If an affected attribute (points included) is time-sampled (nothing is written).
    """
    md = MeshData.from_mesh(mesh)
    faces = np.asarray(faces, np.int64)
    faces = np.unique(faces[(faces >= 0) & (faces < md.num_faces)])
    if faces.size == 0:
        return 0
    targets = _FaceTargets(mesh)
    _refuse_time_samples(mesh, targets.attrs())
    _apply_face_deletion(mesh, md, faces, targets)
    return len(faces)


def remove_unused_points(mesh: UsdGeom.Mesh) -> int:
    """Remove points no face uses, remapping vertex/varying primvars (honouring ``elementSize``).

    The extent is recomputed when it was authored.

    Args:
        mesh: The mesh to edit.

    Returns:
        The number of points removed.

    Raises:
        EditRefusedError: If the mesh has blend shapes, subdivision corners/creases or point/edge subsets, or
            (``TimeSampledError``) an affected attribute is time-sampled; nothing is written.
    """
    md = MeshData.from_mesh(mesh)
    used = np.zeros(md.num_points, bool)
    used[md.indices[(md.indices >= 0) & (md.indices < md.num_points)]] = True
    if used.all():
        return 0
    per_point, extra = _refuse_point_edit(mesh)
    new_index = np.cumsum(used) - 1
    _write(mesh.GetPointsAttr(), md.points[used])
    _write(mesh.GetFaceVertexIndicesAttr(), new_index[md.indices])
    for pv in per_point:
        _slice_elements(mesh, pv, used)
    for attr in extra:
        _write(attr, np.asarray(attr.Get())[used])
    if mesh.GetExtentAttr().HasAuthoredValue():
        extent = UsdGeom.Boundable.ComputeExtentFromPlugins(mesh, Usd.TimeCode.Default())
        if extent is not None:
            mesh.GetExtentAttr().Set(extent)
    return int((~used).sum())


def weld_points(mesh: UsdGeom.Mesh, representative: np.ndarray) -> int:
    """Point every face corner at its representative point, delete faces that collapse, drop unused points.

    Every attribute the three steps rewrite is checked first, so a refused weld writes nothing.

    Args:
        mesh: The mesh to edit.
        representative: ``representative[i]`` is the point index that point ``i`` merges into.

    Returns:
        The number of points removed.

    Raises:
        EditRefusedError: If the mesh has blend shapes, subdivision corners/creases or point/edge subsets, or
            (``TimeSampledError``) an affected attribute, including the values of an indexed per-point
            primvar, is time-sampled; nothing is written.
    """
    md = MeshData.from_mesh(mesh)
    per_point, _ = _refuse_point_edit(mesh)
    targets = _FaceTargets(mesh)
    _refuse_time_samples(mesh, targets.attrs() + [p.values_attr for p in per_point])
    welded = MeshData(md.points, md.counts, np.asarray(representative, np.int64)[md.indices])
    _write(mesh.GetFaceVertexIndicesAttr(), welded.indices)
    edges = face_edges(welded)
    repeated = np.bincount(np.repeat(np.arange(welded.num_faces), welded.counts),
                           weights=edges[:, 0] == edges[:, 1], minlength=welded.num_faces)
    collapsed = np.flatnonzero(welded.counts - repeated < 3)
    if len(collapsed):
        _apply_face_deletion(mesh, welded, collapsed, targets)
    return remove_unused_points(mesh)


class _FaceTargets:
    """The attributes a face deletion rewrites."""

    def __init__(self, mesh: UsdGeom.Mesh) -> None:
        primvars = mesh_primvars(mesh)
        self.mesh = mesh
        self.per_face = [p for p in primvars if p.interpolation == UsdGeom.Tokens.uniform]
        self.per_corner = [p for p in primvars if p.interpolation == UsdGeom.Tokens.faceVarying]
        self.subsets = [s for s in UsdGeom.Subset.GetAllGeomSubsets(mesh) if s.GetElementTypeAttr().Get() == 'face']
        self.holes = mesh.GetHoleIndicesAttr() if mesh.GetHoleIndicesAttr().HasAuthoredValue() else None

    def attrs(self) -> list[Usd.Attribute]:
        """Every attribute that must not be time-sampled."""
        mesh = self.mesh
        return ([mesh.GetPointsAttr(), mesh.GetFaceVertexCountsAttr(), mesh.GetFaceVertexIndicesAttr()]
                + [_target(p) for p in self.per_face + self.per_corner]
                + [s.GetIndicesAttr() for s in self.subsets] + ([self.holes] if self.holes else []))


def _apply_face_deletion(mesh: UsdGeom.Mesh, md: MeshData, faces: np.ndarray, targets: _FaceTargets) -> None:
    """Write the topology, primvars, subsets and holes without ``faces`` (already checked for time samples)."""
    keep_face = np.ones(md.num_faces, bool)
    keep_face[faces] = False
    keep_corner = np.repeat(keep_face, md.counts)
    _write(mesh.GetFaceVertexCountsAttr(), md.counts[keep_face])
    _write(mesh.GetFaceVertexIndicesAttr(), md.indices[keep_corner])
    for pv in targets.per_face:
        _slice_elements(mesh, pv, keep_face)
    for pv in targets.per_corner:
        _slice_elements(mesh, pv, keep_corner)
    new_index = np.cumsum(keep_face) - 1
    for attr in [s.GetIndicesAttr() for s in targets.subsets] + ([targets.holes] if targets.holes else []):
        indices = np.asarray(attr.Get() or [], np.int64)
        indices = indices[(indices >= 0) & (indices < md.num_faces)]
        _write(attr, new_index[indices[keep_face[indices]]])


def _refuse_point_edit(mesh: UsdGeom.Mesh) -> tuple[list[PrimvarData], list[Usd.Attribute]]:
    """Refuse point edits that would break point-indexed or animated data; return the per-point primvars and attributes.

    Raises:
        EditRefusedError: If the mesh has blend shapes, subdivision corners/creases or point/edge subsets, or
            an affected attribute is time-sampled.
    """
    binding = UsdSkel.BindingAPI(mesh.GetPrim())
    if binding.GetBlendShapeTargetsRel().GetTargets() or binding.GetBlendShapesAttr().HasAuthoredValue():
        raise EditRefusedError(f'{mesh.GetPath()}: has blend shapes (offsets are indexed by point); not editing '
                               'points')
    if any(is_time_sampled(attr) or len(attr.Get() or [])
           for attr in (mesh.GetCornerIndicesAttr(), mesh.GetCreaseIndicesAttr())):
        raise EditRefusedError(f'{mesh.GetPath()}: has subdivision corners or creases (indexed by point); not '
                               'editing points')
    for subset in UsdGeom.Subset.GetAllGeomSubsets(mesh):
        element_type, indices = subset.GetElementTypeAttr().Get(), subset.GetIndicesAttr()
        if element_type in (UsdGeom.Tokens.point, UsdGeom.Tokens.edge) and (is_time_sampled(indices)
                                                                            or len(indices.Get() or [])):
            raise EditRefusedError(f'{mesh.GetPath()}: has {element_type} subset {subset.GetPrim().GetName()} '
                                   '(indexed by point); not editing points')
    per_point = [p for p in mesh_primvars(mesh)
                 if p.interpolation in (UsdGeom.Tokens.vertex, UsdGeom.Tokens.varying)]
    extra = [a for a in (mesh.GetVelocitiesAttr(), mesh.GetAccelerationsAttr()) if a.HasAuthoredValue()]
    _refuse_time_samples(mesh, [mesh.GetPointsAttr(), mesh.GetFaceVertexIndicesAttr()]
                         + [_target(p) for p in per_point] + extra)
    return per_point, extra


def _refuse_time_samples(mesh: UsdGeom.Mesh, attrs: list[Usd.Attribute]) -> None:
    """Raise TimeSampledError naming the mesh when any of ``attrs`` is time-sampled."""
    animated = [a.GetName() for a in attrs if is_time_sampled(a)]
    if animated:
        raise TimeSampledError(f'{mesh.GetPath()}: time-sampled {", ".join(animated)}; not editing')


def _slice_elements(mesh: UsdGeom.Mesh, pv: PrimvarData, keep: np.ndarray) -> None:
    """Keep the elements of ``pv`` (its indices when indexed) where ``keep`` is True."""
    attr = _target(pv)
    array = np.asarray(read_attr(attr))
    if len(array) % len(keep):
        log.warning('%s: %s has %d values for %d elements; left unchanged', mesh.GetPath(), attr.GetName(),
                    len(array), len(keep))
        return
    group = len(array) // len(keep)
    array = array.reshape((len(keep), group) + array.shape[1:])[keep]
    _write(attr, array.reshape((-1,) + array.shape[2:]))


def _target(pv: PrimvarData) -> Usd.Attribute:
    """The attribute whose elements follow the topology: the indices of an indexed primvar, else the values."""
    return pv.indices_attr if pv.indices_attr is not None else pv.values_attr


def _write(attr: Usd.Attribute, array: np.ndarray) -> None:
    """Set ``attr`` at the default time from a numpy array of its element type."""
    vt_type = attr.GetTypeName().type.pythonClass
    attr.Set(vt_type.FromNumpy(np.ascontiguousarray(array)))
