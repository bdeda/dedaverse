# GPU Smoke and Fire Simulation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or
> superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Simulate smoke and fire on the GPU inside the Dedaverse viewer, with an editable grid, a NanoVDB cache and
flipbook export.

**Architecture:** A Warp engine in `deda.core.gpu_sim` knows nothing about Qt or OpenGL. A thin viewer plugin in
`deda.plugins.gpu_sim` docks a panel and draws the engine's image into the existing viewport through a new, generic
`ViewerPlugin` hook.

**Tech Stack:** Python 3.13, PySide6, OpenUSD with Usdviewq, PyOpenGL, `warp-lang`, pytest.

**Spec:** [GPU_SIM_DESIGN.md](GPU_SIM_DESIGN.md). Read it first; this plan does not repeat its reasons.

## Global Constraints

- NanoVDB only: no `.vdb` files, no OpenVDB dependency, no USD rebuilt with OpenVDB support.
- New extra, exactly: `sim = ["warp-lang>=1.20"]`. The base install must work without it.
- Nothing under `src/deda/plugins/` may import `warp` at module level.
- The opened stage's own layers are never edited. Working data goes in the session layer through `Usd.EditContext`.
- The solver works in metres with Z up. Conversion happens only in `deda/core/gpu_sim/_usd.py`.
- Grid axes are always multiples of 8 cells. Voxels are cubes.
- Follow `AGENTS.md`: Apache header on each `.py` file, type hints, docstrings, alphabetical members, specific
  exceptions, tests in the same change, no new pylint messages, CI green before a task is called done.
- New modules are added to `tests/test_imports.py`. Those that import `warp` go in a `try` block, as `uv_seams` does.
- Each phase is its own branch from `main` and its own pull request into `main`. There is no `dev` branch, whatever
  `BRANCHING_STRATEGY.md` says.

**Where tests run.** CI and agent workspaces have no GPU and no Usdviewq. Steps marked **[Ben's machine]** need the
full USD build, and the RTX 4060 where they say so. Warp tests use `device='cpu'` with grids of 32³ or smaller.

```bash
QT_QPA_PLATFORM=offscreen python -m pytest tests/ -m "not network"   # "the suite" below
pylint src/deda --rcfile=.pylintrc --fail-under=8.5
```

## Review Focus

Inputs the spec implies that are most likely to bite. Each has a test in the task named.

1. **A stage in centimetres with Y up** (most DCC exports): the box, smoke and gravity must land in the right place at
   the right size. Task 9.
2. **Closing the viewer or opening another stage mid-simulation:** no crash, no leaked GPU memory, no orphan session
   prims. Tasks 11 and 12.
3. **A collider that is not a closed mesh**, such as a single-sided wall: it blocks smoke instead of filling half the
   grid. Task 17.
4. **The disk fills up or the folder is read-only while saving:** an error message, an intact previous cache, and
   frames still in memory. Task 18.
5. **A stage time range that does not start at 1**, or runs at 30 fps: simulated frames line up with the playbar and
   with animated colliders. Task 11.

## Phases and branches

| Phase | Branch | Tasks | Result |
|-------|--------|-------|--------|
| 0 | `spike/gpu-sim-viewport` (never merged) | 1 | Answers to the three GPU questions |
| 1 | `feature/viewer-plugins` | 2-4 | The viewer accepts plugins |
| 2a | `feature/gpu-sim-smoke` | 5-12 | Live smoke in the viewport |
| 2b | `feature/gpu-sim-grid-editing` | 13-15 | Handles, drafts, slice, undo |
| 3a | `feature/gpu-sim-fire` | 16-19 | Fire, meshes, saved caches |
| 3b | `feature/gpu-sim-lighting` | 20-21 | Shared lighting |
| 4 | `feature/gpu-sim-export` | 22-23 | Flipbooks, command line, docs |

---

## Phase 0: spike

### Task 1: Prove the viewport and Warp can share a frame

**Files:**
- Create: `spikes/gpu_sim_viewport.py` (throwaway, no tests, only on the spike branch)
- Modify, on the design branch: `docs/GPU_SIM_DESIGN.md` section 10 with the results

- [ ] **Step 1: Write the script.** It builds a `UsdViewWidget` with a cube at the origin, and replaces
  `_StageView.DrawAxis` with a function that, on each paint:
  1. blits depth from the bound multisampled framebuffer to a single-sample one, and reads it to numpy;
  2. registers a pixel buffer with `wp.RegisteredGLBuffer(..., fallback_to_copy=False)`, catching `RuntimeError`;
  3. raymarches a fixed 128³ sphere of density overlapping the cube, stopping at that depth, and blends it on top.

  It then times 100 steps of a stand-in for the solver at 128³ and 256³: one semi-Lagrangian advection of 6 floats
  per cell, plus 40 iterations of `warp.optim.linear.cg` on a matrix-free 7-point Laplacian.
- [ ] **Step 2: Make it print one JSON object** with keys `depth_min`, `depth_max`, `depth_blit_ok`, `gl_interop_ok`,
  `gl_renderer`, `cuda_device`, `ms_raymarch_128`, `ms_step_128`, `ms_step_256`, `ms_pressure_256`, `peak_gpu_gb`,
  and save `spike.png`.
- [ ] **Step 3: [Ben's machine, RTX 4060]** Run `python spikes/gpu_sim_viewport.py`.
  Expected: `depth_blit_ok: true`, `depth_min` below 1.0, and a picture where the cube hides part of the sphere.
- [ ] **Step 4: Record the results and apply this table.** Commit the document change to the design branch.

| Result | Change to this plan |
|--------|---------------------|
| Depth blit fails | Task 10 renders depth from the stage's meshes in Warp (`wp.mesh_query_ray`) instead of reading OpenGL |
| Interop fails | Task 10 copies through numpy with `glReadPixels` and `glTexSubImage2D`; the interface stays the same |
| `ms_pressure_256` is over 100, or `cg_relative_residual_256` is over 0.01 | Add a multigrid preconditioner task after Task 7 |
| `ms_step_256` is over 500 | The presets default to 128 cells on the longest side, not 192 |

**Stop here and review the results with Ben before Phase 2a.** Phase 1 does not depend on them.

---

## Phase 1: viewer plugin hook

### Task 2: `ViewerPlugin`

**Files:**
- Modify: `src/deda/core/_plugin.py`
- Test: `tests/test_plugin_base.py`

**Interfaces:**
- Produces: `class ViewerPlugin(Plugin)` with `load(self) -> bool`, `attach(self, context: ViewerContext) -> None`,
  `detach(self) -> None`
- Produces: `attach_viewer_plugins(context) -> list[ViewerPlugin]`, `detach_viewer_plugins(plugins) -> None`

- [ ] **Step 1: Write the failing tests**

```python
class TestViewerPlugin:
    def test_load_is_a_no_op_so_the_main_app_can_call_it(self):
        assert ViewerPlugin('x').load() is True

    def test_attach_must_be_overridden(self):
        with pytest.raises(NotImplementedError):
            ViewerPlugin('x').attach(object())

    def test_attach_skips_a_plugin_that_raises(self, registry, caplog):
        # registry holds Broken (attach raises RuntimeError), Good, and a plain Tool
        assert [p.name for p in attach_viewer_plugins(context)] == ['Good']
        assert 'Broken' in caplog.text

    def test_detach_continues_after_an_error(self): ...  # both plugins' detach is called, first one raises
```

- [ ] **Step 2: Run them.** `python -m pytest tests/test_plugin_base.py -k ViewerPlugin -v`. Expected: ImportError.
- [ ] **Step 3: Implement.** Add all three names to `__all__`. `load()` also sets `_loaded`. Log failures the way
  `deda.app._app.run` does.
- [ ] **Step 4: Run them again.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: add ViewerPlugin type`

### Task 3: `ViewerContext`

**Files:**
- Create: `src/deda/core/viewer/_context.py` (must import without `pxr.Usdviewq`)
- Test: `tests/test_viewer_context.py`

**Interfaces:**
- Produces, as frozen dataclasses:
  - `SceneView(view: Gf.Matrix4d, projection: Gf.Matrix4d, viewport: tuple[int, int, int, int], framebuffer: int)`
  - `PointerEvent(kind: Literal['press', 'move', 'release'], x: float, y: float, button: str, modifiers: frozenset[str])`,
    with modifiers from `'shift'`, `'ctrl'`, `'alt'`, `'meta'`
- Produces: `class ViewportHooks` with `add_renderer(cb)`, `add_pointer_handler(cb)`, `draw(view: SceneView)`,
  `dispatch(event: PointerEvent) -> bool`, and signal `rendererFailed(str)`
- Produces: `class ViewerContext(QtCore.QObject)`, built as `ViewerContext(window, hooks)`, with the members in spec
  section 4. Signals: `stageChanged(object)`, `frameChanged(int)`, `modeChanged(str)`. `add_dock` returns the
  `QDockWidget`; `camera_ray(x, y) -> Gf.Ray`.

- [ ] **Step 1: Write the failing tests** with a fake window object

```python
def test_failing_renderer_is_dropped_and_reported():
    # first callback raises ValueError('boom'), second records calls; draw() twice
    assert second_calls == 2 and first_calls == 1 and messages == ['boom']

def test_alt_and_meta_events_are_never_offered(): ...           # dispatch returns False, handler not called

def test_claiming_a_press_captures_moves_until_release():
    # handler A returns True on press; B is registered second and must see nothing until A gets the release
    assert a_kinds == ['press', 'move', 'release'] and b_kinds == []

def test_hover_moves_reach_every_handler_when_nothing_is_captured(): ...

def test_show_frame_moves_the_playbar_without_frame_changed(qapp): ...  # uses a real Playbar

def test_content_root_is_none_without_an_open_entity(): ...

def test_add_dock_adds_a_toggle_to_the_plugins_menu(qapp): ...  # menu text 'Plugins', created on first use
```

- [ ] **Step 2: Run them.** `python -m pytest tests/test_viewer_context.py -v`. Expected: ModuleNotFoundError.
- [ ] **Step 3: Implement.** `camera_ray` uses `Gf.Frustum.ComputePickRay` with coordinates from -1 to 1, Y up.
- [ ] **Step 4: Run them again.** Expected: PASS.
- [ ] **Step 5: Commit** `feat: add ViewerContext for viewer plugins`

### Task 4: Connect the hook to the viewer

**Files:**
- Modify: `src/deda/core/viewer/__main__.py`, `_window.py`, `_usd_viewer.py`
- Test: `tests/test_viewer_window.py`, `tests/test_viewer_usd_widget.py`, `tests/test_viewer_main.py`

**Interfaces:**
- Consumes: Tasks 2 and 3
- Produces: `MainWindow.context: ViewerContext`, `MainWindow.attach_plugins() -> None`, `_StageView.hooks: ViewportHooks`

- [ ] **Step 1: Write the failing tests**

```python
def test_opening_a_stage_emits_stage_changed(window, stage_file): ...
def test_attach_plugins_docks_a_test_plugin(window, registered_plugin): ...
def test_close_detaches_before_the_renderer_closes(window, monkeypatch):
    assert order == ['detach', 'closeRenderer']
def test_draw_axis_calls_renderers_even_when_the_axis_is_off(view): ...
def test_annotation_mode_wins_over_pointer_handlers(view): ...
def test_claimed_press_does_not_reach_usdview(view, monkeypatch): ...
```

- [ ] **Step 2: Implement.**
  - `viewer()` calls `deda.core.initialize()` before creating the window, and `attach_plugins()` after `show()`.
  - `DrawAxis` builds a `SceneView` from `resolveCamera()[0].frustum`, `GL_VIEWPORT` and `defaultFramebufferObject()`,
    and calls `hooks.draw`. It saves and restores the program, bound textures, framebuffers, active texture, blend,
    depth test and depth mask.
  - Pointer coordinates are logical pixels.
- [ ] **Step 3: [Ben's machine]** Run
  `python -m pytest tests/test_viewer_window.py tests/test_viewer_usd_widget.py tests/test_viewer_main.py -v`.
  Expected: PASS, including every test that existed before.
- [ ] **Step 4: [Ben's machine]** Time the start: run `python -X importtime -m deda.core.viewer` on this branch and on
  `main`, and note both totals in the pull request. If the difference is over 1 second, make the viewer import only
  packages that define a module-level `VIEWER_PLUGIN = True`, in this task.
- [ ] **Step 5: Run the suite and pylint, commit** `feat: load viewer plugins in the viewer`, open the pull request.

---

## Phase 2a: smoke

### Task 5: Dependency, package and backend

**Files:**
- Create: `src/deda/core/gpu_sim/__init__.py`, `src/deda/core/gpu_sim/_backend.py`
- Modify: `pyproject.toml`, `uv.lock` (run `uv lock`), `.github/workflows/tests.yml`, `tests/test_imports.py`
- Test: `tests/test_gpu_sim_backend.py`

**Interfaces:**
- Produces: `@dataclass(frozen=True) BackendStatus(available: bool, device: str | None, name: str, total_bytes: int,
  free_bytes: int, message: str)`
- Produces: `status(allow_cpu: bool = False) -> BackendStatus`, `require(allow_cpu: bool = False) -> ModuleType`,
  `class BackendUnavailable(RuntimeError)`

- [ ] **Step 1: Write the failing tests**

```python
def test_missing_warp_names_the_install_command(monkeypatch):
    monkeypatch.setitem(sys.modules, 'warp', None)
    result = status()
    assert not result.available and 'pip install "dedaverse[sim]"' in result.message

def test_no_cuda_device_is_unavailable_unless_cpu_is_allowed(): ...   # patches wp.get_cuda_devices to []
def test_require_raises_with_the_status_message(): ...
def test_importing_the_package_does_not_import_warp():
    # subprocess: import deda.core.gpu_sim; assert 'warp' not in sys.modules
```

- [ ] **Step 2: Implement.** Device memory comes from `device.total_memory` and `device.free_memory`.
- [ ] **Step 3: CI.** Install `warp-lang>=1.20` in the step that installs CPU PyTorch, after pylint. Add a `gpu`
  marker to `pyproject.toml`, and skip those tests in `conftest.py` when there is no CUDA device.
- [ ] **Step 4: Run the suite; commit** `feat: add sim extra and Warp backend check`

### Task 6: Grid arithmetic

**Files:**
- Create: `src/deda/core/gpu_sim/_grid.py` (standard library only)
- Test: `tests/test_gpu_sim_grid.py`

**Interfaces** (lengths in stage units, tuples in stage X, Y, Z order; `up` is the up axis index, 1 or 2):

```python
Vec3 = tuple[float, float, float]
BYTES_PER_CELL = 92          # 23 floats, spec section 6
MEMORY_HEADROOM = 0.85       # share of free memory a grid may use

@dataclass(frozen=True)
class Grid:
    center: Vec3
    size: Vec3               # always a multiple of 8 voxels per axis
    voxel_size: float
    keep: Literal['voxel', 'cells'] = 'voxel'
    sides: tuple[str, ...]   # -X +X -Y +Y -Z +Z, each 'open', 'wall' or 'ground'
    # properties: cells, cell_count, minimum, maximum, estimated_bytes

def make_grid(center: Vec3, size: Vec3, voxel_size: float, up: int) -> Grid
def set_size(grid: Grid, size: Vec3, up: int) -> Grid
def set_voxel_size(grid: Grid, voxel_size: float, up: int) -> Grid
def drag_face(grid: Grid, axis: int, sign: int, distance: float, both: bool = False) -> Grid
def suggest_voxel_size(grid: Grid, free_bytes: int) -> float
def fit(bounds: list[tuple[Vec3, Vec3]], emitters: list[tuple[Vec3, Vec3]], voxel_size: float, up: int) -> Grid
```

- [ ] **Step 1: Write the failing tests**

```python
def test_size_rounds_up_to_eight_cells_and_the_bottom_stays_put():
    g = make_grid(center=(0, 3, 0), size=(4, 6, 4), voxel_size=0.02, up=1)
    assert g.cells == (200, 304, 200)
    assert g.size == pytest.approx((4, 6.08, 4))
    assert g.center == pytest.approx((0, 3.04, 0)) and g.minimum[1] == pytest.approx(0)

def test_exact_multiples_do_not_gain_cells_from_float_error():
    assert make_grid((0, 3.04, 0), (4, 6.08, 4), 0.02, 1).cells == (200, 304, 200)

def test_memory_estimate():
    assert make_grid((0, 3, 0), (4, 6, 4), 0.02, 1).estimated_bytes == 1_118_720_000

def test_tiny_grid_has_at_least_eight_cells():
    assert make_grid((0, 0, 0), (0.05, 0.05, 0.05), 0.02, 1).cells == (8, 8, 8)

def test_keep_cells_scales_the_voxel_instead():
    g = replace(make_grid((0, 3, 0), (4, 6, 4), 0.02, 1), keep='cells')
    h = set_size(g, (8, 6.08, 4), up=1)
    assert h.cells == g.cells and h.voxel_size == pytest.approx(0.04) and h.size == pytest.approx((8, 12.16, 8))

def test_drag_face_leaves_the_opposite_side():
    g = make_grid((0, 3, 0), (4, 6, 4), 0.02, 1)
    h = drag_face(g, axis=0, sign=1, distance=1.0)
    assert h.minimum == pytest.approx(g.minimum) and h.size[0] == pytest.approx(5.12)

def test_suggested_voxel_size_is_the_finest_that_fits():
    g = make_grid((0, 3, 0), (4, 6, 4), 0.02, 1)
    assert suggest_voxel_size(g, 1_000_000_000) == pytest.approx(0.023)
    assert suggest_voxel_size(g, 6_200_000_000) == pytest.approx(0.02)

@pytest.mark.parametrize('bad', [0, -1, float('nan'), float('inf')])
def test_bad_voxel_sizes_raise(bad): ...                          # ValueError
def test_default_sides_ground_the_bottom_for_either_up_axis(): ...
def test_fit_clips_a_huge_ground_plane(): ...  # 0.5 emitter on a 1000-wide plane gives a box under 10 wide
```

- [ ] **Step 2: Implement.** Cells per axis: `max(8, ceil(size / voxel / 8 - 1e-6) * 8)`. The suggestion counts up in
  steps of the second significant digit. In keep-cells mode the axis whose size changed sets the scale. `fit` adds 25%
  on each side and makes the height at least 3 times the emitters' largest width; colliders are clipped to 4 times the
  emitters' bounds.
- [ ] **Step 3: Run the tests; commit** `feat: add simulation grid arithmetic`

### Task 7: Smoke solver

**Files:**
- Create: `src/deda/core/gpu_sim/_settings.py`, `src/deda/core/gpu_sim/_solver.py`
- Test: `tests/test_gpu_sim_solver.py`

**Interfaces:**
- Consumes: `Grid`
- Produces in `_settings.py`, as frozen dataclasses: `Emitter(shape: Literal['box', 'sphere', 'mesh'], center, size,
  prim_path: str | None, density: float = 1.0, temperature: float = 1.0, fuel: float = 0.0, velocity)`,
  `SolverSettings(buoyancy=1.0, wind=(0, 0, 0), vorticity=0.3, turbulence=0.2, cooling=0.5, dissipation=0.1, cfl=4.0,
  max_substeps=8, pressure_tolerance=1e-4, seed=0)`, and
  `LookSettings(density_scale=9.0, light_direction, light_color, ambient, shadows=True)`
- Produces: `class SmokeSolver(cells: tuple[int, int, int], voxel: float, origin: Vec3, sides, settings, device: str)`
  with `step(dt: float, emitters: Sequence[Emitter]) -> StepInfo`, `reset()`, `release()`, and arrays `density`,
  `temperature` (`wp.array3d(dtype=float)`, indexed x, y, z) and face velocities `u`, `v`, `w`
- Produces: `StepInfo(substeps: int, max_speed: float, residual: float)`

- [ ] **Step 1: Write the failing tests** (32³, `device='cpu'`)

```python
def test_projection_removes_divergence(solver):
    # random face velocities, seed 0; rms over cells that are not solid
    before = rms_divergence(solver); solver._project()
    assert rms_divergence(solver) < 1e-3 * before

def test_uniform_flow_carries_smoke_without_losing_it(solver):
    # blob clear of the walls, constant velocity, 10 steps, dissipation 0
    assert total_after == pytest.approx(total_before, rel=0.01)

def test_advection_makes_no_new_extremes(): ...          # 0 <= density <= initial maximum
def test_hot_gas_rises(): ...                            # density-weighted mean z increases over 10 steps
def test_nothing_crosses_a_ground_side(): ...            # normal velocity on that side is exactly 0
def test_same_seed_repeats(): ...                        # two runs agree within 1e-5
def test_substeps_follow_speed_and_stop_at_the_limit(): ...
def test_nan_raises_simulation_error_instead_of_spreading(): ...
```

- [ ] **Step 2: Implement.** Use a staggered grid, so divergence and gradient match and no checkerboard can appear.
  Pressure uses `warp.optim.linear.cg` with a matrix-free `LinearOperator`, a diagonal preconditioner and
  `pressure_tolerance`. Advection is MacCormack, clamped to the eight cells around the backtraced point. MacCormack is
  not exactly conservative, which is why the smoke total has a 1% tolerance.
- [ ] **Step 3: Run the tests.** Expected: PASS in under 60 seconds.
- [ ] **Step 4: Commit** `feat: add smoke solver`

### Task 8: Volume renderer

**Files:**
- Create: `src/deda/core/gpu_sim/_raymarch.py`
- Test: `tests/test_gpu_sim_raymarch.py`

**Interfaces:**
- Consumes: `SmokeSolver.density`, `LookSettings`
- Produces: `@dataclass(frozen=True) Volume(density, temperature, origin: Vec3, voxel: float)`
- Produces: `render(volume: Volume, view: np.ndarray, projection: np.ndarray, width: int, height: int,
  look: LookSettings, depth: wp.array2d | None = None, step_scale: float = 1.0) -> wp.array2d`. Matrices are 4x4,
  row-vector as in `Gf`, in solver space. Depth is OpenGL window depth from 0 to 1. The result is premultiplied RGBA
  `vec4`, bottom row first.

- [ ] **Step 1: Write the failing tests**

```python
def test_empty_volume_is_fully_transparent(): ...                       # every value is exactly 0
def test_uniform_volume_matches_absorption():
    # orthographic ray through 1 m of density 0.2, density_scale 5
    assert alpha == pytest.approx(1 - math.exp(-1.0), abs=0.01)
def test_nearer_depth_hides_smoke_and_middle_depth_hides_half(): ...
def test_alpha_does_not_depend_on_step_size(): ...                      # step_scale 1 and 2 agree within 0.02
def test_camera_inside_the_volume(): ...                                # finite values, alpha > 0
def test_light_side_is_brighter(): ...
```

- [ ] **Step 2: Implement.** Extinction is `density * density_scale` per metre. The shadow march runs on a grid at
  half resolution per axis, recomputed only when density or the light changes. Offset each ray's start by a hash of
  its pixel, to hide banding.
- [ ] **Step 3: Run the tests; commit** `feat: add volume renderer`

### Task 9: Stage units and the domain prim

**Files:**
- Create: `src/deda/core/gpu_sim/_usd.py`
- Test: `tests/test_gpu_sim_usd.py`

**Interfaces:**
- Consumes: `Grid`, `Emitter`
- Produces: `solver_to_stage(stage) -> Gf.Matrix4d`, `solver_grid(grid: Grid, stage) -> tuple[cells, voxel_m, origin_m, sides]`
- Produces: `DOMAIN_PATH = '/dedaverse_sim/domain'`, `write_domain(stage, grid: Grid) -> Usd.Prim`,
  `read_domain(prim) -> Grid`, `remove_session_prims(stage) -> None`

- [ ] **Step 1: Write the failing tests**

```python
def test_centimetre_y_up_stage():
    m = solver_to_stage(stage(meters_per_unit=0.01, up='Y'))
    assert m.Transform(Gf.Vec3d(1, 2, 3)) == pytest.approx((100, 300, -200))

def test_grid_axes_are_reordered_for_y_up():
    # 200 x 304 x 200 cells with Y up becomes 200 x 200 x 304 with Z up; 'ground' ends up on -Z
def test_metre_z_up_stage_is_unchanged(): ...
def test_domain_goes_in_the_session_layer_only():
    before = stage.GetRootLayer().ExportToString()
    write_domain(stage, grid)
    assert stage.GetRootLayer().ExportToString() == before
    assert stage.GetEditTarget().GetLayer() == original_target
def test_domain_round_trips(): ...
def test_domain_bounds_are_included_in_the_stage_bounds(): ...   # UsdGeom.BBoxCache over the default purpose
def test_remove_leaves_an_empty_session_layer(): ...
```

- [ ] **Step 2: Implement.** The domain is a `UsdVol.Volume` with an extent and no fields. Settings are
  `dedaverse:sim:*` attributes.
- [ ] **Step 3: Run the tests; commit** `feat: map the simulation grid onto the USD stage`

### Task 10: Compositing in the viewport

**Files:**
- Create: `src/deda/plugins/gpu_sim/__init__.py` (empty for now), `src/deda/plugins/gpu_sim/_composite.py`
- Test: `tests/test_gpu_sim_composite.py`

**Interfaces:**
- Consumes: `SceneView`, `render`
- Produces: `class Compositor(gl=None)` with `read_depth(view: SceneView) -> wp.array2d`,
  `draw(image: wp.array2d, view: SceneView) -> None`, `release() -> None`
- Produces: `draw_lines(view: SceneView, segments, color, dashed: bool = False, depth_test: bool = True) -> None`

- [ ] **Step 1: Write the failing tests** against a fake `gl` object that records calls

```python
def test_buffers_are_rebuilt_only_when_the_viewport_size_changes(): ...
def test_drawing_blends_premultiplied(): ...        # glBlendFunc(GL_ONE, GL_ONE_MINUS_SRC_ALPHA)
def test_the_original_framebuffer_is_bound_again(): ...
def test_release_deletes_everything_once(): ...     # calling it twice is safe
def test_image_smaller_than_the_viewport_is_stretched(): ...
```

- [ ] **Step 2: Implement** by the route Task 1 proved. Use the default framebuffer id from `SceneView`, never 0.
- [ ] **Step 3: [Ben's machine, RTX 4060]** Add a `gpu` test that draws an opaque test image behind a cube and reads
  back one pixel on the cube and one beside it. Expected: cube colour, then image colour.
- [ ] **Step 4: Commit** `feat: composite simulated volumes into the viewport`

### Task 11: Controller

**Files:**
- Create: `src/deda/plugins/gpu_sim/_controller.py`
- Test: `tests/test_gpu_sim_controller.py`

**Interfaces:**
- Consumes: Tasks 3 and 5 to 10
- Produces: `class SimController(QtCore.QObject)`, built as
  `SimController(context, solver_factory, renderer, compositor, frame_store)`
  - properties `state: Literal['idle', 'running', 'paused', 'error']`, `grid`, `emitters`, `settings`, `look`,
    `cached_range: tuple[int, int] | None`, `has_unsaved_frames: bool`
  - methods `simulate()`, `pause()`, `reset()`, `set_grid(grid)`, `set_settings(settings)`, `set_look(look)`, `close()`
  - signals `stateChanged(str)`, `cacheChanged()`, `gridChanged()`, `failed(str)`
- Produces: `class FrameStore(limit_bytes: int, directory: Path | None)` with `put(frame, arrays: dict[str, np.ndarray])`,
  `get(frame) -> dict | None`, `clear()`. Past the limit, the oldest frames move to a temporary folder.

- [ ] **Step 1: Write the failing tests** with a fake solver and `ViewerContext`

```python
def test_changing_the_domain_refreshes_the_viewport_bounds(): ...  # context.refresh_bounds(), once per change
def test_repeated_frames_and_frames_from_another_stage_are_ignored(): ...
def test_frames_start_at_the_stage_start_and_use_its_rate():
    # stage 1001-1100 at 30 fps
    assert first_cached == 1001 and solver.dts[0] == pytest.approx(1 / 30)
def test_simulating_moves_the_playbar_without_seeking(): ...
def test_pause_then_simulate_continues_from_the_last_frame(): ...
def test_playback_never_steps_the_solver(): ...
def test_frame_outside_the_cache_draws_nothing(): ...
def test_changing_look_keeps_frames_and_redraws(): ...
def test_too_little_memory_fails_before_allocating(): ...   # the message includes the suggested voxel size
def test_new_stage_while_running_stops_and_releases(): ...  # solver.released, session prims removed
def test_solver_error_keeps_earlier_frames(): ...
def test_close_twice_is_safe(): ...
def test_store_spills_and_reads_back_exactly(tmp_path): ...
```

- [ ] **Step 2: Implement.** A zero-interval `QTimer` runs one frame per tick. Render at half resolution while running
  or while the view matrix is changing, then at full resolution 150 ms after the last change. The default store limit
  is a quarter of system RAM, from `psutil`.
- [ ] **Step 3: Run the tests; commit** `feat: add simulation controller`

### Task 12: Panel and plugin

**Files:**
- Create: `src/deda/plugins/gpu_sim/_panel.py`, `src/deda/plugins/gpu_sim/_grid_panel.py`
- Modify: `src/deda/plugins/gpu_sim/__init__.py`, `tests/test_imports.py`
- Test: `tests/test_gpu_sim_panel.py`, `tests/test_gpu_sim_plugin.py`

**Interfaces:**
- Consumes: `SimController`, `ViewerPlugin`, `BackendStatus`
- Produces: `class SimPanel(QtWidgets.QWidget)`, `class GridSection(QtWidgets.QWidget)` with signal
  `gridEdited(object)` and `set_grid(grid, free_bytes)`, `class GpuSimPlugin(deda.core.ViewerPlugin)`

- [ ] **Step 1: Write the failing tests**

```python
def test_without_warp_the_panel_shows_the_install_command_and_disables_simulate(): ...
def test_typing_a_size_shows_the_rounded_size(): ...                 # Y 6 becomes 6.08
def test_bad_text_returns_to_the_last_good_value(): ...              # '', 'abc', '0', '-1'
def test_too_much_memory_disables_simulate_and_offers_a_voxel_size(): ...  # button text 'Use 0.023'
def test_grid_is_read_only_while_running(): ...
def test_2d_and_compare_modes_disable_the_panel(): ...
def test_unsaved_frames_ask_before_another_stage_opens(): ...
def test_detach_stops_the_simulation_and_removes_session_prims(): ...
def test_plugin_package_imports_with_warp_missing(): ...             # sys.modules['warp'] = None, initialize_plugins()
```

- [ ] **Step 2: Implement** the layout in the spec's mockup, using the UV editor's palette. Phase 2a includes Center,
  Size, Voxel size with Coarser and Finer (1.25x), Resizing, Sides, Cells, Memory, the box outline, and box and sphere
  emitters. Leave out controls that do nothing yet: Edit in viewport, Fit to objects, Voxels, Slice, Colliders, Fire,
  Save cache and Export. The first preset is `Smoke column`, with 192 cells
  on the longest side unless Task 1 changed that.
- [ ] **Step 3: Add the stage-change question.** `ViewerContext` gets `add_close_guard(callback: Callable[[], bool])`,
  which `_open_path` and `closeEvent` ask first; False cancels. Test it in `tests/test_viewer_context.py`.
- [ ] **Step 4: [Ben's machine, RTX 4060]** Open a stage, simulate at 128³, orbit, scrub, then close mid-simulation.
  Expected: smoke passes both in front of and behind geometry, and no error in the console. Note the frame time.
- [ ] **Step 5: Run the suite and pylint, commit** `feat: add simulation panel to the viewer`, open the pull request.

---

## Phase 2b: grid editing

### Task 13: Drafts and undo

**Files:**
- Modify: `_controller.py`, `_grid_panel.py`
- Test: `tests/test_gpu_sim_controller.py`, `tests/test_gpu_sim_panel.py`

**Interfaces:**
- Produces on `SimController`: `draft: Grid | None`, `apply_draft()`, `revert_draft()`, `undo_stack: QtGui.QUndoStack`,
  signal `draftChanged()`

- [ ] **Step 1: Write the failing tests**

```python
def test_edit_without_frames_applies_at_once(): ...
def test_edit_with_frames_becomes_a_draft_and_keeps_them(): ...
def test_simulate_is_refused_while_there_is_a_draft(): ...
def test_apply_clears_frames_and_uses_the_draft(): ...
def test_apply_asks_first_when_frames_are_unsaved(): ...
def test_editing_back_to_the_simulated_grid_drops_the_draft(): ...
def test_one_drag_is_one_undo_step(): ...                      # 20 updates with one drag id merge
def test_undo_after_apply_restores_the_grid_but_not_frames(): ...
```

- [ ] **Step 2: Implement.** Merge drag updates with `QUndoCommand.mergeWith`. Add the warning box with **Revert** and
  **Apply and reset**.
- [ ] **Step 3: Run the tests; commit** `feat: hold grid changes as a draft while frames are cached`

### Task 14: Viewport handles

**Files:**
- Create: `src/deda/plugins/gpu_sim/_grid_tool.py`
- Test: `tests/test_gpu_sim_grid_tool.py`

**Interfaces:**
- Consumes: `PointerEvent`, `ViewerContext.camera_ray`, `drag_face`
- Produces: `hit_test(grid: Grid, ray: Gf.Ray, handle_radius: Callable[[Vec3], float]) -> Handle | None`,
  `Handle(kind: Literal['face', 'arrow', 'center'], axis: int, sign: int)`,
  `drag(grid: Grid, handle: Handle, start: Gf.Ray, now: Gf.Ray, both: bool, snap: bool) -> Grid`,
  `class GridTool` with `active: bool`, `on_pointer(event) -> bool`, `cancel()`

- [ ] **Step 1: Write the failing tests** with made-up rays

```python
def test_ray_at_a_face_handle_hits_it(): ...
def test_nearest_handle_wins(): ...
def test_dragging_plus_x_by_one_unit(): ...                    # minimum unchanged, size grows by 1, rounded up
def test_shift_moves_both_sides(): ...
def test_ctrl_snaps_the_center_to_whole_voxels(): ...
def test_ray_parallel_to_the_drag_axis_changes_nothing(): ...  # no jump, no division by zero
def test_escape_restores_the_grid_from_before_the_drag(): ...
def test_inactive_tool_claims_nothing(): ...
def test_a_face_cannot_be_dragged_through_the_opposite_one(): ...  # stops at 8 cells
```

- [ ] **Step 2: Implement.** Face and arrow drags use the closest point between the axis line and the ray. The center
  moves on the view plane. Draw the simulated box solid and the draft dashed. Handles ignore depth and stay the same
  size on screen. Show the size and cell count beside the cursor.
- [ ] **Step 3: [Ben's machine]** Try each handle, Alt-orbit during editing, and annotation mode.
- [ ] **Step 4: Commit** `feat: add viewport handles for the simulation grid`

### Task 15: Fit to objects, voxels and slice

**Files:**
- Modify: `_grid_tool.py`, `_grid_panel.py`, `src/deda/core/gpu_sim/_raymarch.py`, `src/deda/core/gpu_sim/_usd.py`
- Test: `tests/test_gpu_sim_grid_tool.py`, `tests/test_gpu_sim_raymarch.py`, `tests/test_gpu_sim_usd.py`

**Interfaces:**
- Produces: `slice_image(field: wp.array3d, axis: int, position: float, low: float, high: float) -> np.ndarray`
  (uint8 RGBA), `prim_bounds(stage, paths, first: float, last: float) -> list[tuple[Vec3, Vec3]]`,
  `voxel_lines(grid: Grid, pixels_per_voxel: float) -> list[Segment]`

- [ ] **Step 1: Write the failing tests**

```python
def test_slice_picks_the_right_plane(): ...              # field = x index; slice at 0.5 is constant
def test_slice_position_is_clamped(): ...                # 0.0 and 1.0 are valid planes
def test_moving_prim_bounds_cover_the_whole_range(): ...
def test_voxel_lines_thin_out(): ...                     # at 2 px per voxel, every 8th line; never over 2000 lines
```

- [ ] **Step 2: Implement** both, plus the thin-object and emitter-outside warnings from the spec. Fields for the
  slice: density, temperature, speed.
- [ ] **Step 3: Run the suite and pylint, commit** `feat: add grid fitting, voxel display and slice`, open the pull
  request.

---

## Phase 3a: fire, meshes and cache

### Task 16: Combustion

**Files:**
- Modify: `_settings.py`, `_solver.py`, `_raymarch.py`, `_panel.py`
- Test: `tests/test_gpu_sim_solver.py`, `tests/test_gpu_sim_raymarch.py`

**Interfaces:**
- Produces: `FireSettings(burn_rate=2.0, ignition=0.3, heat=3.0, soot=0.5, expansion=0.2)` as `SolverSettings.fire`,
  `SmokeSolver.fuel`, and `LookSettings.fire_intensity`, `fire_color_low`, `fire_color_high`

- [ ] **Step 1: Write the failing tests**

```python
def test_cold_fuel_does_not_burn(): ...
def test_burning_uses_fuel_and_adds_heat_and_soot(): ...
def test_fuel_never_goes_negative(): ...                 # burn_rate 1000
def test_expansion_pushes_gas_outwards(): ...            # positive net flux around a burning cell
def test_no_fuel_matches_the_smoke_only_result(): ...    # identical arrays
def test_fire_is_visible_without_smoke(): ...            # RGB > 0 with density 0
```

- [ ] **Step 2: Implement;** expansion adds a source term to the pressure solve. Add the Fire section and a `Campfire`
  preset.
- [ ] **Step 3: Run the tests; commit** `feat: add combustion`

### Task 17: Mesh emitters and colliders

**Files:**
- Create: `src/deda/core/gpu_sim/_mesh.py`
- Modify: `_usd.py`, `_solver.py`, `_controller.py`, `_panel.py`
- Test: `tests/test_gpu_sim_mesh.py`, `tests/test_gpu_sim_usd.py`, `tests/test_gpu_sim_solver.py`

**Interfaces:**
- Produces: `TriangleMesh(points: np.ndarray, triangles: np.ndarray, closed: bool)`,
  `read_mesh(stage, path: str, time: float) -> TriangleMesh` (solver space),
  `Collider(prim_path: str, thickness_voxels: float = 1.5)`,
  `distance_field(meshes, cells, voxel, origin, device) -> tuple[wp.array3d, wp.array3d]` (signed distance in metres,
  velocity), and `SmokeSolver.set_colliders(distance, velocity)`

- [ ] **Step 1: Write the failing tests**

```python
def test_distance_to_a_unit_cube(): ...                       # centre -0.5, one unit away +1.0
def test_open_wall_becomes_a_thin_solid_not_half_the_grid():
    # single quad across the grid: under 15% of cells are solid, and smoke does not cross it
def test_closed_detection(): ...                              # cube True, cube missing a face False
def test_quads_ngons_and_left_handed_meshes_triangulate(): ...
def test_smoke_never_enters_a_collider(): ...                 # density inside is exactly 0 after 20 steps
def test_moving_collider_pushes_gas(): ...
def test_transform_and_points_animation_are_sampled(): ...
def test_empty_or_deleted_mesh_is_reported_not_raised(): ...
```

- [ ] **Step 2: Implement** with `wp.mesh_query_point_sign_winding_number` on meshes built with
  `support_winding_number=True`. Open meshes use unsigned distance minus thickness. Rebuild only when points or
  transform changed since the last frame. **+ selected** opens a mesh picker.
- [ ] **Step 3: Run the tests; commit** `feat: add mesh emitters and colliders`

### Task 18: NanoVDB cache

**Files:**
- Create: `src/deda/core/gpu_sim/_cache.py`, `src/deda/core/gpu_sim/_manifest.py` (no `warp`, so `_usd.py` can use it)
- Test: `tests/test_gpu_sim_cache.py`

**Interfaces:**
- Produces in `_manifest.py`: `Manifest(version=1, name, cells, voxel, origin, first, last, fps, fields, settings,
  warp_version)` with `save(folder)` and `load(folder)`, and `class CacheError(RuntimeError)`
- Produces in `_cache.py`: `write_field(path: Path, array: wp.array3d, voxel: float, origin: Vec3) -> int` (bytes written),
  `read_field(path: Path, cells, device) -> wp.array3d`, and `class CacheWriter(folder: Path)` with
  `submit(frame, arrays)`, `finish(manifest)` and `error: str | None`

- [ ] **Step 1: Write the failing tests**

```python
def test_field_round_trips_exactly(tmp_path): ...
def test_empty_field_round_trips(tmp_path): ...
def test_only_occupied_tiles_are_stored(tmp_path): ...     # voxel count is 512 per occupied tile
def test_names_are_zero_padded_to_four_digits(): ...       # density.0001.nvdb, density.12345.nvdb
def test_failed_write_keeps_the_previous_cache(tmp_path):
    # os.replace raises OSError(ENOSPC) on frame 3: the old manifest and frames load, and error is set
def test_read_only_folder_reports_an_error(tmp_path): ...
def test_missing_frame_is_none_not_an_error(tmp_path): ...
def test_newer_manifest_version_is_refused(tmp_path): ...
def test_manifest_is_written_last(tmp_path): ...
```

- [ ] **Step 2: Implement.** Tiles come from `wp.Volume.allocate_by_tiles` with `bg_value=0.0`, saved with
  `codec='zip'`. Write a new cache in a sibling folder and swap it in after `finish`. The worker is a
  `threading.Thread` with a bounded queue, and only it touches the arrays it was given.
- [ ] **Step 3: Run the tests; commit** `feat: add NanoVDB cache`

### Task 19: Sidecar USD, saving and reopening

**Files:**
- Modify: `_usd.py`, `_controller.py`, `_panel.py`
- Test: `tests/test_gpu_sim_usd.py`, `tests/test_gpu_sim_controller.py`

**Interfaces:**
- Produces: `write_sidecar(path: Path, manifest: Manifest, grid: Grid, stage) -> None`,
  `find_effects(stage) -> list[EffectRef]`, `EffectRef(prim_path: str, manifest_folder: Path)`,
  `SimController.save(folder: Path)`, `SimController.load_effect(ref)`

- [ ] **Step 1: Write the failing tests**

```python
def test_sidecar_fields_are_time_sampled_relative_paths(): ...   # './density.0001.nvdb'
def test_sidecar_marks_the_format(): ...                         # customData dedaverse:volumeFormat == 'nanovdb'
def test_openvdb_volumes_from_other_tools_are_ignored(): ...
def test_effect_referenced_at_an_offset_is_drawn_there(): ...    # reference with a transform
def test_moving_the_effect_folder_still_works(): ...
def test_grid_mismatch_is_reported(): ...
def test_saving_clears_the_unsaved_flag_only_on_success(): ...
```

- [ ] **Step 2: Implement.** Default folder: `<content_root>/fx/<name>/`; ask for one when `content_root` is None.
- [ ] **Step 3: [Ben's machine]** Save a campfire, reference it in a second stage, and reopen that stage.
- [ ] **Step 4: Run the suite and pylint, commit** `feat: save and reopen simulated effects`, open the pull request.

---

## Phase 3b: shared lighting

### Task 20: Shadows both ways

**Files:**
- Create: `src/deda/core/gpu_sim/_lighting.py`
- Modify: `_raymarch.py`, `_composite.py`, `_usd.py`, `_controller.py`, `_panel.py`
- Test: `tests/test_gpu_sim_lighting.py`, `tests/test_gpu_sim_usd.py`

**Interfaces:**
- Produces: `scene_shadow(volume, depth, view, projection, light_direction: Vec3, look) -> wp.array2d(dtype=float)`
  (1 is unshadowed), `mesh_shadow_grid(volume, mesh: wp.Mesh, light_direction) -> wp.array3d`,
  `key_light(stage, time) -> KeyLight | None` (brightest `UsdLux.DistantLight`), and `Compositor.darken(factor, view)`
- Look additions: `cast_shadows: bool = True`, `receive_shadows: bool = True`, `shadow_strength: float = 0.7`,
  `shadow_triangle_limit: int = 2_000_000`

- [ ] **Step 1: Write the failing tests**

```python
def test_dense_block_darkens_points_behind_it_only(): ...
def test_background_pixels_are_never_darkened(): ...      # depth == 1.0
def test_mesh_between_light_and_smoke_shadows_it(): ...
def test_strength_zero_changes_nothing(): ...
def test_meshes_over_the_triangle_limit_are_skipped_with_a_message(): ...
def test_invisible_and_guide_meshes_cast_no_shadow(): ...
def test_key_light_picks_the_brightest_and_uses_its_rotation(): ...
```

- [ ] **Step 2: Implement;** darken before drawing the smoke, with `glBlendFunc(GL_ZERO, GL_SRC_COLOR)`.
- [ ] **Step 3: Run the tests; commit** `feat: add shadows between smoke and scene`

### Task 21: Fire lights

**Files:**
- Modify: `_lighting.py`, `_usd.py`, `_controller.py`, `_panel.py`
- Test: `tests/test_gpu_sim_lighting.py`, `tests/test_gpu_sim_usd.py`

**Interfaces:**
- Produces: `fire_clusters(temperature, volume, look, count: int = 4) -> list[FireCluster]`,
  `FireCluster(position: Vec3, radius: float, color: Vec3, power: float)`, `write_fire_lights(stage, clusters) -> None`
- Look additions: `light_scene: bool = True`, `light_scene_strength: float = 1.0`

- [ ] **Step 1: Write the failing tests**

```python
def test_total_power_matches_the_emission(): ...               # within 1%
def test_two_separate_fires_get_separate_lights(): ...
def test_no_fire_means_no_lights(): ...
def test_clusters_do_not_jump_between_similar_frames(): ...    # moves less than the fire's radius
def test_lights_are_in_the_session_layer_and_removed_on_reset(): ...
def test_light_prims_are_reused_between_frames(): ...          # same paths, attributes changed only
```

- [ ] **Step 2: Implement.** Seed each frame's clustering with the previous frame's positions. Wrap edits in
  `Sdf.ChangeBlock`.
- [ ] **Step 3: [Ben's machine, RTX 4060]** Measure frame time with the lights on and off. If they add over 10 ms,
  update them every third frame.
- [ ] **Step 4: Run the suite and pylint, commit** `feat: light the scene from simulated fire`, open the pull request.

---

## Phase 4: export

### Task 22: Image sequences, flipbooks and the command line

**Files:**
- Create: `src/deda/core/gpu_sim/_export.py`, `src/deda/core/gpu_sim/__main__.py`
- Modify: `_panel.py`
- Test: `tests/test_gpu_sim_export.py`, `tests/test_gpu_sim_main.py`

**Interfaces:**
- Produces: `ExportOptions(kind: Literal['sequence', 'flipbook'], width: int, height: int, first: int, last: int,
  columns: int = 8, rows: int = 8, camera: str | None = None, holdout: bool = False, format: Literal['png', 'exr'] = 'png')`,
  `export(effect_folder: Path, stage, options: ExportOptions, output: Path, device: str) -> list[Path]`
- Command: `python -m deda.core.gpu_sim simulate <stage> --out <folder>` and
  `python -m deda.core.gpu_sim export <folder> --flipbook 8x8 --size 256 -o <file>`

- [ ] **Step 1: Write the failing tests**

```python
def test_flipbook_order_is_left_to_right_top_to_bottom(): ...
def test_flipbook_picks_evenly_spaced_frames(): ...        # 1-100 in 4x2 includes frames 1 and 100
def test_fewer_frames_than_cells_leaves_the_rest_transparent(): ...
def test_png_alpha_is_straight_not_premultiplied(): ...    # colour kept at alpha 0.5
def test_holdout_cuts_a_collider_shaped_hole(): ...
def test_exr_without_the_media_extra_names_the_install_command(): ...
def test_command_line_exit_codes(): ...                    # 0 success, 1 failure, 2 bad arguments
```

- [ ] **Step 2: Implement.** PNGs are written with `QImage` in `Format_RGBA8888`, imported inside the function so the
  engine still loads without Qt.
- [ ] **Step 3: [Ben's machine]** Import an 8x8 flipbook into a game engine and check there are no dark edges.
- [ ] **Step 4: Commit** `feat: export image sequences and flipbooks`

### Task 23: Documentation

**Files:**
- Modify: `INSTALLATION.md` (the `sim` extra and GPU needs), `README.md`, `docs/GPU_SIM_DESIGN.md` (status, and
  anything that changed), `docs/pipeline/10_TOOLING_GAPS.md` (the VFX row), `.github/skills/vfx-artist/SKILL.md`,
  `AGENTS.md` (add **ViewerPlugin** to the plugin types)

- [ ] **Step 1: Write the changes,** and check each command by running it.
- [ ] **Step 2: Run the suite, commit** `docs: describe the GPU simulation plugin`, open the pull request.

---

## Not in this plan

Liquids, effects that push objects, sparse domains, `.vdb` export, rotated or moving grids, and a multigrid pressure
solver unless Task 1 shows it is needed.
