# Storyboard Studio: UI Concepts

Companion to [PLAN.md](PLAN.md). Colour mockups of all four screens are in the published design canvas
"Storyboard to Final Video: UI Concepts". This file keeps the wireframes in the repo so they can be reviewed in a diff.

## Shared frame

One window, three zones. The **timeline never changes between modes**; only the workspace above it does.

```
┌──────────────────────────────────────────────────────────────────────────────────────────────┐
│ Storyboard Studio  KCIRC/SQ010/cut v012/24fps  [Storyboard|Blockout|Final]   stage▾  GPU time │
├───────────────┬───────────────────────────────────────────────────┬──────────────────────────┤
│ LEFT          │ VIEWER                                            │ INSPECTOR                │
│ (mode panel)  │ (one frame, any media; compare + overlay)         │ (shot / plan / recipe)   │
│               ├───────────────────────────────────────────────────┤ + AGENT PANEL            │
│               │ transport: |<  Play  >|  timecode  loop  A/B      │                          │
├───────────────┴───────────────────────────────────────────────────┴──────────────────────────┤
│ TIMELINE  ruler                                                                              │
│  Shots     [0010][  0020  ][0030][     0040     ][ 0050 ][  0060  ] ...                      │
│  Plates         (selected shot)    [p1][ p2 ][p3]                                            │
│  Blockout  [v2 ][  v1    ][ -- ][   v3 building  ][ -- ]                                      │
│  Final     [ok ][ take2  ][ -- ][     take 3     ]                                           │
│  Audio     [scratch dialogue........][temp music........................]                   │
└──────────────────────────────────────────────────────────────────────────────────────────────┘
```

- Every shot clip shows the stage the player will use. A dashed empty slot means "not built yet".
- The **stage selector** (top right) chooses what the viewer plays: Boards, Blockout, Final, or Best available.
- The cost figure is always visible. Clicking it opens the ledger for the session.

## 1. Storyboard mode

```
┌────────────┬─────────────────────────────────────────┬──────────────────────────┐
│ SCRIPT     │            VIEWER (plate)               │ SHOT SH0040  8.0s 192fr  │
│ SH0030 ... │      ┌─────────────────────────┐        │ [p1][p2*][p3][+]         │
│ ┌────────┐ │      │  plate with move arrows │        │ start fr60  hold 72      │
│ │SH0040  │ │      └─────────────────────────┘        │ role: key   move: push   │
│ │ action │ │  |<  Play  >|  00:00:09:14  loop  A/B  │ transition in: dissolve  │
│ │ dialog │ │                                         │ assets: Mara, Hero, Room │
│ └────────┘ │                                         │ ─ AGENT ─                │
│ SH0050 ... │                                         │ > make plate 2 lonelier  │
│            │                                         │ Proposal (3 changes)     │
│            │                                         │ [Accept][Reject][Refine] │
└────────────┴─────────────────────────────────────────┴──────────────────────────┘
```

Key interactions
- Click a script line: playhead jumps to the shot. Click a shot: script scrolls to it.
- Drag shot edge: retime (ripple on by default, `Alt` for roll). Drag a plate edge inside the shot to change its hold.
- Select a cut point: choose transition kind and length in the inspector, or drag the length handle.
- Draw on a plate (region or arrow) and send to the agent as part of the instruction.
- An agent proposal shows as a ghost on the timeline until accepted. Accept makes new plate versions; Reject discards.

## 2. Blockout mode

```
┌────────────┬────────────────────────────────────────────┬─────────────────────────┐
│ SHOTS      │ CLAY RENDER (cam, plate framing guide)     │ SHOT PLAN v003          │
│ 0010 v2    │ ┌──────────────────────────┐ ┌──────────┐  │ Camera: 35mm, 1.4m,     │
│ 0020 v1    │ │ grey clay characters     │ │ top view │  │   keys fr1/60/192       │
│ 0030 --    │ │ + dashed plate guide     │ │ camera   │  │ Subjects: Mara, Hero... │
│ 0040 build │ └──────────────────────────┘ │ path     │  │ Critique pass 2/3       │
│ 0050 --    │ |> 00:00:09:14 overlay 40% passes ▾       │ Agent log               │
│ [Build all]│                                            │ [Edit][Re-run][Open USD]│
└────────────┴────────────────────────────────────────────┴─────────────────────────┘
```

Key interactions
- **Build all missing** runs the blockout agent for each shot without one (shows the cost and time estimate first).
- The viewer shows the clay render with the approved plate as a faint overlay to judge framing.
- Drag the camera or a subject in the top view: the shot plan updates and a new blockout version is built.
- The critique panel states what was off and what was changed, so you can trust or override the loop.

## 3. Final mode

```
┌────────────┬───────────────────────────────────────────┬──────────────────────────┐
│ SHOTS      │ [structure: blockout]  [take 3 (picked)]  │ RECIPE SH0040            │
│ 0010 ok    │ |> 00:00:09:14   compare: take3|take2|... │ Technique: v2v guided    │
│ 0020 3 tk  ├───────────────────────────────────────────┤ Workflow template, length│
│ 0040 4 tk  │ TAKES  [t1][t2][t3*][t4 rendering][+ new] │ Guides: depth, ID        │
│ 0050 block │ prompt, seed, cost, rating per take       │ Prompt (built, editable) │
│            │                                           │ References sent 4/5      │
│            │                                           │ GPU time est / budget   │
│            │                                           │ [Generate take][x2 seeds]│
│            │                                           │ Then: upscale retime...  │
└────────────┴───────────────────────────────────────────┴──────────────────────────┘
```

Key interactions
- Every generation is a **take**; nothing replaces the picked one until you pick.
- The recipe is a template per technique; changing technique changes which inputs appear.
- A budget bar per shot and per project. Over budget needs an explicit confirm.
- Post steps (upscale, retime, edit with instruction, lip-sync, match colour) apply to a picked take and create a new take.

## 4. Reference pack dialog

```
┌─────────────────┬──────────────────────────────────────────┬────────────────────────────┐
│ ASSETS IN SHOT  │ MARA: DESIGN FILES                       │ WHAT THE MODEL RECEIVES    │
│ Mara v007       │ Character sheet  [sheet]                 │ model: ... limit 4 of 5    │
│ Hero v004       │ Turnaround [front][3/4*][side][back]     │ img1 Mara 3/4              │
│ Supply Room     │ Expressions [tense*][neutral][angry] pal │ img2 Mara tense            │
│ Mop bucket !    │ auto-pick note                           │ img3 Hero side             │
│ + add asset     │                                          │ img4 style frame           │
│ new version?    │                                          │ prompt additions           │
│                 │                                          │ provenance list            │
└─────────────────┴──────────────────────────────────────────┴────────────────────────────┘
```

Key interactions
- Files are grouped by role tag. Tags come from file names and can be corrected.
- Auto-pick chooses the views for the shot; any hand change is marked.
- Versions are pinned. If an asset has a newer version, the dialog shows it and you choose when to update.
- Missing designs show a warning with a button that asks the Producer to request them from the concept role.
