# Asset Validation (`deda.core.validate`) — Design

Status: draft for approval · 2026-12-19

## Intent

Catch technical defects in an asset's USD scene graph before it moves downstream: to the next pipeline step, into
a game engine, or into a renderer. Each problem is reported with a suggested fix; fixes that are safe to automate
can be applied on request. Creative judgement stays with the Director — these checks keep technical defects out of
review (pipeline doc [10 §10.8, Gap F](../../pipeline/10_TOOLING_GAPS.md)).

This is project 1 of 2. Project 2 is a general GLB/glTF → USD converter (replacing the TRELLIS-only one, see
[Follow-on](#follow-on-project-2-glbgltf--usd-converter)); it runs this validation on everything it writes.

## Goals

- One headless Python package, `deda.core.validate`, that checks a USD file or an open `Usd.Stage` and returns a
  structured report (issues with severity, prim path, message, suggested fix, whether auto-repair exists).
- Named **profiles** holding target limits: `unreal` (default), `unity`, `godot`, `render`. The project chooses one
  with a new `ProjectConfig.validation_profile` setting; a call or CLI flag can override it.
- Include OpenUSD's built-in validators (`pxr.UsdValidation`, ~30 in usd-core 26.11) as one check, mapping their
  errors into the same report.
- Optional auto-repair that **never modifies the source**: repairs are written to a new file.
- Entry points: Python API, `dedaverse validate` CLI command, and a hook in the Game Asset Optimizer (USD → engine).
- Fast on dense generated meshes (700k triangles): geometry checks are numpy-vectorised.

## Non-goals

- Checking files that are not USD (GLB, FBX, OBJ). GLB is checked after conversion, in project 2.
- Creative/art-bible checks (albedo ranges, texel density targets, naming conventions) — later, on this framework.
- Per-project custom profile values in config (only choosing a named profile). Later if needed.
- A UI panel. The report is JSON + log/CLI text; a viewer panel can come later.
- Registering our checks into `UsdValidation`'s global registry (approach A, rejected below).
- Time-sampled geometry beyond one sample (see Constraints).

## Anti-goals

- Repairs that silently change how an asset looks or deforms. Anything that changes appearance (e.g. computing
  normals) is listed as a repair but only runs when explicitly asked for by check id, never by `--repair` alone.
- Flagging legitimate data as errors: e.g. coincident vertices along UV seams are normal and must not be "welded".
- Blocking work: validation warns; it does not stop the optimizer or converter (callers can choose to stop on errors).

## Approaches

| | Approach | Trade-off |
|---|---|---|
| A | Register every check as a `UsdValidation` validator + fixer; profiles as validator suites | Native to OpenUSD, but validators receive only the prim (profile limits need a copy per profile or global state); registration is process-global and permanent (tests leak); thin Python docs; Python-registered checks still don't show in `usdchecker` |
| **B (chosen)** | **Own small framework; one check wraps USD's built-in validators** | Profiles are plain data; tests isolate cleanly; repairs on a copy; keeps built-in coverage. Our checks aren't visible to other USD tools |
| C | Own framework, ignore `UsdValidation` | Simplest, but re-implements missing-reference, USDZ-packaging, material/skel binding checks |

B was chosen by the user. Any check can move to A later without changing the report format.

## Design

### Package layout

```
src/deda/core/validate/
├── __init__.py        # public API re-exports
├── __main__.py        # python -m deda.core.validate ... (same as the CLI command)
├── _types.py          # Severity, Issue, Report, Check base, CheckContext
├── _profiles.py       # Profile dataclass, PROFILES, get_profile(), resolve_profile()
├── _registry.py       # register_check(), all_checks()
├── _runner.py         # validate(), repair()
├── _mesh_edit.py      # face/vertex deletion with primvar + GeomSubset remapping
└── checks/
    ├── __init__.py    # imports modules so checks self-register
    ├── _stage.py
    ├── _mesh.py
    ├── _material.py
    ├── _skin.py
    └── _usd_builtin.py
```

### Core types

```python
class Severity(IntEnum): INFO = 10; WARNING = 20; ERROR = 30

@dataclass
class Issue:
    check: str               # check id, e.g. 'mesh.degenerate_faces'
    severity: Severity
    prim: str                # prim path ('' for stage-level)
    message: str             # what is wrong, with counts ("412 zero-area faces")
    fix: str                 # how to fix it by hand
    repairable: bool         # an automatic repair exists
    data: dict               # small, JSON-safe details (counts, first N indices)

class Check:
    id: str; description: str; repair_changes_appearance: bool = False
    def check(self, ctx: CheckContext) -> list[Issue]: ...
    def repair(self, ctx: CheckContext, issues: list[Issue]) -> int: ...   # optional; returns items fixed

@dataclass
class CheckContext:
    stage: Usd.Stage; profile: Profile; time: Usd.TimeCode

@dataclass
class Report:
    source: str; profile: str; issues: list[Issue]; checks_run: list[str]; duration_s: float
    def ok(self, strict=False) -> bool        # no errors (and no warnings if strict)
    def summary(self) -> str                  # human-readable, grouped by severity then check
    def to_dict()/to_json()
```

Checks register with a decorator (`@register_check`). Severity can come from the profile (e.g. n-gons are INFO for
`unreal`, WARNING for a strict-triangles profile).

### Profiles

`Profile` dataclass fields (values per built-in profile are the builder's to set from engine docs; starting points):

| Field | unreal | unity | godot | render |
|---|---|---|---|---|
| `max_influences` | 8 | 4 | 4 | None |
| `max_uv_sets` | 8 | 8 | 2 | None |
| `require_uvs` | True | True | True | False (warn) |
| `require_normals` | True | True | True | False (subdiv meshes exempt) |
| `ngon_severity` | INFO | INFO | INFO | INFO |
| `max_triangles_per_mesh` | None | None | None | None |
| `area_tolerance`, `weld_tolerance` | relative to bbox diagonal (e.g. 1e-12 of diag², 1e-6 of diag) | same | same | same |
| `weight_tolerance` | 1e-3 | same | same | same |

`resolve_profile(name=None)`: explicit name → `LayeredConfig.instance().current_project.validation_profile` →
`'unreal'`. Unknown name → `ValueError` listing valid names.

### Configuration

`ProjectConfig.validation_profile: str | None = None` (documented in the class docstring). Older `project.cfg` files
without the key load unchanged.

### Checks (first set)

| Id | Finds | Severity | Repair |
|---|---|---|---|
| `stage.default_prim` | No default prim | ERROR | Set it when there is exactly one root prim |
| `stage.metadata` | `upAxis` / `metersPerUnit` not authored | WARNING | Author the USD fallback values explicitly (no visual change) |
| `usd.builtin` | Everything `UsdValidation`'s built-in validators report (missing references, USDZ packaging, material/skel binding rules, normal-map textures, composition errors…) | mapped from USD error type | None |
| `mesh.topology` | Missing points/counts/indices; `sum(counts) != len(indices)`; indices out of range; faces with < 3 vertices | ERROR | Delete faces with < 3 vertices or bad indices (primvars/subsets remapped) |
| `mesh.nonfinite` | NaN/inf in points, normals, primvars | ERROR | None |
| `mesh.primvar_size` | Primvar element count doesn't match its interpolation; indexed primvar indices out of range | ERROR | None |
| `mesh.degenerate_faces` | Zero-area faces (area below tolerance) | WARNING | Delete them (remap primvars/subsets) |
| `mesh.duplicate_vertices` | Vertices within weld tolerance **whose vertex-interpolated primvars also match** (true redundancy). Coincident vertices that differ in UVs/normals (seams) are not reported | WARNING | Weld (remap indices, drop unused) |
| `mesh.unused_vertices` | Points no face references | WARNING | Remove (remap vertex primvars, skin) |
| `mesh.nonmanifold_edges` | Edges shared by > 2 faces | WARNING | None |
| `mesh.ngons` | Faces with > 4 vertices | profile | None (fan triangulation breaks concave faces) |
| `mesh.normals` | Missing (when required and `subdivisionScheme == none`), wrong count, zero-length | WARNING | Normalize non-zero normals; *computing* missing normals is a separate, explicit-only repair (`repair_changes_appearance`) |
| `mesh.uvs` | No texcoord primvar (when required); more UV sets than profile allows; faces with zero UV area | ERROR/WARNING/WARNING | None |
| `mesh.extent` | `extent` missing or not matching points | WARNING | Recompute |
| `mesh.budget` | Triangles over `max_triangles_per_mesh` | WARNING | None |
| `material.unbound` | Gprim with no resolved material binding | WARNING | None |
| `material.textures` | `UsdUVTexture` `inputs:file` that doesn't resolve | ERROR | None |
| `skin.weights` | Per-vertex weights not summing to 1 (± tolerance); negative weights; all-zero vertices | WARNING / ERROR (all-zero) | Renormalize (all-zero not repairable) |
| `skin.influences` | `elementSize` > profile `max_influences` | WARNING | Keep the N largest, renormalize, rewrite `elementSize` |
| `skin.indices` | Joint indices out of range of the bound skeleton/`skel:joints`; indices/weights length mismatch | ERROR | None |
| `skin.binding` | Skinned mesh with no resolvable skeleton; missing `geomBindTransform` | ERROR / WARNING | None |
| `skel.transforms` | `bindTransforms` / `restTransforms` count ≠ joint count | ERROR | None |

Messages include counts and the first few offending indices (in `data`), never thousands of entries.

### Running

```python
from deda.core.validate import validate, repair
report = validate('axe.usdz')                    # profile from project, default unreal
report = validate(stage, profile='unity', checks=['mesh.*'])
print(report.summary()); report.ok()
result = repair('axe.usdz', output=None, profile=None, checks=None, include_appearance=())
# -> RepairResult(output: Path, repaired: dict[check_id, count], report_before, report_after)
```

- Traversal: `stage.Traverse(Usd.TraverseInstanceProxies())` for checking; each prototype is checked once (issues
  report the prototype path). Inactive/abstract prims are skipped.
- Time: attributes are read at the default time code, or at the first authored time sample when there is no default.
- A check that raises is caught, logged with the traceback, and reported as one ERROR issue `<check>.crashed`; the
  other checks still run.

### Repair (never touches the source)

1. Open the source stage and flatten it into an in-memory layer (`stage.Flatten()`), so prototype prims and
   referenced data are editable in one place.
2. Open a stage on that layer, run the checks, apply each repairable check's `repair()` (only checks selected;
   appearance-changing repairs only when named in `include_appearance`).
3. Re-validate and write the result to `output`, default `<stem>.repaired<ext>` beside the source:
   - `.usd/.usda/.usdc` → exported layer;
   - `.usdz` → repackaged with `UsdUtils.CreateNewUsdzPackage` so textures travel with it. Test must prove a repaired
     usdz still contains its textures and passes `usd.builtin`.
4. Refuse to overwrite an existing output unless `overwrite=True`; refuse `output == source`.

Shared helper `_mesh_edit` deletes faces / vertices and remaps `faceVertexCounts/Indices`, primvars of every
interpolation (including indexed primvars), `GeomSubset` indices, normals, and skinning primvars.

### CLI

```
dedaverse validate PATH [PATH...] [--profile NAME] [--check ID]... [--strict] [--json FILE]
                                  [--repair] [--output PATH] [--overwrite] [--include-appearance ID]...
```

Prints `report.summary()` per file. Exit code 0 = no errors (warnings allowed unless `--strict`), 1 = errors found
(or remain after repair), 2 = bad arguments / unreadable file. `--output` only with a single PATH.
`python -m deda.core.validate` is the same command.

### Hooks

- **Game Asset Optimizer (USD → engine):** in `optimize()`, when the source is USD and `OptimizeOptions.validate`
  (new, default `True`) is set, run `validate()` before launching Blender, log the summary, and attach the report to
  `OptimizeResult.validation` (dict) and `<name>_report.json`. Warn-only; no repair. CLI flag `--no-validate`.
  Its GLB/FBX outputs are not USD and are not checked here (project 2's GLB reader makes that possible later).
- **GLB → USD:** added with the converter in project 2.

### Docs and tests

- `docs/VALIDATION.md`: usage, profiles table, check table, repair rules. Update Gap F in
  `docs/pipeline/10_TOOLING_GAPS.md` to point at it.
- Tests (offline, `tmp_path`): one file per module (`test_validate_types.py`, `_profiles`, `_runner`, `_mesh_edit`,
  `_checks_stage/mesh/material/skin`, `_builtin`, `_cli`). Each check: a clean stage passes, a built-to-fail stage is
  reported, repair (where present) fixes it and is idempotent, and the source file is byte-identical afterwards.
  Seam case: coincident vertices with differing UVs are *not* reported. 100% coverage of the new package. Add the
  modules to `tests/test_imports.py`. pylint clean on new code.

## Left to the builder

Exact profile numbers (verify against engine docs), tolerance defaults, mapping of `UsdValidation` error types to
severities, report text wording, whether `material.textures` deduplicates with the built-in missing-reference
validator.

## Follow-on: project 2, GLB/glTF → USD converter

Decided so far (to be designed separately): replaces the TRELLIS-specific `_glb_to_usd` with a shared converter used
by TRELLIS, Tripo3D and any GLB source; supports every feature both formats share (hierarchy, transforms, meshes
with normals/tangents/multiple UV sets/colors, PBR materials → `UsdPreviewSurface`, skins → UsdSkel, animation, morph
targets → blend shapes, cameras, punctual lights); GLB with embedded textures → `.usdz`; parses GLB directly with
`pxr` + numpy + stdlib; Draco/meshopt-compressed files are rejected with a clear error for now; validates its output
with this package.
