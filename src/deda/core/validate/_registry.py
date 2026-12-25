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
"""Registry of the available checks."""
from __future__ import annotations

from collections.abc import Iterable
from fnmatch import fnmatchcase

from ._types import Check

__all__ = ['all_checks', 'register_check', 'select_checks']

_CHECKS: dict[str, type[Check]] = {}


def all_checks() -> list[Check]:
    """Return an instance of every registered check, in repair order (then by id)."""
    return sorted((cls() for cls in _CHECKS.values()), key=lambda c: (c.repair_order, c.id))


def register_check(cls: type[Check]) -> type[Check]:
    """Register a :class:`Check` subclass; usable as a class decorator.

    Args:
        cls: The check class.

    Returns:
        ``cls`` unchanged.

    Raises:
        ValueError: If a check with the same id is already registered.
    """
    if cls.id in _CHECKS:
        raise ValueError(f'a check with id {cls.id!r} is already registered')
    _CHECKS[cls.id] = cls
    return cls


def select_checks(patterns: Iterable[str] | None = None) -> list[Check]:
    """Return the registered checks whose ids match any of ``patterns`` (shell-style globs).

    Args:
        patterns: Id patterns such as ``'mesh.*'``; None selects every check.

    Returns:
        The matching checks, in repair order.

    Raises:
        ValueError: If a pattern matches no check.
    """
    checks = all_checks()
    if patterns is None:
        return checks
    patterns = list(patterns)
    for pattern in patterns:
        if not any(fnmatchcase(c.id, pattern) for c in checks):
            raise ValueError(f'no validation check matches {pattern!r}')
    return [c for c in checks if any(fnmatchcase(c.id, p) for p in patterns)]


def _unregister(check_id: str) -> None:
    """Remove a check (for tests)."""
    _CHECKS.pop(check_id, None)
