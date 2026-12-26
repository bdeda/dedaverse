# Asset Validation

`deda.core.validate` checks a USD asset's scene graph for technical problems before it goes downstream: to the
next pipeline step, into a game engine, or into a renderer. Every problem comes with a suggested fix; problems with
a safe automatic fix can be repaired into a **new file** (the source is never modified).

Creative judgement stays with the Director; these checks keep technical defects out of review
([pipeline Gap F](pipeline/10_TOOLING_GAPS.md#108-gap-f--automated-acceptance-checks)).

## Use

```bash
dedaverse validate axe.usdz                          # profile from the current project (default: unreal)
dedaverse validate axe.usdz --profile unity --strict # fail on warnings too
dedaverse validate a.usda b.usdz --json report.json
dedaverse validate axe.usdz --check 'mesh.*' --check 'skin.*'
dedaverse validate axe.usdz --repair                 # writes axe.repaired.usdz
dedaverse validate axe.usdz --repair --output fixed.usdz --overwrite
dedaverse validate axe.usdz --repair --include-appearance mesh.normals_compute
python -m deda.core.validate axe.usdz                # same command
```

Exit status: `0` when no file has errors (or warnings, with `--strict`), `1` otherwise, `2` for bad usage or a file
that cannot be opened.

```python
from deda.core.validate import repair, validate

report = validate('axe.usdz')                      # or an open Usd.Stage
print(report.summary())
report.ok(), report.ok(strict=True), report.to_json()

result = repair('axe.usdz')                         # -> axe.repaired.usdz
result.output, result.repaired, result.after.ok()
```

## Profiles

The project chooses its target with `validation_profile` in `.dedaverse/project.cfg` (`unreal` when unset); a call
or `--profile` overrides it.

| Setting | unreal | unity | godot | render |
|---|---|---|---|---|
| Max joint influences per vertex | 8 | 4 | 4 | — |
| Max UV sets | 8 | 8 | 2 | — |
| Missing UVs | error | error | error | warning |
| Normals required on polygonal meshes | yes | yes | yes | no |
| n-gon severity | info | info | info | info |
| Triangle budget per mesh | — | — | — | — |

Tolerances are relative to each mesh's bounding-box diagonal `d`: faces below `1e-12·d²` are zero-area, vertices
closer than `1e-6·d` coincide. Skin weights may differ from 1 by `1e-3`.

## Checks

| Id | Finds | Severity | Auto-repair |
|---|---|---|---|
| `stage.default_prim` | No default prim | error | Set it when there is exactly one root prim |
| `stage.metadata` | `upAxis` / `metersPerUnit` not authored | warning | Author the USD fallbacks (no visual change) |
| `usd.builtin` | OpenUSD's own validators: composition errors, missing references, USDZ packaging, material and skel binding rules, normal-map textures… | from OpenUSD | — |
| `mesh.topology` | Missing points/counts/indices, count mismatch, out-of-range indices, faces with < 3 vertices; empty meshes (warning) | error | Delete faces with < 3 vertices or bad indices |
| `mesh.nonfinite` | NaN/inf in points or float primvars | error | — |
| `mesh.primvar_size` | Primvar sizes that don't match their interpolation; indices out of range | error | — |
| `mesh.degenerate_faces` | Zero-area faces | warning | Delete them (never every face of a mesh) |
| `mesh.duplicate_vertices` | Coincident vertices whose UVs, normals, skin and other per-vertex data also match. Coincident vertices along UV seams are **not** reported | warning | Weld, then delete faces the weld collapsed |
| `mesh.unused_vertices` | Points no face uses | warning | Remove |
| `mesh.nonmanifold_edges` | Edges shared by more than two faces | warning | — |
| `mesh.ngons` | Faces with more than 4 vertices | profile | — |
| `mesh.normals` | Missing normals on polygonal meshes; zero-length or non-unit normals | warning | Normalise |
| `mesh.normals_compute` | Meshes that could get computed smooth normals | info | **Opt-in**: author smooth vertex normals |
| `mesh.subdivision_scheme` | `subdivisionScheme` not authored, so USD treats the mesh as Catmull-Clark (common in GLB conversions) | warning | **Opt-in**: author `none` |
| `mesh.uvs` | No UV set, too many UV sets, faces with zero UV area | error / warning | — |
| `mesh.extent` | Extent missing or stale | warning | Recompute |
| `mesh.budget` | Triangles over the profile budget | warning | — |
| `material.unbound` | Rendered gprims with no material (directly, inherited, or through bound subsets that cover every rendered face; `holeIndices` faces are exempt on subdivision meshes). Instances are tested where they are placed, so bindings on the instance count | warning | — |
| `material.textures` | `UsdUVTexture` files that don't resolve (UDIM sets are skipped) | error | — |
| `skin.binding` | Skinned mesh without a skeleton; no `geomBindTransform` | error / warning | — |
| `skin.indices` | Joint indices/weights not sized for the points; indices out of range of the joints | error | — |
| `skin.influences` | Vertices using more joints than the profile allows | warning | **Opt-in**: keep the largest, renormalise |
| `skin.weights` | Weights not summing to 1; negative weights; vertices with no weight | warning / error | Normalise |
| `skel.transforms` | Bind/rest transform counts that don't match the joints | error | — |

Meshes inside instances are checked (and reported) once, at their prototype.

## Repair rules

- The source file is never written. Output defaults to `<stem>.repaired<ext>` beside it; an existing file is only
  replaced with `overwrite=True` / `--overwrite`, and the output may never be the source.
- The stage is flattened in memory, repairs run in a fixed order (topology, faces, vertices, normals, skin, extent),
  each seeing the previous ones, and the output is validated again (`RepairResult.after`).
- **Appearance-changing repairs** (`mesh.normals_compute`, which loses hard edges, `mesh.subdivision_scheme`,
  which stops renderers subdividing, and `skin.influences`, which changes deformation) run only when named in
  `include_appearance` / `--include-appearance`. `--repair` alone never changes how an asset looks.
- Animated (time-sampled) geometry is never edited: the mesh is skipped with a warning and stays in the report.
- Point edits (weld, unused-point removal) are refused on meshes with blend shapes, subdivision corners/creases or
  point/edge `GeomSubset`s, which are indexed by point; the mesh is skipped with a warning.
  `velocities` and `accelerations` are kept in step, and points that differ in them are not welded. Face deletion
  also remaps `holeIndices` and face subsets.
- Flattening keeps only the selected variant of each variant set. `RepairResult.notes` (and `note:` lines from the
  command) list every variant set that lost variants.
- Texture files inside a source `.usdz` whose names would land outside the output folder are not extracted.
- There is no automatic triangulation of n-gons (fan triangulation breaks concave faces) and no axis or unit
  conversion (that is an artist's decision).
- `.usdz` outputs are repackaged with their textures; textures inside a source package are extracted from it,
  one folder per source package.
  Other outputs keep texture paths relative to the output file.

## Pipeline hooks

- **Game Asset Optimizer** (USD → engine): USD sources are validated before Blender runs. The summary is logged,
  the report is stored in `OptimizeResult.validation` and `<name>_report.json`, and errors/warnings are counted in
  `OptimizeResult.warnings`. It never blocks the run. Disable with `OptimizeOptions(validate_source=False)` or
  `--no-validate`. GLB/FBX outputs are not USD and are not checked yet.
- **GLB → USD**: the planned general converter will validate everything it writes.

## Adding a check

```python
from deda.core.validate import Check, Severity, register_check

@register_check
class MyCheck(Check):
    id = 'mesh.my_rule'
    description = 'One line.'

    def check(self, ctx):                      # ctx.stage, ctx.profile
        return [self.issue(Severity.WARNING, '/Asset/Geo', 'what is wrong', 'how to fix it', count=3)]

    def repair(self, ctx, issues):             # optional; return the number of items fixed
        ...
```

Put built-in checks in `deda/core/validate/checks/`, read geometry through `_geom.py`, and edit topology only through
`_mesh_edit.py` so every primvar and subset stays in step.
