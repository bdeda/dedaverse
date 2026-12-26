# Sketching over plates, and out-of-date work

Implemented in `src/deda/plugins/storyboard/`. Tests: `tests/test_storyboard_{sketch,revisions,window}.py`.

## Opening the tool

- In Dedaverse: add a service named `storyboard` to the project and double-click its tile.
- On its own: `python -m deda.plugins.storyboard [path/to/SQ010_edit_cut_v001.json]`.

The cut must be in its sequence's `edit` folder. Making one from a script is in
[NEW_CUT.md](NEW_CUT.md); playing and editing it is in [PLAYBACK_AND_EDITING.md](PLAYBACK_AND_EDITING.md).

## Drawing

- The plate is locked at the bottom. Sketch and image layers sit above it and can be renamed (double-click), hidden,
  faded, moved, resized, reordered and deleted.
- `B` brush, `E` eraser, `V` move, `F` hides the side panels. Pen pressure changes the line width.
- The eraser clears only the selected layer.
- While a plate is showing, undo and redo cover every stroke and layer change, 100 steps per plate. A slider drag is one step. Sketches in
  progress are kept while you change plates, but only in memory: closing the window asks first.
- An image from outside the project is copied to the shot's `boards` folder as `<shot>_boards_ref-<name>_v###`.

## Saving a plate version

**Save as new plate version** flattens the visible layers and writes, without overwriting anything:

```
SH0040/boards/SH0040_boards_a_v005.png     the flattened plate
SH0040/boards/SH0040_boards_a_v005.json    its layers, and the image they were drawn over
```

The shot then uses the new version, as a `draft`: an approval belongs to the image that was approved. The cut itself
changes in memory until **Save cut version** writes the next `_v###` cut. **Undo cut change** points the shot back at
the earlier plate; the files stay on disk. **Reopen layers** continues from the saved layers.

## Out-of-date work

`record_inputs` stores what a blockout or take was made from. `out_of_date` then reports a take when:

| Reason | Meaning |
|--------|---------|
| `version` | The shot now uses another version of a plate, reference or blockout in the take's `inputs`. |
| `length` | The shot's length differs from the take's `shot_frames`. |
| `blockout` | The blockout the take was made from is itself out of date. |

- Nothing is rebuilt automatically, so a change never spends GPU time without being asked.
- **Keep as it is** (`keep_take`) silences the current reasons. The take is reported again when something else changes.
- `edit_impact(before, after)` says what a proposed edit would leave out of date and which shots it would move, so an
  agent proposal can show its effect before it is accepted. No UI uses it yet.

Limits: a take with no recorded inputs is never reported, and a plate added to a shot later is not noticed. The steps
that create blockouts and takes (phases 5 and 6) must call `record_inputs`.
