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

import dataclasses
import hashlib
import logging
import os
import tempfile
import time
import zipfile
from collections.abc import Iterable
from pathlib import Path

from pxr import Ar, Sdf, Tf, Usd, UsdUtils

from ._profiles import Profile, resolve_profile
from ._registry import all_checks, select_checks
from ._types import CheckContext, Issue, RepairResult, Report, Severity

__all__ = ['default_repair_output', 'repair', 'validate']

log = logging.getLogger(__name__)


def default_repair_output(source: Path) -> Path:
    """Return where :func:`repair` writes by default: ``<stem>.repaired<suffix>`` beside the source."""
    source = Path(source)
    return source.with_name(f'{source.stem}.repaired{source.suffix}')


def repair(source: str | Path, output: str | Path | None = None, *,
           profile: str | Profile | None = None, checks: Iterable[str] | None = None,
           include_appearance: Iterable[str] = (), overwrite: bool = False) -> RepairResult:
    """Write a repaired copy of a USD file; the source is never modified.

    The source stage is flattened in memory, every selected check that can repair fixes what it
    finds (in repair order, each seeing the previous fixes), and the result is written to ``output``.
    ``.usdz`` outputs are repackaged with their textures. Repairs that change how the asset looks
    run only when their check id is in ``include_appearance``. Flattening keeps only the selected
    variant of each variant set; :attr:`RepairResult.notes` lists the variant sets affected.

    Args:
        source: The USD file to repair.
        output: Where to write (default: :func:`default_repair_output`).
        profile: Profile or profile name; None uses the current project's, else ``unreal``.
        checks: Check id patterns to run; None runs every check.
        include_appearance: Ids of appearance-changing repairs to apply (e.g. ``'mesh.normals_compute'``).
        overwrite: Replace an existing output file.

    Returns:
        The output path, the items fixed per check, and reports before and after.

    Raises:
        ValueError: If output is the source, an id in ``include_appearance`` is unknown, the source
            cannot be opened, the profile is unknown or a pattern matches nothing.
        FileExistsError: If the output exists and ``overwrite`` is False.
        RuntimeError: If the USDZ package cannot be written.
    """
    source = Path(source)
    output = Path(output) if output else default_repair_output(source)
    if output.resolve() == source.resolve():
        raise ValueError(f'repair output must differ from the source: {source}')
    if output.exists() and not overwrite:
        raise FileExistsError(f'{output} exists; pass overwrite=True to replace it')
    include = set(include_appearance)
    unknown = include - {c.id for c in all_checks()}
    if unknown:
        raise ValueError(f'unknown check ids in include_appearance: {sorted(unknown)}')
    checks = None if checks is None else list(checks)  # used three times; a generator would be spent
    resolved = resolve_profile(profile)
    selected = select_checks(checks)
    stage, _ = _open(source)
    before = validate(stage, resolved, checks)
    notes = _variant_notes(stage)
    for note in notes:
        log.warning('Repair flattens variants: %s', note)
    layer = stage.Flatten()
    work = Usd.Stage.Open(layer)
    ctx = CheckContext(work, resolved)
    repaired: dict[str, int] = {}
    for check in selected:
        if not check.can_repair() or (check.repair_changes_appearance and check.id not in include):
            continue
        issues = [dataclasses.replace(i, prim=_editable_path(work, i.prim))
                  for i in _run_check(check, ctx) if i.repairable]
        count = check.repair(ctx, issues) if issues else 0
        if count:
            repaired[check.id] = count
            log.info('Repaired %s: %d', check.id, count)
    output.parent.mkdir(parents=True, exist_ok=True)
    _write(layer, output)
    return RepairResult(output, repaired, before, validate(output, resolved, checks), notes)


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
    checks = None if checks is None else list(checks)  # used three times; a generator would be spent
    resolved = resolve_profile(profile)
    selected = select_checks(checks)
    stage, name = _open(source)
    ctx = CheckContext(stage, resolved)
    issues: list[Issue] = []
    for check in selected:
        issues.extend(_run_check(check, ctx))
    return Report(name, resolved.name, issues, [c.id for c in selected], time.perf_counter() - start)


def _editable_path(stage: Usd.Stage, path: str) -> str:
    """Map a prim inside an instance prototype to the flattened layer prim it comes from (editable)."""
    prim = stage.GetPrimAtPath(path) if path else None
    if prim and prim.IsInPrototype():
        for spec in prim.GetPrimStack():
            if spec.layer == stage.GetRootLayer():
                return str(spec.path)
    return path


def _localize_assets(layer: Sdf.Layer, output: Path, package_dir: Path | None) -> None:
    """Point the flattened layer's asset paths at files usable from ``output``.

    Files inside a source USDZ are extracted, one folder per source package (inside ``package_dir`` for a
    USDZ output, else next to the output); other absolute paths become relative to the output's folder.
    """
    extract_root = package_dir or output.parent / f'{output.stem}_assets'

    def localize(path: str) -> str:
        if Ar.IsPackageRelativePath(path):
            package, inner = Ar.SplitPackageRelativePathOuter(path)
            if Ar.IsPackageRelativePath(inner) or not zipfile.is_zipfile(package):
                return path
            folder = (extract_root / _package_folder(package)).resolve()
            target = (folder / inner).resolve()
            if not target.is_relative_to(folder):
                log.warning('Not extracting %s: it would be written outside %s', path, folder)
                return path
            target.parent.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(package) as archive:
                target.write_bytes(archive.read(inner))
            path = str(target)
        if package_dir is None and os.path.isabs(path):
            try:
                return Path(os.path.relpath(path, output.parent)).as_posix()
            except ValueError:  # pragma: no cover - different drive on Windows
                return path
        return path

    UsdUtils.ModifyAssetPaths(layer, localize)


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


def _package_folder(package: str) -> str:
    """A folder name unique to one source package, so equal member names from two packages never collide."""
    digest = hashlib.sha256(str(Path(package).resolve()).encode('utf-8')).hexdigest()[:8]
    return f'{Path(package).stem}_{digest}'


def _variant_notes(stage: Usd.Stage) -> list[str]:
    """Describe every variant set with more than one variant (flattening keeps only the selection)."""
    notes = []
    for prim in stage.Traverse():
        variant_sets = prim.GetVariantSets()
        for name in variant_sets.GetNames():
            variant_set = variant_sets.GetVariantSet(name)
            others = [v for v in variant_set.GetVariantNames() if v != variant_set.GetVariantSelection()]
            if len(variant_set.GetVariantNames()) > 1:
                notes.append(f'{prim.GetPath()}: variant set {name!r} flattened to '
                             f'{variant_set.GetVariantSelection()!r}; dropped {", ".join(others)}')
    return notes


def _write(layer: Sdf.Layer, output: Path) -> None:
    """Write the repaired layer; ``.usdz`` outputs are packaged with their dependencies."""
    if output.suffix.lower() != '.usdz':
        _localize_assets(layer, output, None)
        layer.Export(str(output))
        return
    with tempfile.TemporaryDirectory(prefix='deda_repair_') as tmp:
        _localize_assets(layer, output, Path(tmp))
        root = Path(tmp) / f'{output.stem}.usdc'
        layer.Export(str(root))
        if output.exists():
            output.unlink()
        if not UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(str(root)), str(output)):
            raise RuntimeError(f'could not write USDZ package {output}')
