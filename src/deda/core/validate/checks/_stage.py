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
"""Stage-level checks: default prim, up axis and units."""
from __future__ import annotations

import logging

from pxr import UsdGeom

from .._registry import register_check
from .._types import Check, CheckContext, Issue, Severity

log = logging.getLogger(__name__)


@register_check
class DefaultPrimCheck(Check):
    """The stage must name a default prim (references and engines import it)."""

    id = 'stage.default_prim'
    description = 'The stage has a valid default prim.'
    repair_order = 10

    def check(self, ctx: CheckContext) -> list[Issue]:
        if ctx.stage.GetDefaultPrim():
            return []
        return [self.issue(Severity.ERROR, '', 'no valid default prim',
                           'set defaultPrim to the asset root prim (the only root prim gets it automatically)')]

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        roots = [p for p in ctx.stage.GetPseudoRoot().GetChildren() if not p.IsAbstract()]
        if len(roots) != 1:
            log.warning('Not setting a default prim: %d root prims to choose from', len(roots))
            return 0
        ctx.stage.SetDefaultPrim(roots[0])
        return 1


@register_check
class MetadataCheck(Check):
    """``upAxis`` and ``metersPerUnit`` should be authored so every importer reads the same orientation and scale."""

    id = 'stage.metadata'
    description = 'upAxis and metersPerUnit are authored.'
    repair_order = 10

    def check(self, ctx: CheckContext) -> list[Issue]:
        missing = [key for key in ('upAxis', 'metersPerUnit') if not ctx.stage.HasAuthoredMetadata(key)]
        if not missing:
            return []
        return [self.issue(Severity.WARNING, '', f'stage metadata not authored: {", ".join(missing)}',
                           'author upAxis and metersPerUnit explicitly (auto-repair writes the USD fallbacks, '
                           'which changes nothing visually)', missing=missing)]

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        fixed = 0
        if not ctx.stage.HasAuthoredMetadata('upAxis'):
            UsdGeom.SetStageUpAxis(ctx.stage, UsdGeom.GetFallbackUpAxis())
            fixed += 1
        if not ctx.stage.HasAuthoredMetadata('metersPerUnit'):
            UsdGeom.SetStageMetersPerUnit(ctx.stage, UsdGeom.LinearUnits.centimeters)
            fixed += 1
        return fixed
