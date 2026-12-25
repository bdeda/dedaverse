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
"""Geometry helpers for the checks: mesh arrays as numpy, primvar access and traversal."""
from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import numpy as np
from pxr import Usd, UsdGeom

__all__ = ['MeshData', 'PrimvarData', 'bbox_diagonal', 'face_areas', 'face_edges', 'is_time_sampled',
           'mesh_primvars', 'primvar_expected_size', 'read_attr', 'topology_ok', 'traverse_meshes',
           'traverse_prims', 'uv_primvars']

_UV_TYPES = {'texCoord2f[]', 'texCoord2d[]', 'texCoord2h[]', 'float2[]', 'double2[]', 'half2[]'}


@dataclass
class MeshData:
    """A mesh's topology and points as numpy arrays.

    Attributes:
        points: ``(N, 3)`` float64 point positions.
        counts: Vertices per face.
        indices: Point index of every face corner.
    """

    points: np.ndarray
    counts: np.ndarray
    indices: np.ndarray

    @property
    def face_starts(self) -> np.ndarray:
        """Index of each face's first corner in :attr:`indices`."""
        return np.concatenate(([0], np.cumsum(self.counts)[:-1])).astype(np.int64) if len(self.counts) else \
            np.zeros(0, np.int64)

    @classmethod
    def from_mesh(cls, mesh: UsdGeom.Mesh) -> MeshData:
        """Read ``mesh`` (see :func:`read_attr` for the time used); missing arrays come back empty."""
        points = read_attr(mesh.GetPointsAttr())
        counts = read_attr(mesh.GetFaceVertexCountsAttr())
        indices = read_attr(mesh.GetFaceVertexIndicesAttr())
        return cls(np.asarray(points if points is not None else [], np.float64).reshape(-1, 3),
                   np.asarray(counts if counts is not None else [], np.int64),
                   np.asarray(indices if indices is not None else [], np.int64))

    @property
    def num_faces(self) -> int:
        """Number of faces."""
        return len(self.counts)

    @property
    def num_points(self) -> int:
        """Number of points."""
        return len(self.points)


@dataclass
class PrimvarData:
    """A primvar-like attribute of a mesh (a ``primvars:*`` attribute or the ``normals`` attribute).

    Attributes:
        name: Base name, e.g. ``'st'`` or ``'normals'``.
        values_attr: The attribute holding the values.
        interpolation: ``constant``, ``uniform``, ``vertex``, ``varying`` or ``faceVarying``.
        element_size: Values per element.
        indices_attr: The authored ``:indices`` attribute of an indexed primvar, else None.
    """

    name: str
    values_attr: Usd.Attribute
    interpolation: str
    element_size: int
    indices_attr: Usd.Attribute | None


def bbox_diagonal(points: np.ndarray) -> float:
    """Return the length of the axis-aligned bounding box diagonal of ``points`` (0.0 when empty)."""
    if points.size == 0:
        return 0.0
    return float(np.linalg.norm(points.max(axis=0) - points.min(axis=0)))


def face_areas(md: MeshData) -> np.ndarray:
    """Return each face's area (Newell's method; faces with fewer than 3 corners get 0).

    Only meaningful when :func:`topology_ok` holds for the corners involved.
    """
    corners = md.points[md.indices]
    crosses = np.cross(corners, corners[_next_corner(md)])
    face_of = np.repeat(np.arange(md.num_faces), md.counts)
    total = np.stack([np.bincount(face_of, weights=crosses[:, k], minlength=md.num_faces) for k in range(3)],
                     axis=1) if len(corners) else np.zeros((md.num_faces, 3))
    areas = 0.5 * np.linalg.norm(total, axis=1)
    areas[md.counts < 3] = 0.0
    return areas


def face_edges(md: MeshData) -> np.ndarray:
    """Return every face edge as a ``(E, 2)`` array of point indices, each row sorted ascending."""
    edges = np.stack([md.indices, md.indices[_next_corner(md)]], axis=1)
    return np.sort(edges, axis=1)


def is_time_sampled(attr: Usd.Attribute) -> bool:
    """Return True when ``attr`` has authored time samples."""
    return attr.GetNumTimeSamples() > 0


def mesh_primvars(mesh: UsdGeom.Mesh) -> list[PrimvarData]:
    """Return the mesh's authored primvars plus its ``normals`` attribute.

    The plain ``normals`` attribute is skipped when ``primvars:normals`` is authored (it wins in USD).
    """
    out = []
    for pv in UsdGeom.PrimvarsAPI(mesh).GetPrimvarsWithAuthoredValues():
        indices = pv.GetIndicesAttr()
        out.append(PrimvarData(str(pv.GetPrimvarName()), pv.GetAttr(), str(pv.GetInterpolation()),
                               pv.GetElementSize(), indices if indices and indices.HasAuthoredValue() else None))
    normals = mesh.GetNormalsAttr()
    if normals.HasAuthoredValue() and not any(p.name == 'normals' for p in out):
        out.append(PrimvarData('normals', normals, str(mesh.GetNormalsInterpolation()), 1, None))
    return out


def primvar_expected_size(interpolation: str, md: MeshData) -> int | None:
    """Return how many elements a primvar with ``interpolation`` needs on ``md`` (None if unknown)."""
    return {'constant': 1, 'uniform': md.num_faces, 'vertex': md.num_points, 'varying': md.num_points,
            'faceVarying': len(md.indices)}.get(interpolation)


def read_attr(attr: Usd.Attribute) -> Any:
    """Return ``attr``'s default value, else its first time sample, else None."""
    value = attr.Get(Usd.TimeCode.Default())
    if value is None and is_time_sampled(attr):
        value = attr.Get(attr.GetTimeSamples()[0])
    return value


def topology_ok(md: MeshData) -> bool:
    """Return True when the mesh has faces, every face has 3+ corners and every index is in range."""
    return bool(md.num_faces and len(md.indices) == int(md.counts.sum()) and (md.counts >= 3).all()
                and md.indices.min() >= 0 and md.indices.max() < md.num_points)


def traverse_meshes(stage: Usd.Stage) -> Iterator[UsdGeom.Mesh]:
    """Yield every active, defined mesh once (see :func:`traverse_prims`)."""
    for prim in traverse_prims(stage):
        if prim.IsA(UsdGeom.Mesh):
            yield UsdGeom.Mesh(prim)


def traverse_prims(stage: Usd.Stage) -> Iterator[Usd.Prim]:
    """Yield every active, defined, non-abstract prim once.

    Prims inside instances are yielded as their prototype prim, so a prototype shared by many
    instances is visited (and reported) once.
    """
    seen = set()
    for prim in Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies(Usd.PrimDefaultPredicate)):
        if prim.IsInstanceProxy():
            prim = prim.GetPrimInPrototype()
        if prim.GetPath() not in seen:
            seen.add(prim.GetPath())
            yield prim


def uv_primvars(mesh: UsdGeom.Mesh) -> list[PrimvarData]:
    """Return the mesh's UV sets: 2-component primvars with a texture-coordinate role or named ``st*``/``uv*``."""
    out = []
    for pv in mesh_primvars(mesh):
        type_name = pv.values_attr.GetTypeName()
        if str(type_name) not in _UV_TYPES:
            continue
        if type_name.role == 'TextureCoordinate' or pv.name.lower().startswith(('st', 'uv')):
            out.append(pv)
    return out


def _next_corner(md: MeshData) -> np.ndarray:
    """Return, for every corner, the index of the next corner of the same face (wrapping)."""
    nxt = np.arange(1, len(md.indices) + 1)
    ends = md.face_starts + md.counts - 1
    valid = (md.counts > 0) & (ends < len(md.indices))
    nxt[ends[valid]] = md.face_starts[valid]
    return np.minimum(nxt, max(len(md.indices) - 1, 0))
