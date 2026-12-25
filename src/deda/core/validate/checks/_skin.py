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
"""Skinning checks (UsdSkel): binding, joint indices, influences per vertex, weights and skeleton transforms."""
from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np
from pxr import UsdGeom, UsdSkel

from .._geom import MeshData, is_time_sampled, read_attr, traverse_meshes, traverse_prims
from .._registry import register_check
from .._types import Check, CheckContext, Issue, Severity

log = logging.getLogger(__name__)


@register_check
class BindingCheck(Check):
    """A skinned mesh must resolve a skeleton and carry a geomBindTransform."""

    id = 'skin.binding'
    description = 'Skinned meshes resolve a skeleton and have a geomBindTransform.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for skin in _skins(ctx):
            path = skin.mesh.GetPath()
            if not skin.binding.GetInheritedSkeleton():
                issues.append(self.issue(Severity.ERROR, path, 'skinned mesh has no skeleton bound',
                                         'bind the skeleton (skel:skeleton) on the mesh or an ancestor'))
            bind = UsdGeom.PrimvarsAPI(skin.mesh).FindPrimvarWithInheritance('skel:geomBindTransform')
            if not bind or not bind.HasAuthoredValue():
                issues.append(self.issue(Severity.WARNING, path, 'no geomBindTransform authored',
                                         'author primvars:skel:geomBindTransform (the mesh transform at bind time)'))
        return issues


@register_check
class IndicesCheck(Check):
    """Joint indices and weights must line up with the points and reference existing joints."""

    id = 'skin.indices'
    description = 'Joint indices/weights sized for the points and within the joint list.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for skin in _skins(ctx):
            problem = skin.problem()
            if problem:
                issues.append(self.issue(Severity.ERROR, skin.mesh.GetPath(), problem,
                                         're-export the skin weights', joints=len(skin.joints)))
        return issues


@register_check
class InfluencesCheck(Check):
    """Vertices may not use more joints than the target engine supports."""

    id = 'skin.influences'
    description = 'Influences per vertex within the profile limit.'
    repair_order = 70
    repair_changes_appearance = True  # dropping non-zero influences changes how the mesh deforms

    def check(self, ctx: CheckContext) -> list[Issue]:
        limit = ctx.profile.max_influences
        issues = []
        for skin in _skins(ctx, valid=True):
            if limit is None or skin.element_size <= limit:
                continue
            over = int(((skin.weights_2d() != 0).sum(axis=1) > limit).sum())
            if over:
                issues.append(self.issue(Severity.WARNING, skin.mesh.GetPath(),
                                         f'{over} vertices use more than {limit} joints',
                                         f'limit influences to {limit} (opt-in repair: include_appearance='
                                         '["skin.influences"] keeps the largest and renormalises)',
                                         element_size=skin.element_size, max=limit, vertices=over))
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        limit = ctx.profile.max_influences
        fixed = 0
        for skin in _skins(ctx, valid=True, paths={i.prim for i in issues}):
            if skin.animated():
                continue
            weights = skin.weights_2d()
            order = np.argsort(-weights, axis=1, kind='stable')[:, :limit]
            kept = np.take_along_axis(weights, order, axis=1)
            sums = kept.sum(axis=1, keepdims=True)
            kept = np.where(sums > 0, kept / np.where(sums > 0, sums, 1), kept)
            indices = np.take_along_axis(skin.indices.reshape(weights.shape), order, axis=1)
            skin.write(indices, kept, limit)
            fixed += 1
        return fixed


@register_check
class SkeletonTransformsCheck(Check):
    """A skeleton's bind and rest transforms need one matrix per joint."""

    id = 'skel.transforms'
    description = 'Skeleton bind/rest transform counts match the joints.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for prim in traverse_prims(ctx.stage):
            skel = UsdSkel.Skeleton(prim)
            if not skel:
                continue
            joints = len(read_attr(skel.GetJointsAttr()) or [])
            for attr in (skel.GetBindTransformsAttr(), skel.GetRestTransformsAttr()):
                value = read_attr(attr)
                if value is not None and len(value) != joints:
                    issues.append(self.issue(Severity.ERROR, prim.GetPath(),
                                             f'{attr.GetName()} has {len(value)} matrices for {joints} joints',
                                             're-export the skeleton'))
        return issues


@register_check
class WeightsCheck(Check):
    """Each vertex's weights must be non-negative and sum to 1."""

    id = 'skin.weights'
    description = 'Skin weights non-negative and normalised.'
    repair_order = 80

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        tolerance = ctx.profile.weight_tolerance
        for skin in _skins(ctx, valid=True):
            path = skin.mesh.GetPath()
            weights = skin.weights_2d()
            sums = weights.sum(axis=1)
            negative = int((weights < 0).any(axis=1).sum())
            zero = int((np.abs(weights).sum(axis=1) == 0).sum())
            off = int(((np.abs(sums - 1) > tolerance) & (sums > 0) & ~(weights < 0).any(axis=1)).sum())
            if negative:
                issues.append(_unfixable(self.issue(Severity.ERROR, path, f'{negative} vertices with negative '
                                                    'weights', 're-export the skin weights', vertices=negative)))
            if zero:
                issues.append(_unfixable(self.issue(Severity.ERROR, path, f'{zero} vertices with no weight',
                                                    'weight those vertices to a joint', vertices=zero)))
            if off:
                issues.append(self.issue(Severity.WARNING, path, f'{off} vertices whose weights do not sum to 1',
                                         'normalise the weights (auto-repair)', vertices=off))
        return issues

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        tolerance = ctx.profile.weight_tolerance
        fixed = 0
        paths = {i.prim for i in issues if i.repairable}
        for skin in _skins(ctx, valid=True, paths=paths):
            if skin.animated():
                continue
            weights = skin.weights_2d()
            sums = weights.sum(axis=1)
            fix = (np.abs(sums - 1) > tolerance) & (sums > 0) & ~(weights < 0).any(axis=1)
            weights[fix] /= sums[fix, None]
            skin.write(skin.indices.reshape(weights.shape), weights, skin.element_size)
            fixed += int(fix.sum())
        return fixed


@dataclass
class _Skin:
    """A skinned mesh's binding data as numpy arrays."""

    mesh: UsdGeom.Mesh
    binding: UsdSkel.BindingAPI
    md: MeshData
    indices: np.ndarray
    weights: np.ndarray | None
    element_size: int
    constant: bool
    joints: list

    def animated(self) -> bool:
        """True (and logged) when the indices or weights are time-sampled."""
        attrs = [self.binding.GetJointIndicesAttr(), self.binding.GetJointWeightsAttr()]
        animated = [a.GetName() for a in attrs if is_time_sampled(a)]
        if animated:
            log.warning('%s: time-sampled %s; not editing', self.mesh.GetPath(), ', '.join(animated))
        return bool(animated)

    def problem(self) -> str:
        """Describe what is inconsistent in the indices and weights ('' when they are usable)."""
        if self.weights is None:
            return 'primvars:skel:jointWeights is missing'
        expected = self.element_size * (1 if self.constant else self.md.num_points)
        if len(self.indices) != expected or len(self.weights) != expected:
            return (f'{len(self.indices)} joint indices and {len(self.weights)} weights; expected {expected} '
                    f'({self.element_size} per vertex)')
        if len(self.indices) and (self.indices.min() < 0 or self.indices.max() >= len(self.joints)):
            return f'joint indices out of range for {len(self.joints)} joints'
        return ''

    def weights_2d(self) -> np.ndarray:
        """Weights as ``(vertices, element_size)``."""
        return self.weights.astype(np.float64).reshape(-1, self.element_size)

    def write(self, indices: np.ndarray, weights: np.ndarray, element_size: int) -> None:
        """Author indices and weights with a (possibly new) element size."""
        for primvar, values in ((self.binding.GetJointIndicesPrimvar(), indices.astype(np.int32)),
                                (self.binding.GetJointWeightsPrimvar(), weights.astype(np.float32))):
            primvar.Set(values.ravel().tolist())
            primvar.SetElementSize(element_size)


def _skins(ctx: CheckContext, valid: bool = False, paths: set[str] | None = None) -> Iterator[_Skin]:
    """Every skinned mesh; with ``valid``, only those whose indices and weights are consistent."""
    meshes = traverse_meshes(ctx.stage) if paths is None else \
        [m for m in (UsdGeom.Mesh(ctx.stage.GetPrimAtPath(p)) for p in sorted(paths)) if m]
    for mesh in meshes:
        skin = _skin(mesh)
        if skin is None:
            continue
        if valid and skin.problem():
            continue
        yield skin


def _skin(mesh: UsdGeom.Mesh) -> _Skin | None:
    """Read a mesh's skinning data, or None when it is not skinned."""
    prim = mesh.GetPrim()
    if not prim.HasAPI(UsdSkel.BindingAPI):
        return None
    binding = UsdSkel.BindingAPI(prim)
    indices_pv = binding.GetJointIndicesPrimvar()
    if not indices_pv or not indices_pv.HasAuthoredValue():
        return None
    weights_pv = binding.GetJointWeightsPrimvar()
    weights = read_attr(weights_pv.GetAttr()) if weights_pv and weights_pv.HasAuthoredValue() else None
    joints = read_attr(binding.GetJointsAttr())
    if joints is None:
        skeleton = binding.GetInheritedSkeleton()
        joints = read_attr(skeleton.GetJointsAttr()) if skeleton else None
    return _Skin(mesh, binding, MeshData.from_mesh(mesh), np.asarray(read_attr(indices_pv.GetAttr()), np.int64),
                 None if weights is None else np.asarray(weights, np.float64), max(indices_pv.GetElementSize(), 1),
                 indices_pv.GetInterpolation() == UsdGeom.Tokens.constant, list(joints or []))


def _unfixable(issue: Issue) -> Issue:
    """Mark an issue as not auto-repairable."""
    issue.repairable = False
    return issue
