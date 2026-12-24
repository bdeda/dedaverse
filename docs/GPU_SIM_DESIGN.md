# GPU smoke and fire simulation in the viewer: design

Plan for a plugin that simulates smoke and fire on the GPU inside the Dedaverse viewer. It uses the viewer's
main window, 3D viewport, camera and playbar instead of opening its own.

Status: **proposed, nothing implemented.** Section 10 lists what has been checked and what still needs a spike.

---

## 1. Intent

Artists currently leave Dedaverse for Houdini or EmberGen to make smoke and fire (see
[VFX, Lighting and Audio](pipeline/06_VFX_LIGHTING_AUDIO.md)). This plugin lets them place an emitter in the
open USD stage, see the effect against the real scene, and write out frames.

The main use is assumed to be game effects and previz, to be confirmed (section 11).

**Goals**

- Open a stage in the viewer, dock a Simulation panel, press Simulate, and see smoke and fire in the same 3D
  scene as the geometry. Each hides the other correctly, including smoke that wraps around an object.
- Light the two together: fire lights nearby geometry, and smoke and geometry cast shadows on each other.
- Use meshes from the stage as emitters and as colliders.
- Cache frames as NanoVDB and scrub them with the existing playbar.
- Export an image sequence or a flipbook atlas with alpha.
- Reference the cache from USD, so reopening the stage in this viewer shows the effect again.

**Non-goals for the first version**

- OpenVDB in any form: no `.vdb` files, no OpenVDB dependency, no USD rebuilt with OpenVDB support.
- Liquids. They need a different solver and surface meshing (section 9, phase 5).
- A node graph, sparse simulation domains, multiple GPUs, or AMD and Apple GPUs.
- Final-frame film rendering.
- Smoke or fire pushing objects. Geometry moves the gas, but not the reverse. This needs a rigid body solver and
  belongs with the liquids design.

**What would make this a failure even if it works**

- The viewer starts slower, or fails to start, for people who do not have Warp or an NVIDIA GPU.
- Running a simulation changes the artist's source USD files.

## 2. How the viewer works today

| Fact | Where | Effect on this design |
|------|-------|-----------------------|
| The viewer is its own process, `python -m deda.core.viewer`. It never calls `deda.core.initialize()`, so it loads no plugins. | `core/viewer/__main__.py`, `core/_config.py` | The viewer needs a plugin hook (section 4). |
| The main app calls `load()` on every registered plugin, and those calls add items to the main app's menu. | `app/_app.py` | Viewer plugins need a separate entry point. |
| `initialize_plugins()` walks into plugin packages and imports **every submodule**, `__main__` included. | `core/_plugin.py` | No module in the plugin may import `warp` at the top level. |
| The viewport subclasses usdview's `StageView`. `DrawAxis(viewProjectionMatrix)` is overridden, and usdview calls it straight after drawing the scene and before the camera mask and HUD. | `core/viewer/_usd_viewer.py` | This is the right place to draw volumes. |
| `StageView` asks for a 4x multisampled framebuffer. | usdview `stageView.py` | Depth must be resolved before it can be read. |
| The playbar emits `frameChanged`. Video playback already moves it with signals blocked, to avoid seeking twice. | `core/viewer/_window.py` | Simulation can drive the playbar the same way. |
| `set_current_frame()` recomputes the bounding box and clipping planes from the stage. | `core/viewer/_usd_viewer.py` | The domain must have bounds on the stage, or smoke is clipped and Frame All misses it. |

## 3. Approaches considered

| Approach | Gains | Costs |
|----------|-------|-------|
| **A. Viewer plugin that draws into the existing viewport (chosen)** | Reuses the window, camera, playbar, stage loading and overlays. Smoke sits in the real scene. | Needs a small plugin hook in the viewer and depth compositing with Storm. Needs the full USD build the viewer already requires. |
| B. Separate tool window with its own viewport | Independent of usdview; runs with plain `usd-core`. | Duplicates the camera, playbar and scene drawing. |
| C. Let Hydra Storm draw USD volumes | No renderer to write. | Storm's volume support needs USD built with OpenVDB, which is out of scope, and live frames would have to go through files. It would not improve lighting: in OpenUSD 26.08, Storm's shadow pass leaves volumes out and its volume shader has shadows switched off. |

Ben chose A, to reuse the 3D viewport and main window.

**Drawing the volume.** Two ways fit approach A:

| Option | Gains | Costs |
|--------|-------|-------|
| **Raymarch in Warp, then draw the image over the scene (proposed)** | One renderer serves the viewport and the export. It runs without OpenGL and on the CPU, so CI can test it. | Scene depth has to be copied from OpenGL to Warp each redraw. |
| Raymarch in a GLSL shader | Depth is already in OpenGL. | Needs a second renderer for headless export, and cannot be tested in CI. |

## 4. Viewer plugin hook

This is the only change to existing code. It is generic, so other tools can use it.

**`ViewerPlugin`**, a new `Plugin` subclass in `core/_plugin.py`:

- `load()` returns True and does nothing, so the main app can load it harmlessly.
- `attach(context)` is called once per viewer window, after its menus exist.
- `detach()` is called when the window closes, while the OpenGL context is still valid.

**`ViewerContext`**, a new module `core/viewer/_context.py`. Plugins use this and never touch `MainWindow` internals:

| Member | Purpose |
|--------|---------|
| `stage`, `stageChanged` | The open stage, and a signal when another is opened |
| `frame`, `fps`, `frameChanged` | Current frame and rate |
| `show_frame(frame)` | Move the playbar without emitting `frameChanged` |
| `set_frame_range(first, last)` | Extend the timeline to the cached range |
| `add_dock(widget, title, area)` | Dock a panel; adds its show/hide item to a new **Plugins** menu |
| `add_scene_renderer(callback)` | Draw after the scene and before the mask and HUD |
| `stop_playback()`, `request_redraw()`, `show_message(text)` | Small services |
| `content_root` | Where to write output for the open entity, or None |

**Changes to existing files**

- `__main__.py` calls `deda.core.initialize()`, then attaches viewer plugins. Other plugins get imported but not
  loaded, so no main app menu items appear. A plugin that fails to attach is logged and skipped.
- `_StageView.DrawAxis` calls the scene renderers. Each runs in a try/except, with the OpenGL state it changes
  saved and restored. After an error that renderer is switched off and the message goes to the status bar.
- `closeEvent` detaches plugins before `closeRenderer()`.

Importing the plugins adds to viewer start-up time. Phase 1 measures it. If it is noticeable, the viewer should
import only plugins that declare themselves viewer plugins.

## 5. The plugin

```
src/deda/plugins/gpu_sim/
├── __init__.py     # registers GpuSimPlugin; imports nothing heavy
├── __main__.py     # headless: simulate and export from the command line
├── _settings.py    # dataclasses: domain, emitter, collider, solver, look
├── _backend.py     # finds Warp and a device; explains what is missing
├── _solver.py      # Warp kernels and the step function
├── _raymarch.py    # Warp volume renderer: camera + depth in, RGBA out
├── _usd.py         # meshes and transforms in, sidecar layer out
├── _cache.py       # .nvdb read/write and manifest
├── _export.py      # image sequence and flipbook atlas
├── _composite.py   # OpenGL: resolve depth, upload and draw the image
├── _controller.py  # play state, stepping, cache; no widgets
└── _panel.py       # the dock
```

Rules:

- `warp` is imported inside functions, through `_backend.py`.
- `_solver.py`, `_raymarch.py`, `_cache.py` and `_export.py` import neither Qt nor OpenGL.
- Only `_usd.py` imports `pxr`.

**Dependency.** A new extra, `sim = ["warp-lang>=1.20"]`. Warp is Apache-2.0. Without it the panel still opens and
shows the install command. Without an NVIDIA GPU it says so and disables Simulate; the CPU path is for tests only.

### What the artist sees

```
┌ Dedaverse - [project] shot_010.usda ───────────────────────────┐
│ File  View  Plugins                                            │
│ ┌──────────────────────────────┐ ┌ Simulation ───────────────┐ │
│ │                              │ │ [Simulate] [Reset]        │ │
│ │     existing 3D viewport     │ │ Preset     [Campfire   v] │ │
│ │     scene + smoke and fire   │ │ Resolution [128|192|256]  │ │
│ │     + domain box             │ │ > Domain                  │ │
│ │                              │ │ > Emitters   [+ selected] │ │
│ │                              │ │ > Colliders  [+ selected] │ │
│ │                              │ │ > Motion, Fire, Look      │ │
│ │                              │ │ Cached 1-86, GPU 1.6 GB   │ │
│ └──────────────────────────────┘ │ [Save cache] [Export...]  │ │
│ [>] [■] ─────────|────────── 86  └───────────────────────────┘ │
└────────────────────────────────────────────────────────────────┘
```

- **Simulate** steps forward from the last cached frame and moves the playbar with it. Pressing it again pauses.
- **Play** on the playbar replays cached frames. It never simulates.
- Scrubbing past the cached range shows the scene without smoke.
- Changing a simulation setting marks the cache out of date; Reset clears it. Changing a **Look** setting only
  redraws.
- Opening another stage stops the simulation, and asks first if there are unsaved frames.
- The viewer has no persistent selection today, so "+ selected" opens a picker listing the stage's meshes, as the
  UV editor does.
- In 2D and A|B compare modes the panel is disabled.

## 6. Solver

Smoke and fire use one gas solver on a dense, uniform grid. Per substep:

1. Add density, temperature, fuel and velocity from the emitters.
2. Burn fuel: turn it into heat, smoke and a little expansion.
3. Apply buoyancy, wind, turbulence and vorticity confinement.
4. Make the velocity divergence-free, treating colliders as moving solid walls.
5. Advect every field, then apply cooling and dissipation.

Proposed defaults, which the builder can revise:

- MacCormack advection with clamping, for detail without instability.
- Multigrid-preconditioned conjugate gradient for pressure. Plain Jacobi is the fallback for a first working version.
- Collocated or staggered velocity is the builder's call. The visible requirement is no checkerboard pattern and
  no leaking through colliders.
- A substep count chosen from the maximum velocity, with an upper limit.
- A fixed random seed, so the same settings on the same device repeat to within a small tolerance.

**Memory at 256³** (16.8 million cells, 32-bit floats):

| Fields | Floats per cell |
|--------|-----------------|
| Velocity, two copies | 6 |
| Density, temperature and fuel, two copies | 6 |
| Pressure and divergence | 3 |
| Vorticity | 4 |
| Collider distance and velocity | 4 |
| **Total** | **23, about 1.5 GB** |

Pressure solver work arrays and the renderer add to that. It should fit on an 8 GB card beside the viewport, but
Storm's textures share the same memory. Before allocating, the plugin checks free GPU memory and refuses with a
suggested lower resolution, rather than failing partway. Frames kept in memory use system RAM with a set limit,
then spill to a temporary folder.

**Threading.** Steps run on the GUI thread from a zero-interval timer, one substep batch per tick, so the camera
stays usable between ticks. File writing goes to a worker thread, which receives plain arrays and touches neither
Qt nor OpenGL.

## 7. Drawing and compositing

Each redraw, in the scene renderer callback:

1. Resolve the multisampled depth into a texture, and copy it to a buffer shared with Warp
   (`wp.RegisteredGLBuffer`).
2. Work out the smoke's shadow on the scene (below) and darken the image with it.
3. Raymarch from the resolved camera, stopping at the scene's depth. Smoke is lit by one key light plus ambient,
   with a coarse shadow march; fire is emissive, coloured from temperature.
4. Copy the premultiplied RGBA result to a texture and blend it over the scene.

The image is rendered at half resolution while simulating or moving the camera, and at full resolution when still.

### Lighting between the effect and the scene

The **key light** is the stage's brightest `DistantLight`. If there is none, the panel's Look section sets a
direction.

| Effect | Method | Limits |
|--------|--------|--------|
| Fire lights geometry | Group the hot cells into a few clusters (four by default). Each drives a `SphereLight` in the session layer, with position, colour and intensity set per frame, so Storm lights the meshes. | Soft and approximate; a few lights stand in for the whole flame. |
| Smoke shadows geometry | Rebuild each visible surface point from depth, march from it through the smoke to the key light, and darken the pixel. | Darkens the finished pixel, not only the key light's share, so a strength setting is provided. |
| Geometry shadows smoke | Trace rays from the smoke to the key light against the scene's meshes in Warp (`wp.Mesh`), into a coarse shadow grid. | Loads meshes that are not colliders too, which uses GPU memory. A triangle limit applies, and meshes can be excluded. |

Each has its own on/off switch in Look, and none of them affects the simulation. The lights are written with
`Usd.EditContext`, so the stage's edit target does not change. They are removed when the simulation is reset or
the panel closes, and are never saved: the plugin rebuilds them from the cache when a saved effect is reopened.

Known limits: the smoke is not lit by the dome light, and Dedacam's depth of field does not blur it.

## 8. Files and USD

Output goes to `<content root>/fx/<name>/`, or a folder the artist picks when no Dedaverse entity is open.

```
fx/campfire/
├── campfire.usda              # sidecar layer: volume, domain, settings
├── campfire.json              # manifest: grid, voxel size, frames, settings, Warp version
├── density.0001.nvdb ...
└── temperature.0001.nvdb ...
```

- **One field per file.** Warp's `Volume.save_to_nvdb` writes one volume and leaves the grid name empty, so the
  field is identified by its USD prim and the manifest, not by name inside the file.
- **Only occupied 8³ tiles are written,** with Warp's built-in ZIP compression. Velocity is not cached at first.
- Files are written to a temporary name and then renamed, so an interrupted save leaves no broken frames. The
  manifest is written last.

**USD.** The sidecar holds a `UsdVol.Volume` with an authored extent, and one `OpenVDBAsset` field prim per field
whose time-sampled `filePath` points at the `.nvdb` files with relative paths.

USD has no NanoVDB field type, so this borrows the OpenVDB one. **Other applications will probably fail to load
these files.** To make that detectable, each field prim carries `customData` `dedaverse:volumeFormat = "nanovdb"`,
and the plugin only reads volumes that have it.

**The source stage is never edited.** While working, the domain and the fire lights live in the session layer. The
domain gives the effect bounds for framing and clipping. Saving writes the sidecar only. Adding it to a shot is the artist's own reference or
sublayer.

**Units and axes.** The solver works in metres with Z up. `_usd.py` converts using the stage's `metersPerUnit` and
`upAxis`.

**Meshes.** Emitters and colliders are read at each frame's time, so animation works. Meshes are turned into a
distance field with Warp's mesh queries. Meshes that are not closed get a thickness instead of an inside.

**Export.** PNG sequence, or a flipbook atlas with a chosen grid (such as 8x8), both with alpha and rendered
through a stage camera or the current view. Colliders can cut holes in the smoke. Exports contain only the effect:
fire light and smoke shadows on the scene appear in the viewport, not in the exported frames. EXR is offered when the existing
`media` extra is installed.

## 9. Phases

Each phase is its own branch and pull request into `main`.

| Phase | Delivers | Done when |
|-------|----------|-----------|
| 0. Spike | Throwaway test on the real GPU: draw a fixed 128³ sphere in the viewport | The three GPU questions in section 10 have answers |
| 1. Viewer hook | `ViewerPlugin`, `ViewerContext`, scene renderer callback | A test plugin docks a panel and draws; existing viewer tests pass; start-up time is measured |
| 2. Smoke | Solver, renderer, panel, box and sphere emitters | Smoke rises live at 128³ behind scene geometry |
| 3a. Fire, meshes and cache | Combustion, mesh emitters and colliders, `.nvdb` cache, sidecar USD | A saved effect reopens and scrubs in the viewer |
| 3b. Shared lighting | Fire lights, smoke shadows on geometry, geometry shadows on smoke | A campfire lights the ground around it, and its smoke casts a moving shadow |
| 4. Export | Image sequence, flipbook, command line | A flipbook imports into a game engine with correct alpha |
| 5. Later, separate designs | Liquids, sparse domains, `.vdb` export | - |

`.vdb` export would be another writer beside the one in `_cache.py`; the solver would not change.

## 10. Checked and not checked

**Checked** (Python 3.13, `usd-core` 26.11, Warp 1.20.1, CPU only):

- `warp-lang` has Windows and Linux wheels that install on Python 3.13.
- A plugin's submodules are all imported by `initialize_plugins()`, confirmed with a test plugin.
- Warp writes and reads `.nvdb` on the CPU, so CI can test the cache. A 128³ smoke ball round-tripped exactly and
  took 1.2 MB with tiles and ZIP. Real smoke will differ.
- USD accepts time-sampled `.nvdb` paths on an `OpenVDBAsset`.
- usdview (26.08 source) calls `DrawAxis` after the scene and before the mask and HUD.
- Storm (26.08 source) does not include volumes in its shadow pass, and does not shadow volumes.

**Not checked; phase 0 must answer these on the RTX 4060:**

1. Is Storm's depth in the widget's framebuffer when `DrawAxis` runs, and can the multisampled buffer be resolved?
2. Does Warp share OpenGL buffers with this Qt context? If the display runs on a different GPU, it will not. The
   fallback is a copy through system memory, which is slower. Warp's own fallback needs `pyglet`, so the plugin
   would do the copy itself.
3. What are the frame times at 128³ and 256³? This document makes no speed promise until they are measured.

If the answer to 1 is no, the fallback is to render depth for the scene's meshes in Warp.

Phase 3b must also measure what changing the session lights on every frame costs in Storm. If it is too slow, the
lights update less often than the smoke.

**Tests**

- Solver: divergence falls below a threshold, smoke mass is conserved without dissipation, hot gas rises, nothing
  enters a collider. All at 32³ or smaller on the CPU.
- Renderer: an empty volume is fully transparent, a uniform volume matches the analytic absorption, depth in front
  hides smoke.
- Shared lighting: a dense block darkens the points behind it and no others; a mesh between the light and the
  smoke shadows it; fire clusters keep total brightness; no lights are left in the session layer after a reset.
- Cache: exact round trip; interrupted saves; missing frames.
- USD: the source layer's text is unchanged; units and up axis.
- Hook: a plugin that raises does not stop the viewer; `deda.core` still imports with Warp absent.
- Window tests need `pxr.Usdviewq` and are skipped in CI, as the current viewer tests are. GPU tests get a new
  `gpu` marker and run locally.

CI needs `warp-lang` installed for these tests. That changes dependencies and CI, which `AGENTS.md` reserves for
human approval.

## 11. Decisions

**Made by Ben:** NanoVDB only; a viewer plugin that reuses the viewport and main window.

**Proposed here, to confirm:**

1. Games and previz are the main use, so flipbook export is in and film rendering is out.
2. Smoke and fire come first; liquids, and effects that push objects, get their own design.
3. `warp-lang` is added as the optional `sim` extra, and to CI.
4. The viewer starts importing plugins, through the new `ViewerPlugin` hook.
5. The spike runs on Ben's machine before phase 1, because the agent workspace has no GPU.
