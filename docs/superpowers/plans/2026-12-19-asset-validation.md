# Asset Validation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add `deda.core.validate`: headless technical checks (with optional, copy-only auto-repair) for USD assets
before they go to the next pipestep, a game engine or a renderer.

**Architecture:** A small framework (`Check`, `Issue`, `Report`, `Profile`, registry, runner) with checks in
`checks/` that self-register. Geometry reads go through one numpy helper (`_geom.py`); all topology edits go through
one remapping helper (`_mesh_edit.py`). OpenUSD's built-in `UsdValidation` validators run as one check. Repair
flattens the source into memory, fixes it and writes a new file.

**Tech Stack:** Python 3.13, usd-core 26.11 (`pxr.Usd/UsdGeom/UsdShade/UsdSkel/UsdUtils/UsdValidation`), numpy,
click, pytest.

**Spec:** `docs/superpowers/specs/2026-12-19-asset-validation-design.md`

## Global Constraints

- Every new `.py` file (src and tests) starts with the repo's Apache license header (CI runs `apache-license-check`).
- Type hints on every function; Google-style docstrings with Args/Returns/Raises on public API.
- Module layout per AGENTS.md: public classes then functions (A–Z) at top, `_private` at bottom; methods A–Z after `__init__`.
- No new dependencies. No network in tests. Use `tmp_path` for files.
- Line length 120; pylint clean on new code (`pylint src/deda --rcfile=.pylintrc --fail-under=8.5`).
- Source files are never modified by validation or repair. Repair refuses `output == source` and refuses an existing
  output unless `overwrite=True`.
- Profiles: `unreal` (default), `unity`, `godot`, `render`. Resolution: explicit → `current_project.validation_profile`
  → `'unreal'`.
- Appearance-changing repairs (`repair_changes_appearance = True`) run only when named in `include_appearance`.
- Attributes are read at the default time code, or at the first time sample when there is no default value.
- 100% line coverage of `src/deda/core/validate`; whole suite stays green and total coverage does not drop.

## Review Focus

1. **Time-sampled geometry under repair** — a mesh whose `points`/`faceVertexIndices` are animated: repair must skip
   that mesh with a logged warning, never write a default value that hides the animation. Test in Task 3.
2. **Instanced assets** — a prototype shared by 100 instances must produce one issue per prototype prim, not 100,
   and repair (after flatten) must fix the prototype. Test in Task 4 and Task 9.
3. **Indexed primvars** (`primvars:st:indices`) — face deletion and welding must remap indices, not values, and leave
   valid index ranges. Test in Task 3.
4. **Empty or degenerate stages** — a stage with no meshes, a mesh with zero faces, a bbox diagonal of 0 (all points
   coincident): checks must report, not divide by zero or crash. Test in Task 5.
5. **USDZ round trip** — repaired `.usdz` must still contain its textures and resolve them. Test in Task 9.

---

## File Structure

```
src/deda/core/_config.py                     # + ProjectConfig.validation_profile
src/deda/core/validate/__init__.py           # re-exports public API; imports checks package
src/deda/core/validate/__main__.py           # python -m deda.core.validate -> _cli.validate_command
src/deda/core/validate/_types.py             # Severity, Issue, Check, CheckContext, Report, RepairResult
src/deda/core/validate/_profiles.py          # Profile, PROFILES, get_profile, resolve_profile
src/deda/core/validate/_registry.py          # register_check, all_checks, select_checks, clear (tests)
src/deda/core/validate/_geom.py              # MeshData + numpy geometry helpers
src/deda/core/validate/_mesh_edit.py         # delete_faces, weld_points, remove_unused_points, TimeSampledError
src/deda/core/validate/_runner.py            # validate, repair
src/deda/core/validate/_cli.py               # click command
src/deda/core/validate/checks/__init__.py    # imports the check modules in repair order
src/deda/core/validate/checks/_stage.py
src/deda/core/validate/checks/_usd_builtin.py
src/deda/core/validate/checks/_mesh.py
src/deda/core/validate/checks/_material.py
src/deda/core/validate/checks/_skin.py
src/dedaverse/__main__.py                    # + dedaverse.add_command(validate_command)
src/deda/plugins/game_asset/_options.py      # + OptimizeOptions.validate_source, OptimizeResult.validation
src/deda/plugins/game_asset/_runner.py       # validate USD sources before Blender
src/deda/plugins/game_asset/__main__.py      # + --no-validate
docs/VALIDATION.md, docs/pipeline/10_TOOLING_GAPS.md
tests/_validate_stages.py                    # stage builders shared by the validate tests (not collected)
tests/test_validate_*.py, tests/test_imports.py, tests/test_config.py, tests/test_game_asset_*.py
```

Note: the optimizer flag is `validate_source`, not `validate` — `OptimizeOptions.validate()` is already a method.

---

### Task 1: Types, profiles, registry, project setting

**Files:**
- Create: `src/deda/core/validate/__init__.py`, `_types.py`, `_profiles.py`, `_registry.py`, `checks/__init__.py` (empty for now)
- Create: `tests/_validate_stages.py` (start with `clean_mesh_stage()`), `tests/test_validate_types.py`, `tests/test_validate_profiles.py`
- Modify: `src/deda/core/_config.py`, `tests/test_config.py`, `tests/test_imports.py`

**Interfaces:**
- Produces:
  - `class Severity(IntEnum)`: `INFO = 10`, `WARNING = 20`, `ERROR = 30`.
  - `@dataclass Issue(check: str, severity: Severity, prim: str, message: str, fix: str, repairable: bool = False, data: dict = field(default_factory=dict))`; `to_dict() -> dict` (severity as lowercase name).
  - `@dataclass CheckContext(stage: Usd.Stage, profile: Profile)`.
  - `class Check`: class attrs `id: str`, `description: str`, `repair_order: int = 100`, `repair_changes_appearance: bool = False`; methods `check(ctx) -> list[Issue]` (abstract, raises `NotImplementedError`), `can_repair() -> bool` (True when subclass overrides `repair`), `issue(severity, prim, message, fix, **data) -> Issue` (fills `check`, `repairable=self.can_repair()`, `prim` as `str`), `repair(ctx, issues) -> int` (base raises `NotImplementedError`).
  - `@dataclass Report(source: str, profile: str, issues: list[Issue], checks_run: list[str], duration_s: float)`; `counts() -> dict[str, int]` keyed `error/warning/info`; `ok(strict: bool = False) -> bool`; `summary() -> str`; `to_dict() -> dict`; `to_json(indent: int = 1) -> str`.
  - `@dataclass RepairResult(output: Path, repaired: dict[str, int], before: Report, after: Report)`; `to_dict()`.
  - `@dataclass(frozen=True) Profile(name, max_influences: int | None, max_uv_sets: int | None, require_uvs: bool, require_normals: bool, ngon_severity: Severity, max_triangles_per_mesh: int | None, area_tolerance: float = 1e-12, weld_tolerance: float = 1e-6, weight_tolerance: float = 1e-3, uv_area_tolerance: float = 1e-12)`. Tolerances are relative: area × diag², weld × diag.
  - `PROFILES: dict[str, Profile]` with the spec's table values; `DEFAULT_PROFILE = 'unreal'`.
  - `get_profile(name: str) -> Profile` — `ValueError` naming valid profiles when unknown.
  - `resolve_profile(name: str | Profile | None = None) -> Profile` — explicit → `_project_profile_name()` → default.
  - `_project_profile_name() -> str | None` — `LayeredConfig.instance().current_project.validation_profile`; returns `None` on any `(AttributeError, OSError, ValueError, KeyError)`.
  - `register_check(cls: type[Check]) -> type[Check]` (decorator; `ValueError` on duplicate id); `all_checks() -> list[Check]` sorted by `(repair_order, id)`; `select_checks(patterns: Iterable[str] | None) -> list[Check]` using `fnmatch` on ids (`ValueError` when a pattern matches nothing); `_unregister(check_id: str)` for tests.
  - `ProjectConfig.validation_profile: str | None = None`.
  - `tests/_validate_stages.py`: `clean_mesh_stage() -> Usd.Stage` — in-memory stage, `upAxis='Z'`, `metersPerUnit=0.01`, default prim `/Asset` (Xform), `/Asset/Geo/Cube` a 6-quad cube (8 points, extent authored), faceVarying `primvars:st` (24 values, non-zero UV area per face), faceVarying `normals`, a `UsdPreviewSurface` material at `/Asset/Mtl/M` bound to the cube.

- [ ] **Step 1: Write failing tests**

```python
# test_validate_types.py
def test_report_ok_strict_and_counts():
    r = Report('a.usda', 'unreal', [Issue('x', Severity.WARNING, '/A', 'm', 'f')], ['x'], 0.1)
    assert r.ok() and not r.ok(strict=True)
    assert r.counts() == {'error': 0, 'warning': 1, 'info': 0}

def test_report_summary_groups_errors_first():
    r = Report('a.usda', 'unreal', [Issue('b', Severity.WARNING, '/A', 'warn', 'f'),
                                    Issue('a', Severity.ERROR, '/B', 'err', 'f')], ['a', 'b'], 0.0)
    s = r.summary()
    assert s.index('err') < s.index('warn') and 'a.usda' in s and 'unreal' in s

def test_report_to_json_round_trips():
    d = json.loads(Report('a', 'unity', [Issue('x', Severity.INFO, '', 'm', 'f', data={'n': 1})], ['x'], 0).to_json())
    assert d['issues'][0]['severity'] == 'info' and d['issues'][0]['data'] == {'n': 1}

def test_check_issue_sets_repairable_from_override(): ...   # subclass with repair -> True; without -> False
def test_base_check_methods_raise_not_implemented(): ...
def test_register_duplicate_id_raises(): ...
def test_select_checks_glob_and_unknown_pattern(): ...      # 'mesh.*' matches; 'nope.*' -> ValueError
```

```python
# test_validate_profiles.py
def test_builtin_profiles_values():
    assert set(PROFILES) == {'unreal', 'unity', 'godot', 'render'}
    assert PROFILES['unreal'].max_influences == 8 and PROFILES['unity'].max_influences == 4
    assert PROFILES['godot'].max_uv_sets == 2 and PROFILES['render'].require_uvs is False

def test_get_profile_unknown_lists_names():
    with pytest.raises(ValueError, match='unreal'):
        get_profile('cryengine')

def test_resolve_profile_order():
    with patch('deda.core.validate._profiles._project_profile_name', return_value='unity'):
        assert resolve_profile().name == 'unity' and resolve_profile('godot').name == 'godot'
    with patch('deda.core.validate._profiles._project_profile_name', return_value=None):
        assert resolve_profile().name == 'unreal'

def test_project_profile_name_survives_missing_project(): ...  # LayeredConfig.instance patched to raise / return None project
```

```python
# test_config.py (add)
def test_project_config_validation_profile_round_trip(tmp_path): ...  # save/load keeps 'unity'; old cfg without key -> None
```

- [ ] **Step 2: Run** `python -m pytest tests/test_validate_types.py tests/test_validate_profiles.py tests/test_config.py -v` — expect import failures.
- [ ] **Step 3: Implement** the interfaces above. `Report.summary()`: header line `"<source> [<profile>]: N errors, N warnings, N info"`, then one line per issue sorted by `(-severity, check, prim)`: `"  ERROR   mesh.topology  /Asset/Geo/Cube: <message>\n           fix: <fix>"` (+ `" (auto-repair available)"` when repairable).
- [ ] **Step 4: Run** the same command — PASS. Add `deda.core.validate`, `._types`, `._profiles`, `._registry`, `.checks` to `test_imports.py`; run it.
- [ ] **Step 5: Commit** `feat(validate): core types, profiles, registry and project setting`

---

### Task 2: Geometry helpers and `validate()`

**Files:**
- Create: `src/deda/core/validate/_geom.py`, `_runner.py`; `tests/test_validate_geom.py`, `tests/test_validate_runner.py`

**Interfaces:**
- Consumes: Task 1 types, `select_checks`, `resolve_profile`.
- Produces:
  - `read_attr(attr: Usd.Attribute) -> Any` — default value, else first time sample, else `None`.
  - `is_time_sampled(attr: Usd.Attribute) -> bool` — `attr.GetNumTimeSamples() > 0`.
  - `@dataclass MeshData(points: np.ndarray (N,3) float64, counts: np.ndarray int64, indices: np.ndarray int64)`; properties `face_starts` (exclusive cumsum), `num_faces`, `num_points`; `from_mesh(mesh: UsdGeom.Mesh) -> MeshData` (missing arrays → empty arrays).
  - `bbox_diagonal(points) -> float` (0.0 for empty).
  - `face_areas(md) -> np.ndarray` — Newell's method, vectorised with `np.add.reduceat` over corner crosses; faces with < 3 corners → 0. Only valid when topology is valid (callers check first).
  - `face_edges(md) -> np.ndarray (E,2)` — each face's consecutive corner pairs, sorted per row.
  - `primvar_expected_size(interpolation: str, md: MeshData) -> int | None` — constant 1, uniform faces, vertex/varying points, faceVarying `len(indices)`; unknown → None.
  - `mesh_primvars(mesh) -> list[UsdGeom.Primvar]` — authored primvars plus the `normals` attribute wrapped so it reports its interpolation (`mesh.GetNormalsInterpolation()`); if `primvars:normals` is authored the plain `normals` attribute is ignored.
  - `uv_primvars(mesh) -> list[UsdGeom.Primvar]` — float2-family arrays whose role is `TextureCoordinate`, or named `st*`/`uv*`.
  - `traverse_meshes(stage) -> Iterator[UsdGeom.Mesh]` — `Usd.PrimRange.Stage(stage, Usd.TraverseInstanceProxies(Usd.PrimDefaultPredicate))`, yielding each mesh once; for instance proxies yield the prototype's mesh (`prim.GetPrimInPrototype()`), de-duplicated by path; skips inactive/abstract.
  - `validate(source: str | Path | Usd.Stage, profile: str | Profile | None = None, checks: Iterable[str] | None = None) -> Report` in `_runner.py`. Path → `Usd.Stage.Open(str)`; a path that does not open → `ValueError(f'cannot open {source}')`. A check that raises: `log.exception`, add `Issue(f'{check.id}.crashed', ERROR, '', str(err), 'report this as a bug')`; others still run.

- [ ] **Step 1: Failing tests**

```python
def test_face_areas_unit_quad_and_degenerate():
    md = MeshData(np.array([[0,0,0],[1,0,0],[1,1,0],[0,1,0],[2,0,0]], float), np.array([4, 3]), np.array([0,1,2,3, 0,1,4]))
    assert np.allclose(face_areas(md), [1.0, 0.0])

def test_read_attr_falls_back_to_first_time_sample(): ...
def test_primvar_expected_size_by_interpolation(): ...   # constant/uniform/vertex/varying/faceVarying/bogus
def test_mesh_primvars_prefers_primvars_normals(): ...
def test_uv_primvars_by_role_and_name(): ...
def test_traverse_meshes_yields_prototype_once():        # 3 instances of one referenced, instanceable mesh
    assert len(list(traverse_meshes(stage))) == 1
def test_bbox_diagonal_empty_is_zero(): ...
```

```python
# test_validate_runner.py — register throwaway checks with fixtures that _unregister them
def test_validate_collects_issues_from_selected_checks(): ...
def test_validate_crashing_check_reported_and_others_run(): ...
def test_validate_path_and_bad_path(tmp_path): ...        # exported clean stage opens; 'missing.usda' -> ValueError
def test_validate_uses_resolved_profile(): ...            # report.profile == 'unity' when passed
```

- [ ] **Step 2: Run** `python -m pytest tests/test_validate_geom.py tests/test_validate_runner.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS. Add both modules to `test_imports.py`.
- [ ] **Step 5: Commit** `feat(validate): geometry helpers and validate()`

---

### Task 3: Mesh editing with remapping

**Files:**
- Create: `src/deda/core/validate/_mesh_edit.py`, `tests/test_validate_mesh_edit.py`

**Interfaces:**
- Consumes: `MeshData`, `mesh_primvars`, `is_time_sampled`.
- Produces (all write at the default time code, return the number of faces/points removed):
  - `class TimeSampledError(RuntimeError)` — raised before any write when `points`, `faceVertexCounts`, `faceVertexIndices` or an affected primvar is time-sampled.
  - `delete_faces(mesh: UsdGeom.Mesh, faces: Sequence[int]) -> int` — updates counts/indices; uniform primvars (values, or indices when indexed); faceVarying primvars (per corner); face-type `GeomSubset` indices (renumbered, emptied subsets keep an empty array).
  - `weld_points(mesh: UsdGeom.Mesh, representative: np.ndarray) -> int` — `representative[i]` is the point index `i` maps to; rewrites `faceVertexIndices`, then calls `remove_unused_points`.
  - `remove_unused_points(mesh: UsdGeom.Mesh) -> int` — compacts points; vertex/varying primvars sliced by kept points, honouring `elementSize` (skin primvars) and indexed primvars; updates `extent` via `UsdGeom.Boundable.ComputeExtentFromPlugins` when extent was authored.

- [ ] **Step 1: Failing tests** (build meshes inline or in `_validate_stages.py`)

```python
def test_delete_faces_remaps_facevarying_uniform_and_subsets(): ...
def test_delete_faces_remaps_indexed_primvar_indices_not_values():
    # st has 4 values + 24 indices; delete face 0 -> values unchanged, 20 indices, all < 4
def test_remove_unused_points_slices_skin_primvars_with_element_size(): ...   # elementSize=2
def test_weld_points_merges_and_compacts(): ...
def test_time_sampled_points_raise_without_writing(): ...   # points authored at time 1 only -> TimeSampledError, attrs unchanged
def test_remove_unused_points_noop_returns_zero(): ...
```

- [ ] **Step 2: Run** `python -m pytest tests/test_validate_mesh_edit.py -v` — FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** — PASS; add module to `test_imports.py`.
- [ ] **Step 5: Commit** `feat(validate): mesh face/point edits with primvar remapping`

---

### Task 4: Stage checks and USD built-in validators

**Files:**
- Create: `checks/_stage.py`, `checks/_usd_builtin.py`; update `checks/__init__.py`; `tests/test_validate_checks_stage.py`

**Interfaces:**
- Consumes: `Check`, `register_check`, `validate`.
- Produces checks:
  - `stage.default_prim` (ERROR, `repair_order=10`): repair sets the default prim when there is exactly one root prim (ignoring abstract/class prims); otherwise not fixable (issue `repairable` stays True at class level, repair returns 0 and logs why).
  - `stage.metadata` (WARNING, `repair_order=10`): `upAxis` or `metersPerUnit` not authored on the root layer (`stage.HasAuthoredMetadata`). Repair authors `UsdGeom.GetFallbackUpAxis()` and `UsdGeom.LinearUnits.centimeters`.
  - `usd.builtin` (no repair): runs `UsdValidation.ValidationContext(ValidationRegistry().GetOrLoadAllValidators()).Validate(stage)`; maps `Error→ERROR`, `Warn→WARNING`, `Info→INFO`; `prim` from the first site (`site.GetPrim().GetPath()` when `IsPrim()`, else property path, else `''`); `data={'validator': name, 'error': e.GetName()}`; fix text `'see OpenUSD validator <name>'`. **Skips** error names our checks own: `{'MissingDefaultPrim', 'MissingUpAxisMetadata', 'MissingMetersPerUnitMetadata'}` (verified: usd-core 26.11 reports these on a bare stage).

- [ ] **Step 1: Failing tests**

```python
def test_clean_stage_has_no_stage_issues():
    assert validate(clean_mesh_stage(), checks=['stage.*', 'usd.builtin']).issues == []

def test_missing_default_prim_reported_and_repaired_with_single_root(): ...
def test_default_prim_not_repairable_with_two_roots(): ...
def test_missing_metadata_repaired_to_fallbacks(): ...
def test_builtin_reports_missing_reference_and_skips_owned_errors():
    # stage with a reference to 'nope.usda' and no default prim
    ids = {(i.check, i.data.get('error')) for i in validate(stage, checks=['usd.builtin']).issues}
    assert any(e and 'Reference' in e for _, e in ids)
    assert ('usd.builtin', 'MissingDefaultPrim') not in ids
```

- [ ] **Step 2–4:** run `python -m pytest tests/test_validate_checks_stage.py -v` (FAIL → implement → PASS). If the missing-reference error name differs, assert on the validator name `usdUtilsValidators:MissingReferenceValidator` instead.
- [ ] **Step 5: Commit** `feat(validate): stage metadata and OpenUSD built-in checks`

---

### Task 5: Mesh checks — structure

**Files:**
- Create: `checks/_mesh.py` (first half); `tests/test_validate_checks_mesh.py`

**Interfaces:**
- Consumes: `traverse_meshes`, `MeshData`, `face_areas`, `primvar_expected_size`, `mesh_primvars`, `delete_faces`, `TimeSampledError`.
- Produces checks (every repair catches `TimeSampledError`, logs a warning naming the prim, and skips that mesh):
  - `mesh.topology` (ERROR, `repair_order=20`): missing/empty points, counts or indices (an empty mesh with all three empty is one WARNING "empty mesh" instead); `sum(counts) != len(indices)`; indices `< 0` or `>= num_points`; faces with `< 3` corners. Repair: `delete_faces` for faces with < 3 corners or out-of-range indices (only when `sum(counts) == len(indices)`; otherwise unrepairable, return 0). `data`: counts and first 10 face indices.
  - `mesh.nonfinite` (ERROR): NaN/inf in points or any float primvar.
  - `mesh.primvar_size` (ERROR): element count (values ÷ `elementSize`, or index count when indexed) ≠ `primvar_expected_size`; indexed primvar indices out of value range.
  - `mesh.extent` (WARNING, `repair_order=90`): `extent` missing, or differs from `ComputeExtentFromPlugins` by more than `1e-6 × diag`. Repair recomputes.
  - `mesh.ngons` (`profile.ngon_severity`): faces with > 4 corners; count in message.
  - `mesh.budget` (WARNING): triangles (`sum(counts - 2)`) > `profile.max_triangles_per_mesh` when set.
- Later structural checks in this module and Task 6 skip a mesh that `mesh.topology` would flag (shared private `_topology_ok(md) -> bool`), so they never index out of range.

- [ ] **Step 1: Failing tests** — each: clean cube → no issue; broken variant → exactly the expected issue; repair (where present) via a stage-level helper `run_repair(stage, check_id)` in `_validate_stages.py` that calls the check's `repair` on its issues, then re-validate → no issue.

```python
def test_topology_out_of_range_index_reported_and_repaired(): ...
def test_topology_count_sum_mismatch_not_repairable(): ...
def test_empty_mesh_is_single_warning(): ...
def test_all_points_coincident_does_not_crash():            # Review Focus 4: diag == 0
    report = validate(coincident_stage, checks=['mesh.*'])
    assert not any(i.check.endswith('.crashed') for i in report.issues)
def test_stage_without_meshes_is_clean(): ...
def test_nonfinite_points_and_uvs(): ...
def test_primvar_size_mismatch_and_bad_indices(): ...
def test_extent_missing_repaired(): ...
def test_ngons_severity_follows_profile(): ...              # custom Profile via dataclasses.replace(ngon_severity=WARNING)
def test_budget_only_when_profile_sets_limit(): ...
def test_instanced_prototype_reported_once():               # Review Focus 2
    assert len([i for i in report.issues if i.check == 'mesh.topology']) == 1
```

- [ ] **Step 2–4:** `python -m pytest tests/test_validate_checks_mesh.py -v` (FAIL → implement → PASS).
- [ ] **Step 5: Commit** `feat(validate): mesh structure checks`

---

### Task 6: Mesh checks — surface quality, normals, UVs

**Files:**
- Modify: `checks/_mesh.py`; `tests/test_validate_checks_mesh.py`

**Interfaces:**
- Consumes: Task 5 helpers, `face_edges`, `uv_primvars`, `weld_points`, `remove_unused_points`.
- Produces checks:
  - `mesh.degenerate_faces` (WARNING, `repair_order=30`): `face_areas < area_tolerance × diag²`. Repair: `delete_faces`. With `diag == 0` every face is degenerate (reported, not crashed).
  - `mesh.duplicate_vertices` (WARNING, `repair_order=40`): key = `round(points / (weld_tolerance × diag))` plus, for every **vertex/varying** primvar (normals, skin, colours, vertex-interpolated UVs), its per-point values rounded to 6 decimals; `np.unique(keys, axis=0, return_inverse=True)`; groups of size > 1 are duplicates. Points that coincide but differ in any vertex primvar (UV seams) are **not** reported. Repair: `weld_points(mesh, representative)` with the lowest index per group. Skip when `diag == 0`.
  - `mesh.unused_vertices` (WARNING, `repair_order=50`): points not referenced by `faceVertexIndices`. Repair: `remove_unused_points`.
  - `mesh.nonmanifold_edges` (WARNING): edges from `face_edges` occurring in > 2 faces.
  - `mesh.normals` (WARNING): missing when `profile.require_normals` and `subdivisionScheme == 'none'` (a subdiv mesh without normals is fine); wrong element count (owned by `mesh.primvar_size`, so not repeated here); zero-length vectors. Repair (`repair_order=60`): normalise non-zero vectors only. Separate check `mesh.normals_compute` (WARNING, `repair_changes_appearance=True`, `repair_order=61`): same "missing" condition; repair authors area-weighted vertex normals (`normals` attr, `vertex` interpolation).
  - `mesh.uvs` (`repair_order` n/a, no repair): no UV primvar → ERROR when `profile.require_uvs` else WARNING; more UV primvars than `profile.max_uv_sets` → WARNING; faces with zero UV area (first UV set, Newell area in 2D with z=0) below `uv_area_tolerance` → WARNING with count.

- [ ] **Step 1: Failing tests**

```python
def test_degenerate_faces_reported_and_deleted(): ...
def test_duplicate_vertices_welded_when_primvars_match(): ...
def test_uv_seam_coincident_vertices_not_reported():
    # two coincident points with different vertex-interpolated st
    assert not [i for i in validate(seam_stage, checks=['mesh.duplicate_vertices']).issues]
def test_unused_vertices_removed(): ...
def test_nonmanifold_edge_three_faces(): ...
def test_missing_normals_ignored_for_subdiv_meshes(): ...
def test_zero_length_normals_normalised_by_repair(): ...
def test_normals_compute_only_runs_when_included(): ...     # via repair() in Task 9; here: check flag + direct repair call
def test_missing_uvs_error_for_unreal_warning_for_render(): ...
def test_too_many_uv_sets_godot(): ...                      # 3 sets, godot -> warning
def test_zero_uv_area_faces_counted(): ...
```

- [ ] **Step 2–4:** run the mesh check tests (FAIL → implement → PASS).
- [ ] **Step 5: Commit** `feat(validate): degenerate, duplicate, unused, normals and UV checks`

---

### Task 7: Material checks

**Files:**
- Create: `checks/_material.py`; `tests/test_validate_checks_material.py`

**Interfaces:**
- Produces:
  - `material.unbound` (WARNING): each `UsdGeom.Gprim` (instance prototypes once) where `UsdShade.MaterialBindingAPI(prim).ComputeBoundMaterial()[0]` is invalid **and** not every face-type `GeomSubset` has a bound material.
  - `material.textures` (ERROR): each `UsdShade.Shader` with `info:id == 'UsdUVTexture'` whose `inputs:file` `Sdf.AssetPath` has an empty `resolvedPath` (or is unauthored). `data={'file': authored path}`. Message names the shader and file.

- [ ] **Step 1: Failing tests:** `test_clean_cube_material_ok`, `test_unbound_mesh_warned`, `test_mesh_bound_through_all_subsets_ok`, `test_missing_texture_file_error(tmp_path)`, `test_existing_texture_file_ok(tmp_path)` (write a 1×1 PNG with `QtGui.QImage` or raw bytes).
- [ ] **Step 2–4:** `python -m pytest tests/test_validate_checks_material.py -v` (FAIL → implement → PASS).
- [ ] **Step 5: Commit** `feat(validate): material binding and texture checks`

---

### Task 8: Skinning checks

**Files:**
- Create: `checks/_skin.py`; add `skinned_stage()` to `tests/_validate_stages.py`; `tests/test_validate_checks_skin.py`

**Interfaces:**
- Consumes: `traverse_meshes`, `read_attr`, `TimeSampledError`.
- `skinned_stage()`: `SkelRoot /Asset`, `Skeleton` with 3 joints (bind/rest transforms authored), the cube bound via `UsdSkel.BindingAPI` with `elementSize=2` indices/weights summing to 1 and `geomBindTransform`.
- Produces (skinned mesh = `UsdSkel.BindingAPI` applied with `primvars:skel:jointIndices` authored); joint list = binding `skel:joints` if authored else the skeleton's `joints`:
  - `skin.binding`: no skeleton from `UsdSkel.BindingAPI(prim).GetInheritedSkeleton()` → ERROR; `geomBindTransform` unauthored → WARNING.
  - `skin.indices` (ERROR): indices and weights lengths differ or are not `num_points × elementSize`; any index `< 0` or `>= len(joints)`.
  - `skin.influences` (WARNING, `repair_order=70`): `elementSize > profile.max_influences` (skip when None) **and** some vertex has more than `max_influences` non-zero weights; repair keeps the N largest per vertex (`np.argsort` descending), renormalises, writes both primvars with `elementSize = N`.
  - `skin.weights` (`repair_order=80`): per-vertex sum differs from 1 by > `weight_tolerance` → WARNING (repairable: divide by sum); negative weights → ERROR; all-zero vertices → ERROR (not repaired; the repair leaves them untouched).
  - `skel.transforms` (ERROR): skeleton `bindTransforms` or `restTransforms` count (when authored) ≠ joint count.
  - Skin checks skip meshes whose indices/weights are malformed for earlier checks (`skin.indices`), as in Task 5.

- [ ] **Step 1: Failing tests:** `test_clean_skin_no_issues`, `test_unbound_skeleton_error`, `test_missing_geom_bind_transform_warning`, `test_joint_index_out_of_range`, `test_weights_length_mismatch`, `test_influences_trimmed_for_unity`:

```python
def test_influences_trimmed_for_unity():
    # elementSize=6, 5 non-zero weights per vertex; unity (4) -> warning; repair -> elementSize 4, sums == 1
    assert prim.GetAttribute('primvars:skel:jointWeights').GetMetadata('elementSize') == 4
```
  plus `test_influences_ok_for_unreal_same_data`, `test_weights_not_normalised_repaired`, `test_negative_and_zero_weights_errors`, `test_skel_transforms_count_mismatch`.
- [ ] **Step 2–4:** `python -m pytest tests/test_validate_checks_skin.py -v` (FAIL → implement → PASS).
- [ ] **Step 5: Commit** `feat(validate): skinning and skeleton checks`

---

### Task 9: `repair()` — copy-only, with USDZ

**Files:**
- Modify: `src/deda/core/validate/_runner.py`; `__init__.py` exports; `tests/test_validate_repair.py`

**Interfaces:**
- Produces: `repair(source: str | Path, output: str | Path | None = None, *, profile: str | Profile | None = None, checks: Iterable[str] | None = None, include_appearance: Iterable[str] = (), overwrite: bool = False) -> RepairResult`; `default_repair_output(source: Path) -> Path` = `source.with_name(f'{source.stem}.repaired{source.suffix}')`.
- Algorithm:
  1. Resolve `output`; `ValueError` if it resolves to the same file as `source`; `FileExistsError` if it exists and not `overwrite`.
  2. `before = validate(stage, profile, checks)`; `layer = stage.Flatten()`; `work = Usd.Stage.Open(layer)`.
  3. For each selected check in `all_checks()` order that `can_repair()`, has issues in a fresh validate of `work`, and is not appearance-changing unless its id is in `include_appearance`: `count = check.repair(ctx, issues)`; record non-zero counts in `repaired`. Re-validate between checks (later checks see earlier edits).
  4. Write: `.usdz` → export `work.GetRootLayer()` to `<tmpdir>/<stem>.usdc`, then `UsdUtils.CreateNewUsdzPackage(Sdf.AssetPath(tmp), str(output))`; anything else → `layer.Export(str(output))`. Verify in the test that flattened asset paths into the source package resolve; if `Flatten` leaves package-relative paths, rewrite them with `UsdUtils.ModifyAssetPaths` to the resolved paths before packaging.
  5. `after = validate(output, profile, checks)`; return `RepairResult`.
- `include_appearance` ids must be valid check ids (`ValueError` otherwise).

- [ ] **Step 1: Failing tests**

```python
def test_repair_writes_copy_and_leaves_source_byte_identical(tmp_path):
    src = write_broken_usda(tmp_path)            # degenerate face + unused vertex + missing metadata
    before = src.read_bytes()
    result = repair(src)
    assert src.read_bytes() == before
    assert result.output == tmp_path / 'broken.repaired.usda'
    assert result.repaired.keys() >= {'mesh.degenerate_faces', 'mesh.unused_vertices', 'stage.metadata'}
    assert not [i for i in result.after.issues if i.check in result.repaired]

def test_repair_refuses_output_equal_to_source(tmp_path): ...
def test_repair_refuses_existing_output_unless_overwrite(tmp_path): ...
def test_repair_is_idempotent(tmp_path): ...               # repairing the repaired file repairs nothing
def test_appearance_repair_needs_include(tmp_path):
    assert 'mesh.normals_compute' not in repair(src).repaired
    assert 'mesh.normals_compute' in repair(src, tmp_path / 'b.usda', include_appearance=['mesh.normals_compute']).repaired
def test_repair_unknown_include_appearance_raises(tmp_path): ...
def test_repair_usdz_keeps_textures(tmp_path):           # Review Focus 5
    out = repair(usdz_with_texture_and_degenerate_face(tmp_path)).output
    assert any(n.endswith('.png') for n in zipfile.ZipFile(out).namelist())
    assert not [i for i in validate(out, checks=['material.textures', 'usd.builtin']).issues if i.severity == Severity.ERROR]
def test_repair_fixes_instanced_prototype(tmp_path): ...  # Review Focus 2
def test_repair_skips_time_sampled_mesh_with_warning(tmp_path, caplog): ...  # Review Focus 1
```

- [ ] **Step 2–4:** `python -m pytest tests/test_validate_repair.py -v` (FAIL → implement → PASS).
- [ ] **Step 5: Commit** `feat(validate): copy-only repair with usdz repackaging`

---

### Task 10: Command line

**Files:**
- Create: `src/deda/core/validate/_cli.py`, `__main__.py`; `tests/test_validate_cli.py`
- Modify: `src/dedaverse/__main__.py` (`dedaverse.add_command(validate_command, name='validate')`), `tests/test_imports.py`

**Interfaces:**
- Produces `validate_command` (click):
  `PATHS... [--profile NAME] [--check ID]... [--strict] [--json FILE] [--repair] [--output PATH] [--overwrite] [--include-appearance ID]...`
  - `--profile` choices = `sorted(PROFILES)`.
  - Prints `report.summary()` per path (after repair: the repaired file's report plus a line `repaired <check>: <n>` per check and the output path).
  - `--json`: one file holding `{"reports": [...]}` (repair runs: `RepairResult.to_dict()` entries).
  - Exit: 0 when every report `ok(strict)`, 1 otherwise; 2 for usage errors (`--output` with several paths, `--output`/`--overwrite`/`--include-appearance` without `--repair`, unopenable file, `ValueError`/`FileExistsError` from `repair`), printing `error: <message>` to stderr.
- `__main__.py`: `validate_command(prog_name='python -m deda.core.validate')` under `if __name__ == '__main__':`.

- [ ] **Step 1: Failing tests** with `click.testing.CliRunner`: clean file → exit 0 and summary printed; broken file → exit 1; warnings only → 0, with `--strict` → 1; `--json` file content; `--repair` writes `x.repaired.usda` and exits 0 when all fixed; `--output` with two paths → 2; `--overwrite` without `--repair` → 2; missing file → 2; `dedaverse validate --help` lists the command (import `dedaverse.__main__.dedaverse`).
- [ ] **Step 2–4:** `python -m pytest tests/test_validate_cli.py -v` (FAIL → implement → PASS).
- [ ] **Step 5: Commit** `feat(validate): dedaverse validate command`

---

### Task 11: Game Asset Optimizer hook

**Files:**
- Modify: `src/deda/plugins/game_asset/_options.py`, `_runner.py`, `__main__.py`; `tests/test_game_asset_options.py`, `tests/test_game_asset_runner.py`

**Interfaces:**
- `OptimizeOptions.validate_source: bool = True` (docstring line: "Check USD sources with `deda.core.validate` before running Blender (warn only).").
- `OptimizeResult.validation: dict = field(default_factory=dict)` — the source `Report.to_dict()`, or `{}`.
- In `optimize()`, after options/Blender checks and before Blender runs: when `validate_source` and the suffix is in `('.usd', '.usda', '.usdc', '.usdz')`, call `_validate_source(source) -> dict` which runs `validate(source)`, logs `report.summary()` at WARNING if any warning/error else INFO, and returns `report.to_dict()`; on `ValueError` logs a warning and returns `{}`. After Blender returns: set `result.validation`, append `f'source validation: {e} errors, {w} warnings'` to `result.warnings` when non-zero, and rewrite `result.report` JSON (if the file exists) with `result.to_dict()`.
- CLI flag `--no-validate` → `validate_source=False`.

- [ ] **Step 1: Failing tests** (existing runner tests fake Blender; follow them): `test_optimize_validates_usd_source_and_writes_report`, `test_optimize_skips_validation_for_glb`, `test_optimize_skips_validation_when_disabled`, `test_optimize_validation_open_failure_is_warning_only`, `test_cli_no_validate_flag`, `test_options_round_trip_validate_source`.
- [ ] **Step 2–4:** `python -m pytest tests/test_game_asset_options.py tests/test_game_asset_runner.py tests/test_game_asset_app.py -v` (FAIL → implement → PASS).
- [ ] **Step 5: Commit** `feat(game_asset): validate USD sources before optimizing`

---

### Task 12: Docs and full verification

**Files:**
- Create: `docs/VALIDATION.md` (usage: Python, CLI, project setting; profiles table; checks table with severity and repair; repair rules incl. appearance opt-in and copy-only; built-in validator note; optimizer hook)
- Modify: `docs/pipeline/10_TOOLING_GAPS.md` Gap F (link to `VALIDATION.md`, note model/rig technical checks now exist), `README.md` only if it lists tools, `AGENTS.md` §16 References (add `docs/VALIDATION.md`)

- [ ] **Step 1:** Write the docs.
- [ ] **Step 2:** Run the full gate:
  - `QT_QPA_PLATFORM=offscreen python -m pytest tests/ -m "not network" --cov=src/deda --cov-report=term-missing` → all pass; every `src/deda/core/validate` file 100%.
  - `pylint src/deda --rcfile=.pylintrc --fail-under=8.5` → passes, no messages in new files.
  - `bandit -r src/deda -c pyproject.toml -f screen` → no new findings.
- [ ] **Step 3: Commit** `docs: asset validation guide`; push; watch CI on PR #90 to green.
