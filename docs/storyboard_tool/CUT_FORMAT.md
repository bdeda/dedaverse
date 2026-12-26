# Cut file format and timeline rules (phase 1)

Implemented in `src/deda/plugins/storyboard/`. Tests: `tests/test_storyboard_*.py`.

## Where files live

```
{project_root}/Sequences/SQ010/edit/SQ010_edit_cut_v012.json     the cut (numbered versions, never overwritten)
{project_root}/Sequences/SQ010/audio/SQ010_audio_door_v001.wav   sound files added from outside the project
{project_root}/Sequences/SQ010/SH0040/boards/                    plates
{project_root}/Sequences/SQ010/SH0040/previz/                    blockout
{project_root}/Sequences/SQ010/SH0040/final/                     final takes
```

Media paths inside the cut are relative to the project root, use `/`, and may not contain `..`, a drive, or a
leading slash. `validate_cut` reports violations and `resolve_media_path` refuses them.

`save_cut` writes a working copy (atomic replace). `save_new_version` writes the next `_v###` file and fails rather
than overwrite.

## File shape

`schema` is `1`. Files with a newer schema are refused. Unknown optional fields are ignored on read.

Abbreviated example (each shot also has `description`, `stage_active`, `takes`, `refs`, `assets`, `notes`):

```json
{
  "schema": 1, "sequence": "SQ010", "fps": 24.0, "width": 1920, "height": 1080, "version": 1,
  "script_digest": "",
  "shots": [
    {"id": "SH0010", "duration": 48,
     "plates": [{"id": "plate_1", "file": "Sequences/SQ010/SH0010/boards/SH0010_boards_a_v001.png",
                 "version": 1, "start": 0, "role": "key", "status": "draft",
                 "move": {"kind": "none", "start_rect": [0, 0, 1, 1], "end_rect": [0, 0, 1, 1], "curve": "linear"}}],
     "transition_in": {"kind": "cut", "frames": 0, "curve": "linear", "params": {}},
     "script_scene": "S01", "script_lines": ["S01-L001"], "blockout": null},
    {"id": "SH0020", "duration": 72, "plates": [],
     "transition_in": {"kind": "dissolve", "frames": 12, "curve": "ease_in_out", "params": {}}}
  ],
  "audio": []
}
```

## Timeline rules

- Times are integer frames. Shots are back to back, so changing a shot's length ripples the rest.
- A plate plays from its `start` until the next plate starts, or the end of the shot. Rejected plates do not play.
- A camera move is a start and end crop rectangle `(x, y, w, h)` in 0 to 1 image coordinates, eased across the plate's hold.
- A **durational transition** (`dissolve`, `dip`, `wipe`, `push`) is centred on the cut: `frames // 2` frames of the
  outgoing shot's tail and the rest of the incoming shot's head. Shot lengths do not change. Frame `k` of an `f` frame
  transition has mix `(k + 1) / (f + 1)` before easing. `cut` and `match` are instant (`frames == 0`).
- The longest transition a cut allows depends on both neighbours' lengths and their own transitions
  (`max_transition_frames`). Edits that make a transition not fit shorten it, or turn it into a cut, and report which shots.
- The first shot cannot have a durational transition.
- Stage shown per shot (`resolve_stage`): `best` is the highest of final (a picked take), blockout (not rejected),
  boards (a playing plate). A named stage falls back downward only.
- Split and merge refuse shots that have a blockout or takes, so generated work is never dropped silently.

## Takes and what they were made from

A take has two optional fields besides `inputs`: `shot_frames` (the shot's length when it was made) and `kept` (changes
a person accepted without rebuilding). Files without them still load, so `schema` stays `1`. The rules are in
[SKETCHING.md](SKETCHING.md#out-of-date-work).

## Script parsing

`parse_script` reads Fountain or plain text. Scenes get ids `S01`, `S02` ... and lines `S01-L001` ... The digest of the
source text is stored in the cut so a changed script can be noticed. `cut_from_script` makes one rough shot per scene
(`SH0010`, `SH0020` ... in steps of 10) with a duration estimated from word counts. It is a starting point for the
breakdown agent, not a substitute for it.
