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
"""Material checks: every rendered gprim has a material; every texture file resolves."""
from __future__ import annotations

from pxr import Usd, UsdGeom, UsdShade

from .._geom import traverse_prims
from .._registry import register_check
from .._types import Check, CheckContext, Issue, Severity

_FIX = 'bind a material (engines and renderers fall back to a default)'


@register_check
class TexturesCheck(Check):
    """``UsdUVTexture`` shaders must point at a file that resolves."""

    id = 'material.textures'
    description = 'Texture files exist.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        issues = []
        for prim in traverse_prims(ctx.stage):
            shader = UsdShade.Shader(prim)
            if not shader or shader.GetIdAttr().Get() != 'UsdUVTexture':
                continue
            file_input = shader.GetInput('file')
            asset = file_input.Get() if file_input else None
            authored = asset.path if asset is not None else ''
            if '<UDIM>' in authored.upper():
                continue  # UDIM tile sets are resolved per tile by the renderer
            if not authored:
                issues.append(self.issue(Severity.ERROR, prim.GetPath(), 'texture shader has no file',
                                         'set inputs:file or delete the shader', file=''))
            elif not asset.resolvedPath:
                issues.append(self.issue(Severity.ERROR, prim.GetPath(), f'texture file not found: {authored}',
                                         'fix the path or add the file (keep it relative to the layer)',
                                         file=authored))
        return issues


@register_check
class UnboundCheck(Check):
    """Rendered gprims need a material (directly, inherited, or on every face subset)."""

    id = 'material.unbound'
    description = 'Every rendered gprim has a material.'

    def check(self, ctx: CheckContext) -> list[Issue]:
        # Bindings depend on where a prim is instanced (the instance or its ancestors may bind), so instance
        # proxies are tested one by one and summarised once per prototype prim.
        instances: dict[str, list[int]] = {}
        issues = []
        for prim in Usd.PrimRange.Stage(ctx.stage, Usd.TraverseInstanceProxies(Usd.PrimDefaultPredicate)):
            gprim = UsdGeom.Gprim(prim)
            if not gprim or gprim.ComputePurpose() == UsdGeom.Tokens.guide:
                continue
            bound = _bound(prim)
            if prim.IsInstanceProxy():
                tally = instances.setdefault(str(prim.GetPrimInPrototype().GetPath()), [0, 0])
                tally[0] += 1
                tally[1] += not bound
            elif not bound:
                issues.append(self.issue(Severity.WARNING, prim.GetPath(), 'no material bound', _FIX))
        for path, (total, unbound) in instances.items():
            if unbound:
                issues.append(self.issue(Severity.WARNING, path, f'no material bound on {unbound} of {total} '
                                         'instances', _FIX, instances=total, unbound=unbound))
        return issues


def _bound(prim) -> bool:
    """True when the prim resolves a material, or bound material-bind subsets cover every rendered face.

    Holes count as not rendered on subdivision meshes only: renderers need not honour them on polygonal ones.
    """
    api = UsdShade.MaterialBindingAPI(prim)
    if api.ComputeBoundMaterial()[0]:
        return True
    mesh = UsdGeom.Mesh(prim)
    # First sample, else the default. Subset and hole indices have a schema fallback of [], which read_attr
    # would return for an attribute that only has time samples.
    time = Usd.TimeCode.EarliestTime()
    counts = mesh.GetFaceVertexCountsAttr().Get(time) if mesh else None
    if not counts:
        return False
    covered = set()
    if mesh.GetSubdivisionSchemeAttr().Get() != UsdGeom.Tokens.none:
        covered.update(mesh.GetHoleIndicesAttr().Get(time) or [])
    for subset in api.GetMaterialBindSubsets():
        if UsdShade.MaterialBindingAPI(subset.GetPrim()).ComputeBoundMaterial()[0]:
            covered.update(subset.GetIndicesAttr().Get(time) or [])
    return covered.issuperset(range(len(counts)))
