# 0036 — Hold a key to talk, and `nova-hub doctor`

Date: 2026-11-29. Status: built, not yet tried by Manav. Route step 1 (project doc `claude/nova-reels-plan.md`).

## Hold a key to talk
From the Atticus reel: hold a shortcut and talk. While the talk key is held on the laptop, what its mic hears is
for NOVA: no "Nova", no conversation judge, no confidence gate (the hub still drops silence and NOVA's own echo).
It also ends the "random pickups" problem for anyone who prefers it to the open mic.

- `hub.talk_key` (default `"right ctrl"`; `"ctrl+alt+space"`, `"f9"`...; `""` = off).
- NOVA Link asks Windows whether the key is down (`GetAsyncKeyState`, a few times a second, inside the mic loop).
  No keyboard hook, no driver, nothing installed, and no key press is recorded or passed on. The map named pynput;
  this needs no install and no new dependency, so it was chosen instead.
- `Ears.frame`: key down -> collect the sound (30 s cap) and bypass the speech detector; key up -> send it with
  `"addressed": true` (0.3 s minimum, so a slip sends nothing). Nothing is collected while NOVA is busy or the hub is away.
- Hub: `Talk.hear` passes `addressed` to `hear_text`, which treats the sentence as a request ("talk key held" in
  `nova-hub heard`). The flag only does what saying "Nova" does; every request still goes through the permission
  ladder, and CONFIRM still needs "Nova, confirm".

## `nova-hub doctor`
`status`, then what NOVA noticed going wrong since it last started: which brain is ready and which answered last,
connected apps, the last phone request, and recent problems. `nova/problems.py` keeps the last 20 warnings/errors
(every `nova.*` log record at WARNING or above, plus skills that said they couldn't) as a kind, a short reason and a
time; long digit runs and key-like strings are masked and the text is cut at 140 characters. `/v1/health` (owner
only) carries `problems`, `brains` and `brain_last`, so a failure can be diagnosed without reading the log.

Why now: on 2026-11-29 the command check dropped from 57/62 to 34/62 with no visible error; the API brain had
stopped answering and the fallback wasn't being offered the skills. Nothing surfaced that.
