# Storyboard Studio: Script to Final Video (Plan)

Status: **proposal for review.** No code has been written. Working name: *Storyboard Studio*
(plugin `deda.plugins.storyboard`, a `Tool` plugin).

UI concepts: [UI_CONCEPTS.md](UI_CONCEPTS.md) (and the interactive boards published with this plan).

---

## 1. Goal

One tool, one timeline, three levels of fidelity for every shot:

```
Script ─► STORYBOARD ─────────► BLOCKOUT ─────────► FINAL
          plates + timing        clay 3D previz      generated / edited video
          + transitions          (camera + subjects)
              ▲                      ▲                    ▲
              └── LLM agents edit ───┴── agents build ────┴── video models + edit techniques
                                                              fed by Dedaverse asset references
```

You approve a stage per shot (or per sequence) and the tool promotes it. The same timeline plays the
best available fidelity for each shot, which is the "progressive replacement" already described in
[pipeline/05 §5.2](../pipeline/05_STORY_EDITORIAL_PREVIZ_LAYOUT.md#52-editorial).

### Requirements captured from the brief

| # | Requirement | Where it lands |
|---|-------------|----------------|
| R1 | Turn a script into a storyboard | §4.1 Script ingest and shot breakdown agent |
| R2 | Play back the storyboard and adjust timing and transitions per shot | §4.2 Timeline, §5 Storyboard mode |
| R3 | Use LLM agents to adjust storyboard plates | §4.3 Agent layer, §5 Plate inspector |
| R4 | Several plates per shot | §3 data model (`Plate`, ordered, with in/out inside the shot) |
| R5 | Turn the approved edit into a clay blockout with camera and subject movement | §4.4 Blockout pipeline |
| R6 | Show blockout frames/videos on the same timeline | §4.2 stage lanes and "active stage" per shot |
| R7 | Turn the blockout into final video with generation and edit techniques | §4.5 Final pipeline |
| R8 | Connect generation to existing Dedaverse character assets (character sheets and other design references) | §4.6 Reference packs |

---

## 2. How it fits Dedaverse

Reuse, do not parallel-build:

| Existing | Use |
|----------|-----|
| `Tool` plugin type (`deda.core._plugin`) | Storyboard Studio is a `Tool` plugin under `src/deda/plugins/storyboard/`. UI is built in `initialize_window`. |
| `Sequence`, `Shot`, `Collection`, `Element` (`deda.core.types`) | Sequences and shots are the real project entities (`/Sequences/SQ010/SH0040`). The tool creates and updates them. It does not keep a second shot list. |
| [ASSET_METADATA_DESIGN.md](../ASSET_METADATA_DESIGN.md) | Metadata only in `.dedaverse/*.usda`; media in the mirrored content directory. The tool follows both rules. |
| Role skills in `.github/skills/` | Each agent operates as a role skill (`storyboard-artist`, `editor`, `previz-artist`, `narrative-designer`), so folder names, versioning and approval rules are the ones already documented. |
| `deda.plugins.fal` (`FalClient`, `FalModel`, user `models.json`) | First video/image provider. Video tasks are added as new model task kinds. |
| `deda.plugins.ollama`, `imagegen` | Optional local or alternate LLM and image backends behind the same provider interface. |
| `deda.core.viewer` (`_media`, `_playbar`, `_annotation`, `_slate`) | Media decoding for stills, sequences and video; annotation overlays for plate notes. |
| Cost ledger (`pipeline/09_COST_TRACKING.md`) | Every model call writes a record. Costs are shown before a paid run. |
| Gap D / Gap A in `pipeline/10_TOOLING_GAPS.md` | This tool implements the "storyboard" and "editor" rows of Gap D and the cut-order screening in Gap A. |

### Content layout (per shot)

Follows the shared conventions in `.github/skills/README.md`:

```
{project_root}/Sequences/SQ010/SH0040/
├── boards/     SH0040_boards_p01_v003.png         one file per plate version
├── previz/     SH0040_previz_blockout_v002.usda   USD scene (camera + clay proxies)
│               SH0040_previz_blockout_v002.mp4    clay playblast (+ pass sequences)
├── final/      SH0040_final_take03_v001.mp4       generated or edited takes
├── edit/       SH0040_edit_v005.json              this shot's cut data (see §3)
└── review/     review packages
{project_root}/Sequences/SQ010/edit/SQ010_cut_v012.json    the sequence cut
{project_root}/Story/Script/…                              script source
```

File names use `<entity>_<element>_<descriptor>_v###.<ext>`. Versions are never overwritten.

---

## 3. Data model (pure Python, no Qt)

All of this lives in a Qt-free package so it can be unit-tested and driven by agents:

```
src/deda/plugins/storyboard/
├── __init__.py              plugin registration (Tool)
├── _model.py                Script, Beat, ShotSpec, Plate, Transition, Cut, StageTake, ReferencePack
├── _timeline.py             frame math: ranges, ripple, trims, transitions → render list for a frame
├── _script.py               Fountain / plain-text parser → Script
├── _store.py                load/save cut JSON, versioning, writes shots into the project
├── _agents/                 AgentRunner interface, tools exposed to agents, proposal objects
├── _providers/              LlmProvider, ImageProvider, VideoProvider (fal first, fakes for tests)
├── _blockout/               shot plan → USD scene → clay playblast
├── _references.py           asset → ReferencePack resolver
├── _ledger.py               cost records
└── _ui/                     widgets (thin; logic stays in the modules above)
```

```
Cut                 fps, resolution, shots[], audio[], version
└─ ShotSpec         id (SQ010_SH0040), script_ref, duration (frames), stage_active, transition_in
   ├─ plates[]      Plate: file, version, start_offset, hold, role (key|start|end|alt), camera_note, prompt, status
   ├─ transition_in Transition: kind (cut|dissolve|dip|wipe|match), frames, curve, params
   ├─ blockout      StageTake: usd, playblast, version, status
   ├─ takes[]       StageTake: video, provider, model, seed, recipe, cost, status (candidate|picked|rejected)
   └─ refs          ReferencePack: pinned asset versions + chosen reference images
```

Decisions that matter:

- **Timing is in frames at the project fps**, integers only. The shot duration is the contract, as in pipeline/05.
- **Plates are time-ordered inside a shot.** Each plate has a start offset and optional hold, so a shot with
  three plates plays plate 1 for 18 frames, plate 2 for 30, and so on. A plate can also be tagged as a
  camera-move start/end pose, which the blockout agent reads.
- **Stages are separate takes, not overwrites.** `stage_active` says which one the player shows
  (`boards | blockout | final`). Default is "highest approved".
- **Agents never write approved versions.** They write a new version marked `proposed`; you accept, reject,
  or ask for another pass.
- **Provenance** (model, prompt, seed, input hashes, reference versions, cost) is stored with every generated
  file, which also covers the provenance record called for in Gap D.

### Open design choice: cut file format

| Option | Pros | Cons |
|--------|------|------|
| **A. Own JSON (recommended)** | No new dependency, easy to diff, easy for agents to read and patch, matches how the cost ledger is stored. Add an OpenTimelineIO exporter later as an optional extra. | Not directly readable by other editors without the exporter. |
| B. OpenTimelineIO as the storage format | Open standard, EDL/AAF/XML adapters. | New dependency; our extra fields (plates, takes, provenance) need metadata blobs anyway. |
| C. USD (`UsdMedia`/custom schema) | Stays inside the USD world. | Poor fit for editorial data and tooling. |

---

## 4. Components

### 4.1 Script ingest and shot breakdown (R1)

1. **Import** Fountain or plain text from `/Story`, or paste into the script pane.
2. **Parse** into scenes, action lines, dialogue, parentheticals. No LLM needed for this step (deterministic, testable).
3. **Breakdown agent** (`narrative-designer` + `storyboard-artist` skills) proposes shots per scene:
   shot size, angle, subject, action, dialogue line IDs, estimated duration, and which assets appear.
   Output is a structured list (JSON schema), not prose. You edit the list as a table before anything is generated.
4. **Plate generation**: for each shot, an image agent drafts 1 to N plates (prompt built from the shot spec, the
   Visual Bible, and character reference packs so faces and costumes stay consistent). Style options:
   rough pencil, grey-marker, or full colour.
5. Running time is estimated from dialogue and action length so the first cut is plausible before you touch it.

### 4.2 Timeline and playback (R2, R6)

- A frame-accurate player built on the existing viewer media code: stills, sequences and video.
- **Lanes**: Script (read-only, scrolls with the playhead) · Shots (clips with thumbnails) · Plates (inside the selected shot) ·
  Blockout · Final · Audio (scratch dialogue, music, effects) · Notes.
- Selecting a **stage** on the toolbar (Boards / Blockout / Final / Best) changes what the viewer shows. Lanes for
  the other stages stay visible so you can see what exists per shot.
- **Edit operations**: drag shot edges to retime, ripple, roll, slip a plate inside a shot, split a plate,
  duplicate, reorder, set transition type and length on the cut point, hold-frame, J/K/L playback,
  loop a range, A/B compare of two versions of a shot.
- **Transitions**: cut, dissolve, dip to colour, wipe, push, match cut (aligned crop), plus per-shot camera
  move on a plate (pan/zoom/slide with ease) so boards can move before the blockout exists.
- **Audio**: scratch audio via `QtMultimedia`; waveform lane. Audio generation later reuses the fal speech/music tasks.
- **Undo/redo** over every edit, including accepted agent proposals.

### 4.3 Agent layer (R3)

An agent is "a role skill plus a toolbox plus a budget." The UI never calls a model directly.

- **Chat/command bar** scoped to the selection: "make this feel more lonely", "add an over-the-shoulder for the second line",
  "tighten this scene by two seconds".
- **Toolbox exposed to agents** (all return proposals, none commit):
  `list_shots`, `get_shot`, `set_shot_timing`, `set_transition`, `add_plate`, `edit_plate(instruction)`,
  `regenerate_plate(prompt, refs)`, `split_shot`, `merge_shots`, `annotate`, `get_reference_pack`.
- **Plate editing** goes through the image provider (instruction edit, inpaint region, restyle, regenerate)
  with the shot's reference pack attached. You can draw a region or arrow on the plate and the agent receives it
  as part of the instruction.
- **Proposals**: each agent turn yields a diff (shots changed, timing delta, new plate versions). The timeline
  shows a ghost of the proposed state; Accept / Reject / Refine. Accepting creates real versions.
- **Backends**: a `LlmProvider` interface (Claude API first, Ollama as local option, fake for tests).
- **Cost and safety**: an estimated cost is shown before any paid call; a per-task and per-session cap is enforced;
  every call writes a ledger record.

### 4.4 Blockout pipeline (R5)

Input: approved boards and timing, script, character/set assets. Output: a USD scene per shot and a clay
playblast placed at the shot's frame range.

```
plates + script ─► [Blockout agent] ─► ShotPlan (JSON) ─► [deterministic USD builder] ─► .usda ─► [clay renderer] ─► mp4 + passes
                          ▲                                                                              │
                          └──────────── [critique agent compares render to plates] ◄─────────────────────┘
```

- **ShotPlan** is the agent's only output: camera (lens, height, keyframes with ease), subjects (asset reference or
  generic proxy, size, start/end position, facing, action tag), set pieces, scale references. Because it is plain
  data, it is validated, versioned, and diffable.
- **USD builder** (no model in the loop): writes `SH0040_previz_blockout_v###.usda` with a camera, proxy geometry,
  time samples across the shot's frame range. Characters use the real asset's bounds and height when the asset has a
  model; otherwise a capsule or box proxy at the right scale.
- **Clay renderer**: headless Hydra Storm via the USD tools (`UsdAppUtils`), single grey material with simple key light
  and ambient occlusion, plus optional passes (depth, normals, object-ID mask) that become guides in §4.5.
  Encoding needs `ffmpeg`.
- **Critique loop**: a vision model compares a few rendered frames against the matching plates (framing, eyeline,
  screen direction, subject size) and the builder re-runs with an adjusted ShotPlan, at most N iterations, within the cost cap.
  You can edit the ShotPlan by hand or by dragging the camera in the viewer.
- Matches the previz skill and gives a path to the existing layout step: the same USD is what layout starts from.

### 4.5 Final video pipeline (R7)

For each shot, a **Recipe** says how it becomes final video. Recipes are templates you pick and tune per shot,
and every run produces a **take** (candidate) next to the others.

| Technique | Inputs | Typical use |
|-----------|--------|-------------|
| Image to video | One approved plate or a blockout frame | Simple moves, establishing shots |
| First/last frame to video | Start plate + end plate | Camera moves and actions with known endpoints |
| Reference to video | Prompt + character/prop/location reference images | Keeping identity across shots |
| Video to video (structure guided) | Clay playblast + depth/normal/ID passes + style frame | Keep the blockout camera and staging exactly |
| Restyle / edit an existing clip | Take + instruction | Fix a prop, change lighting, clean a frame |
| Extend / continue | Last frames of a take | Longer shots, handles |
| Lip-sync / voice | Dialogue audio + face reference | Speaking shots |
| Post | Upscale, frame interpolation, retime, stabilise, colour match to neighbours | Make takes cut together |
| Compose | Layer takes (mask by object-ID pass), crop, speed ramp | Stitch the best parts of several takes |

- **Providers**: a `VideoProvider` interface with capability flags (max seconds, supports first/last frame, number
  of reference images, accepts a structure guide). `fal` is first. Model IDs are *not* hard-coded in the plan: models
  change fast, so they live in `models.json` like the existing fal plugin and are confirmed when the work starts.
- **Takes panel**: grid of candidates per shot with prompt, seed, cost, and a rating. Pick one; the timeline updates.
- **Shot length limits**: models produce short clips. The recipe splits a longer shot into segments and
  stitches, or retimes to fit, and tells you which.
- **Consistency across shots**: seed and reference packs are stored in the recipe so a shot can be re-run later
  with only one change.
- **Costs**: estimate shown before running, hard stop at a budget you set per shot and per project.

### 4.6 Reference packs from Dedaverse assets (R8)

Goal: when a shot contains "Hero", the generation request carries Hero's design, automatically, and always the
same approved version.

1. **Shot to assets**: the shot lists the assets it uses (chosen in the UI, or proposed by the breakdown agent).
   Stored as references in the shot's metadata, so the shot's asset list is recorded as pipeline/05 §5.4 describes.
2. **Asset to references**: for each asset, the resolver scans its content directory for design elements by
   convention: `concept/` (character sheet, turnarounds, expression sheet, costume callouts, colour palette), `lookdev/` (material
   swatches), and for locations the art bible plates. A small tag per file (`role: turnaround_front`, `character_sheet`,
   `expression_sheet`, `palette`, `prop_design`) comes from the file name or a USD `customData` entry
   so it can be corrected by hand.
3. **Selection per shot**: the resolver picks the views that fit the shot (a profile close-up wants the
   side/three-quarter view and the matching expressions) and the provider adapter respects each model's limit
   on reference images.
4. **Adapter per model**: formats the pack for that model: ordered image list, labels in the prompt
   ("character A is the person in image 1"), or a combined sheet image if the model takes only one.
5. **Pinning**: the pack records the asset version of each file. Re-running a shot uses the same versions until you
   choose "update references", which shows what changed.
6. **Gaps**: if an asset has no sheet, the shot shows a warning and the Producer (or you) can request one
   from the `concept-artist` role.
7. **Rights and provenance**: reference files and generated files are linked in the ledger, so every output
   knows which designs it used.

---

## 5. Modes and UI (summary)

Full concepts are in [UI_CONCEPTS.md](UI_CONCEPTS.md). The window has one persistent bottom timeline and a
mode-dependent workspace above it.

1. **Storyboard mode**: script pane, large viewer, plate strip + inspector, agent panel.
2. **Blockout mode**: 3D clay viewer with camera gizmo, ShotPlan inspector, critique results, agent log.
3. **Final mode**: takes grid, recipe builder, reference pack panel, compare view, cost meter.
4. **References panel / dialog**: asset tree, design files by role, pinned versions, what each model will receive.

---

## 6. Phases

Each phase ships working, tested software and ends with your review.

| Phase | Scope | Tests |
|-------|-------|-------|
| **0. Review** | This plan and the UI concepts. Decide the open questions in §8. | n/a |
| **1. Core model + timeline math** | `_model`, `_timeline`, `_store`, `_script`. Cut JSON read/write, frame math, transitions render list. No UI. | Pure unit tests, 100% coverage target. |
| **2. Storyboard UI + playback** | Plugin, window, viewer, timeline lanes, plate strip, retiming, transitions, undo. Import existing plates. No agents yet. | Offscreen Qt widget tests; model logic stays in phase 1. |
| **3. Agents for the storyboard** | Provider interfaces, fake providers, breakdown agent, plate generation/editing, proposals, ledger writes, cost gates. fal image + one LLM backend. | Fake providers; no network; golden JSON for agent tool calls. |
| **4. References** | Asset→pack resolver, role tagging, pinning, UI panel. | Temp project trees via `tmp_path`. |
| **5. Blockout** | ShotPlan schema, USD builder, clay playblast, critique loop, blockout lane and mode. | Build USD in temp dirs and read it back; fake renderer; real render marked `slow`. |
| **6. Final video** | `VideoProvider`, recipes, takes grid, passes as guides, post steps, cost estimates. | Fake provider; recorded request payloads. |
| **7. Export/polish** | OTIO/EDL export, review package generation, screening in cut order. | Round-trip tests. |

Per `AGENTS.md`: tests ship with every phase, `test_imports.py` is updated for every new module, pylint and
coverage gates stay green, and nothing is merged without CI passing.

---

## 7. Risks and mitigations

| Risk | Mitigation |
|------|-----------|
| Video model output varies and costs money | Estimate and cap before each run; takes are candidates, never auto-promoted. |
| Model APIs and IDs change | Providers are interfaces; model catalog in user-editable JSON (already the pattern in the fal plugin). |
| Character drift between shots | Reference packs pinned per shot; same seed/recipe reuse; critique step compares to the sheet. |
| Agent edits surprise you | Proposal/diff step; approved versions are immutable; full undo. |
| Clay render needs a GPU/ffmpeg | Render step is separable and has a CPU/offscreen fallback; ffmpeg is detected and reported with a clear message. |
| UI complexity | All decisions in Qt-free modules; widgets are thin. |
| Video playback in Qt is limited (the viewer notes audio is not played, seeking is by frame) | Build the player to decode ahead into a frame cache for the timeline; reuse for edit playback. Spike this in phase 2. |

---

## 8. Questions for you

These change what I build, so I would like your answer before phase 1.

1. **LLM backend for agents**: Claude API (needs the `anthropic` SDK as an optional extra and an API key), a local model through
   Ollama, or both behind the same interface? *Recommendation: interface plus Claude first.*
2. **Video generation**: stay with fal as the first provider, or do you already use a specific service/model
   you want first (Runway, Veo, Kling, Luma, local ComfyUI)?
3. **Cut file format**: own JSON (recommended) or OpenTimelineIO as storage (§3)?
4. **New dependencies** (each needs your approval per AGENTS.md): `ffmpeg` binary (encode/decode, required for blockout
   and final video); optionally `av` (PyAV) for in-process frame decoding; optionally `opentimelineio` for export.
5. **Does the clay blockout need to run offline on your machine** (Hydra Storm on your GPU), or can it run on a
   remote render worker?
6. **Audio**: do you want scratch dialogue/music in phase 2 (play and cut to sound), or defer until after the blockout works?
7. **Script format**: Fountain, Final Draft, or free text? Where do your scripts live right now?
8. **Scope of "approval"**: approve per shot, per sequence, or both?
9. **Branch**: this branch is `claude/script-storyboard-tool-oxwlj4`. The repo's strategy prefers `feature/*` into `dev`.
   Do you want implementation on a `feature/storyboard-studio` branch targeting `dev`?
