# 0048 — His files by voice

Date: 2026-12-21. Status: built and run on the real laptop, by calling the skills directly.

`nova/skills/files.py`: list, read (text, code, Word), write and edit (.txt, .md, .csv), move (one or a pattern), rename, new
folder, tidy by type, delete to the Recycle Bin, undo.

- Only his own folders and the drive his work is on, checked with realpath on both ends at the moment of the change; never
  NOVA's own folder, hidden or system folders, or the network.
- Nothing is overwritten (" (2)" instead), nothing becomes a program or script, edits keep a copy, and "undo that" reverses
  the last change. Delete is CONFIRM and only ever the Recycle Bin; the question names the file that was really found.
- File names and contents are outside text (rule 2): after listing or reading, NOVA's own proposals need "Nova, confirm".
  `tidy_folder` returns counts and never names, so "clean up my downloads" is one step with no question.
- None of these is on the own-words list of ADR 0042. PDFs can be opened but not read yet (needs a library).

Tests: `tests/test_files_skill.py`.
