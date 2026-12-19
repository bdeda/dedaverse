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
"""OpenUSD's own validators (``pxr.UsdValidation``) as one check."""
from __future__ import annotations

from pxr import UsdValidation

from .._registry import register_check
from .._types import Check, CheckContext, Issue, Severity

# Errors reported by our own checks with better repair support; skipped to avoid duplicates.
_OWNED_ERRORS = {'MissingDefaultPrim', 'MissingUpAxisMetadata', 'MissingMetersPerUnitMetadata'}

_SEVERITY = {UsdValidation.ValidationErrorType.Error: Severity.ERROR,
             UsdValidation.ValidationErrorType.Warn: Severity.WARNING,
             UsdValidation.ValidationErrorType.Info: Severity.INFO}


@register_check
class UsdBuiltinCheck(Check):
    """Runs every validator registered with OpenUSD (composition, references, packaging, shading, skel...)."""

    id = 'usd.builtin'
    description = "OpenUSD's built-in validators."

    def check(self, ctx: CheckContext) -> list[Issue]:
        validators = UsdValidation.ValidationRegistry().GetOrLoadAllValidators()
        issues = []
        for error in UsdValidation.ValidationContext(validators).Validate(ctx.stage):
            name = str(error.GetName())
            if name in _OWNED_ERRORS or error.GetType() not in _SEVERITY:
                continue
            validator = str(error.GetValidator().GetMetadata().name)
            issues.append(self.issue(_SEVERITY[error.GetType()], _site_path(error), error.GetMessage(),
                                     f'see OpenUSD validator {validator}', validator=validator, error=name))
        return issues


def _site_path(error) -> str:
    """Return the path of the error's first prim or property site, or '' for layer/stage sites."""
    for site in error.GetSites():
        if site.IsPrim():
            return str(site.GetPrim().GetPath())
        if site.IsProperty():
            return str(site.GetProperty().GetPath())
    return ''
