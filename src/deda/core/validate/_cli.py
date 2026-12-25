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
"""The ``dedaverse validate`` command (also ``python -m deda.core.validate``)."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import click

from ._profiles import PROFILES
from ._runner import default_repair_output, repair, validate

__all__ = ['validate_command']


@click.command('validate')
@click.argument('paths', nargs=-1, required=True, type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option('--profile', type=click.Choice(sorted(PROFILES)), help='Target profile (default: the project\'s).')
@click.option('--check', 'checks', multiple=True, help='Check id pattern to run, e.g. "mesh.*" (repeatable).')
@click.option('--strict', is_flag=True, help='Fail on warnings as well as errors.')
@click.option('--json', 'json_path', type=click.Path(dir_okay=False, path_type=Path), help='Write the reports here.')
@click.option('--repair', 'do_repair', is_flag=True, help='Write a repaired copy (<name>.repaired.<ext>).')
@click.option('--output', type=click.Path(dir_okay=False, path_type=Path), help='Repaired file (one PATH only).')
@click.option('--overwrite', is_flag=True, help='Replace an existing repaired file.')
@click.option('--include-appearance', multiple=True,
              help='Also run this appearance-changing repair, e.g. mesh.normals_compute (repeatable).')
def validate_command(paths: tuple[Path, ...], profile: str | None, checks: tuple[str, ...], strict: bool,
                     json_path: Path | None, do_repair: bool, output: Path | None, overwrite: bool,
                     include_appearance: tuple[str, ...]) -> None:
    """Check USD assets for technical problems before they go downstream; optionally repair a copy.

    Exit status: 0 when no file has errors (or warnings, with --strict), 1 otherwise, 2 on bad usage.
    """
    _check_usage(paths, do_repair, output, overwrite, include_appearance, json_path)
    entries, passed = [], True
    for path in paths:
        try:
            if do_repair:
                result = repair(path, output, profile=profile, checks=checks or None,
                                include_appearance=include_appearance, overwrite=overwrite)
                report, entry = result.after, result.to_dict()
                click.echo(report.summary())
                for check_id, count in result.repaired.items():
                    click.echo(f'repaired {check_id}: {count}')
                for note in result.notes:
                    click.echo(f'note: {note}')
                click.echo(f'wrote {result.output}')
            else:
                report = validate(path, profile=profile, checks=checks or None)
                entry = report.to_dict()
                click.echo(report.summary())
        except (ValueError, FileExistsError, RuntimeError) as err:
            _fail(str(err))
        entries.append(entry)
        passed = passed and report.ok(strict)
    if json_path:
        json_path.write_text(json.dumps({'reports': entries}, indent=1), encoding='utf-8')
    sys.exit(0 if passed else 1)


def _check_usage(paths: tuple[Path, ...], do_repair: bool, output: Path | None, overwrite: bool,
                 include_appearance: tuple[str, ...], json_path: Path | None) -> None:
    """Exit with status 2 on option combinations that make no sense or would overwrite an asset."""
    if not do_repair and (output or overwrite or include_appearance):
        _fail('--output, --overwrite and --include-appearance need --repair')
    if output and len(paths) > 1:
        _fail('--output needs a single PATH')
    if json_path:
        assets = list(paths)
        if do_repair:
            assets += [output] if output else [default_repair_output(p) for p in paths]
        if any(json_path.resolve() == a.resolve()
               or (json_path.exists() and a.exists() and json_path.samefile(a)) for a in assets):
            _fail(f'--json {json_path} would overwrite an asset')


def _fail(message: str) -> None:
    """Print ``error: message`` to stderr and exit with status 2."""
    click.echo(f'error: {message}', err=True)
    sys.exit(2)
