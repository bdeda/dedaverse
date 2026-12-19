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
"""Core types of deda.core.validate: severities, issues, checks and reports."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:  # pragma: no cover - typing only
    from pxr import Usd

    from ._profiles import Profile

__all__ = ['Check', 'CheckContext', 'Issue', 'RepairResult', 'Report', 'Severity']


class Check:
    """One technical check over a USD stage, optionally able to repair what it finds.

    Subclasses set :attr:`id` and :attr:`description`, implement :meth:`check`, and may implement
    :meth:`repair`. Register them with :func:`deda.core.validate.register_check`.

    Attributes:
        id: Unique dotted id, e.g. ``'mesh.degenerate_faces'``.
        description: One line describing what the check finds.
        repair_order: Repairs run in ascending order (then by id), so structural fixes come first.
        repair_changes_appearance: True when the repair changes how the asset looks or deforms; such
            repairs only run when named explicitly.
    """

    id: str = ''
    description: str = ''
    repair_order: int = 100
    repair_changes_appearance: bool = False

    def can_repair(self) -> bool:
        """Return True when this check implements :meth:`repair`."""
        return type(self).repair is not Check.repair

    def check(self, ctx: CheckContext) -> list[Issue]:
        """Inspect ``ctx.stage`` and return the problems found.

        Args:
            ctx: The stage and profile being validated.

        Returns:
            The issues found (empty when the stage passes).

        Raises:
            NotImplementedError: Always, on the base class.
        """
        raise NotImplementedError(f'{type(self).__name__}.check')

    def issue(self, severity: Severity, prim: Any, message: str, fix: str, **data: Any) -> Issue:
        """Build an :class:`Issue` for this check.

        Args:
            severity: How serious the problem is.
            prim: Prim path (``Sdf.Path`` or ``str``); ``''`` for stage-level issues.
            message: What is wrong, with counts.
            fix: How to fix it by hand.
            **data: Small JSON-safe details.

        Returns:
            The issue, marked repairable when this check can repair.
        """
        return Issue(self.id, Severity(severity), str(prim), message, fix, self.can_repair(), dict(data))

    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int:
        """Fix ``issues`` in ``ctx.stage``.

        Args:
            ctx: The (writable) stage and profile.
            issues: The issues this check reported on ``ctx.stage``.

        Returns:
            The number of items fixed.

        Raises:
            TypeError: When the check has no repair (see :meth:`can_repair`).
        """
        raise TypeError(f'{type(self).__name__} ({self.id}) has no repair')


@dataclass
class CheckContext:
    """What a check runs against.

    Attributes:
        stage: The stage being checked (or repaired).
        profile: Target limits.
    """

    stage: Usd.Stage
    profile: Profile


@dataclass
class Issue:
    """One problem found by a check.

    Attributes:
        check: Id of the check that found it.
        severity: How serious it is.
        prim: Prim path, or ``''`` for the stage.
        message: What is wrong.
        fix: How to fix it by hand.
        repairable: An automatic repair exists.
        data: Small JSON-safe details (counts, first offending indices).
    """

    check: str
    severity: Severity
    prim: str
    message: str
    fix: str
    repairable: bool = False
    data: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        """Return the issue as a JSON-safe dict, with the severity as a lowercase name."""
        out = asdict(self)
        out['severity'] = self.severity.name.lower()
        return out


@dataclass
class RepairResult:
    """What :func:`deda.core.validate.repair` did.

    Attributes:
        output: The repaired file.
        repaired: Items fixed per check id.
        before: Report on the source.
        after: Report on the repaired file.
        notes: Things the repair changed besides the fixes, e.g. variant sets flattened to their selection.
    """

    output: Path
    repaired: dict[str, int]
    before: Report
    after: Report
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        """Return the result as a JSON-safe dict."""
        return {'output': str(self.output), 'repaired': dict(self.repaired), 'notes': list(self.notes),
                'before': self.before.to_dict(), 'after': self.after.to_dict()}


@dataclass
class Report:
    """The result of validating one stage.

    Attributes:
        source: File path or stage identifier.
        profile: Name of the profile used.
        issues: Everything found.
        checks_run: Ids of the checks that ran.
        duration_s: Wall time spent.
    """

    source: str
    profile: str
    issues: list[Issue]
    checks_run: list[str]
    duration_s: float

    def counts(self) -> dict[str, int]:
        """Return the number of issues per severity, keyed ``error``, ``warning`` and ``info``."""
        return {s.name.lower(): sum(1 for i in self.issues if i.severity == s)
                for s in (Severity.ERROR, Severity.WARNING, Severity.INFO)}

    def ok(self, strict: bool = False) -> bool:
        """Return True when there are no errors (and, when ``strict``, no warnings)."""
        worst = Severity.WARNING if strict else Severity.ERROR
        return not any(i.severity >= worst for i in self.issues)

    def summary(self) -> str:
        """Return a human-readable report: a header line, then one entry per issue, worst first."""
        c = self.counts()
        lines = [f'{self.source} [{self.profile}]: {c["error"]} errors, {c["warning"]} warnings, {c["info"]} info']
        for i in sorted(self.issues, key=lambda i: (-i.severity, i.check, i.prim)):
            where = f'{i.prim}: ' if i.prim else ''
            lines.append(f'  {i.severity.name:<8}{i.check}  {where}{i.message}')
            lines.append(f'           fix: {i.fix}' + (' (auto-repair available)' if i.repairable else ''))
        return '\n'.join(lines)

    def to_dict(self) -> dict:
        """Return the report as a JSON-safe dict."""
        return {'source': self.source, 'profile': self.profile, 'counts': self.counts(),
                'issues': [i.to_dict() for i in self.issues], 'checks_run': list(self.checks_run),
                'duration_s': round(self.duration_s, 4)}

    def to_json(self, indent: int = 1) -> str:
        """Return :meth:`to_dict` as JSON text."""
        return json.dumps(self.to_dict(), indent=indent)


class Severity(IntEnum):
    """How serious an issue is; higher is worse."""

    INFO = 10
    WARNING = 20
    ERROR = 30
