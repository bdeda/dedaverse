# Starting a cut

Implemented in `src/deda/plugins/storyboard/_new_cut.py` and `_new_cut_dialog.py`. Tests:
`tests/test_storyboard_new_cut.py`.

## From a script

"New cut..." (`Ctrl+N`) asks for a script, the project folder, a sequence name, the frame rate and the frame size.

- It reads Fountain or plain text (`.fountain`, `.spmd`, `.txt`, `.md`). Export Final Draft, Word and PDF scripts to one
  of these first.
- **Each scene becomes one shot**, named `SH0010`, `SH0020` and so on, timed from its words (dialogue at 2.5 words a
  second, action at 3). A script without scene headings gives one shot. Split and retime shots on the timeline.
- The dialog shows the number of shots and the length before anything is written.
- The cut is saved as `Sequences/<sequence>/edit/<sequence>_edit_cut_v001.json` and opened. A sequence that already has
  a cut is refused, so nothing is replaced.
- The script is read where it is and is not copied. The cut keeps a digest of its text.

## Plates from existing images

"Add images to SH0010..." under the list of shots adds images to the shot at the playhead. Click a shot to go to it.

- Images are added in the order of their names, with `board_2` before `board_10`, as one undo step.
- In a shot without plates they share its time evenly. Otherwise they share the time of its last plate, so earlier
  timing is kept. Drag the edges on the timeline to change it.
- An image inside the project is used where it is. Any other is copied to the shot's `boards` folder under a name that
  is not used there yet. Undo removes the plates from the cut but leaves the copies on disk.
- If one image cannot be read, or there is less than one frame for each plate, none are added.
