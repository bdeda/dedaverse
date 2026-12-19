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
"""Running checks: :func:`validate`."""
from __future__ import annotations

import logging
import time
from collections.abc import Iterable
from pathlib import Path

from pxr import Tf, Usd

from ._profiles import Profile, resolve_profile
from ._registry import select_checks
from ._types import CheckContext, Issue, Report, Severity

__all__ = ['validate']

log = logging.getLogger(__name__)


def validate(source: str | Path | Usd.Stage, profile: str | Profile | None = None,
             checks: Iterable[str] | None = None) -> Report:
    """Run the checks on a USD file or stage.

    Args:
        source: A USD file path or an open stage (not modified).
        profile: Profile or profile name; None uses the current project's, else ``unreal``.
        checks: Check id patterns (e.g. ``['mesh.*']``); None runs every check.

    Returns:
        The report.

    Raises:
        ValueError: If the file cannot be opened, the profile is unknown or a pattern matches no check.
    """
    start = time.perf_counter()
    resolved = resolve_profile(profile)
    selected = select_checks(checks)
    stage, name = _open(source)
    ctx = CheckContext(stage, resolved)
    issues: list[Issue] = []
    for check in selected:
        issues.extend(_run_check(check, ctx))
    return Report(name, resolved.name, issues, [c.id for c in selected], time.perf_counter() - start)


def _open(source: str | Path | Usd.Stage) -> tuple[Usd.Stage, str]:
    """Return the stage for ``source`` and the name to report it under."""
    if isinstance(source, Usd.Stage):
        return source, source.GetRootLayer().identifier
    try:
        return Usd.Stage.Open(str(source)), str(source)
    except Tf.ErrorException as err:
        raise ValueError(f'cannot open {source}: {err}') from err


def _run_check(check, ctx: CheckContext) -> list[Issue]:
    """Run one check; a check that raises is reported as an error issue instead of stopping the run."""
    try:
        return check.check(ctx)
    except Exception as err:  # pylint: disable=broad-exception-caught  # one broken check must not stop the rest
        log.exception('Validation check %s crashed', check.id)
        return [Issue(f'{check.id}.crashed', Severity.ERROR, '', f'{type(err).__name__}: {err}',
                      'report this as a bug in the check')]
