# Playing and editing a cut

Implemented in `src/deda/plugins/storyboard/`. Tests: `tests/test_storyboard_{audio,playback,timeline_view,window}.py`.

The centre of the window shows either the plate being drawn on or the frame at the playhead. Choosing a plate or a
drawing tool shows the plate; playing, scrubbing or editing shows the cut. **Undo and redo act on whichever is
showing**: strokes, or edits of the cut. "Undo cut change" always acts on the cut.

## Playing

| Key | Action |
|-----|--------|
| `Space` | Play or stop |
| `,` `.` | One frame back or forward |
| `PgUp` `PgDown` | Previous or next cut point |

- Play once, loop the shot, or loop the whole cut.
- "Show best available" plays final, then blockout, then boards for each shot. A clip that cannot be read falls back to
  the next stage down. A sketch in progress is shown before it is saved.
- Transitions: `dissolve`, `dip` (`params.color`), `wipe` and `push` (`params.direction`: `left`, `right`, `top`,
  `bottom`). Camera moves on plates are played.

The wall clock decides which frame is due. A slow computer skips frames; it does not slow down or drift from the sound.

## Editing on the timeline

| Drag | Result |
|------|--------|
| Shot, right edge | Changes its length; later shots move |
| Shot, right edge, with Alt | Moves only that cut; the total stays the same |
| Shot | Changes the order |
| Edge between two plates | Changes when the later plate starts |
| Sound | Moves it |
| Sound, either edge | Trims it |

Edges snap to cuts and the playhead unless Shift is held. Escape cancels a drag. Ctrl and the wheel zoom. Every drag is
one undo step. The Edit panel sets length and transition by value, splits a shot at the playhead and merges it with the
next. Splitting and merging are refused for a shot with a blockout or takes, so generated work is not lost.

Retiming a shot marks its blockout and takes as out of date ([SKETCHING.md](SKETCHING.md#out-of-date-work)).

## Sound

- "Add sound" puts a file at the playhead as dialogue, effects or music. A file from outside the project is copied to
  the sequence's `audio` folder.
- **Dialogue and effects follow the shot they start in** when shots are retimed or reordered. Music stays put. The
  checkbox above the timeline turns this off.
- WAV, MP3, FLAC, OGG, M4A, AAC and AIFF, as far as Qt can decode them. Everything is mixed to 48 kHz stereo. Levels run
  from -60 to +12 dB, and a mix that is too loud is clipped.
- With no audio device the cut plays silently and the status bar says so. The same happens where QtMultimedia cannot
  be loaded; everything except sound and video clips still works. On Ubuntu and Debian it needs the `libva-drm2` and
  `libpulse0` packages.

## Limits

- Sound inside a blockout or take's video file is not played.
- Video is read a frame at a time, which kept up with 1280 x 720 at 24 fps in testing. Larger clips may skip frames.
- Decoded sound is kept in memory, about 11 MB a minute.
- There is no scrubbing sound and no correction for a device with a long delay, such as Bluetooth headphones.
