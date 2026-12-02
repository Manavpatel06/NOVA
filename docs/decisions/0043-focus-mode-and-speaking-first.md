# 0043 — Focus mode, and NOVA speaking first

Date: 2026-11-30. Status: built and tested here; needs `nova-hub update` (the laptop helper is restarted by me).
Route step 5, first half. From the reels: Atticus's focus mode, the ring that turns red when you doomscroll.

## Focus mode
"Nova, focus for 45 minutes on the lab report." The hub keeps the session (`nova/hub/focus.py`, `data/focus.json`):
how long, on what, and how much of it was on task. Skills: `start_focus` (ACT), `stop_focus` (ACT), `focus_status`
(READ). At the end NOVA says how it went and writes the on-task minutes in the habit log as "focus".

**What the laptop looks at, and what leaves it** (`nova/focus_watch.py`, inside NOVA Link):
- Only while the hub says a session is on, every 5 seconds: the window in front, and how long since a key or the
  mouse moved.
- It decides there: `off` (Instagram, Reddit, X, TikTok, Netflix, Twitch... in a browser tab; Discord, WhatsApp,
  Telegram, Steam as apps; YouTube unless the title is plainly study: lecture, tutorial, course, CSE...), `away`
  (nothing touched for two minutes), otherwise `work`.
- With each check-in the hub gets three numbers: seconds of work, off and away. No window title, site or app name
  ever leaves the laptop. A test asserts the title is in neither the report nor the hub's file.

**Nudges:** three minutes off task in a row and NOVA says so; not again for five minutes; four at most in a
session, each worded differently, the last one asking whether to stop. Getting back to work resets it; being away
counts neither way. The hub's face shows a ring for the session, red after a minute off task.

**Confirmations (Manav, 30 Nov, after trying the idea):** starting a session is on the own-words list of ADR 0042
(cue words: focus, pomodoro, concentrate), so it needs no "Nova, confirm" after NOVA has read mail. Ending one
early is asked about instead: with more than a minute left `stop_focus` does not stop; it returns "You've got 20
minutes left on the lab report. End it now?" and only ends the session when called again after a *new* sentence
from him (within 90 seconds). NOVA's brain calling it twice in one turn does not end the session. A plain "yes"
is enough; time running out needs no question.

**The face after an update (2 Dec):** the ring never showed on the hub's screen because the face app had kept
the page from before the update (it only reloads when a load fails). The face state now carries a `build` that
is new each time the hub starts, and the page reloads itself when it changes. A screen still showing a page
from before this change needs one `nova-hub face restart`.

## NOVA speaking first (`Talk.announce`, link job kind `say`, `Ears.say`)
Until now NOVA only spoke in answer to something. A nudge has to be said unasked, so:
- the hub makes the voice for a line (the usual pieces) and gives the laptop a `say` job naming it;
- the laptop fetches and plays the pieces like any reply (so he can cut in on it);
- it is refused, not queued, while he is being heard or answered or has just cut NOVA off; then the line goes to
  his iPhone as an alert instead;
- afterwards the conversation is open, so "give me five more minutes" needs no "Nova".
The say job carries no text and runs no skill: only the id of sound the hub already made.

Check-ins (`Devices.poll`) gained two generic hooks, `on_poll` (what a device reports) and `extra` (what it is
told), and `kick` (answer a waiting check-in now), so the laptop starts looking within a second of a session starting.

## Not built (the rest of step 5)
- The iPhone side: a Shortcuts automation that tells the hub when a distracting app opens, and the "nothing
  before the briefing" morning rule. It needs him to make the automation on the phone.
- A gentle drift nudge outside focus sessions (off by design until he asks: the laptop would have to look all day).
- Teaching the list by voice ("YouTube is fine during focus").
- Reminders and the briefing said out loud on the laptop with the same `announce` (easy now; not wired).

## Tests
`tests/test_hub_focus.py` (39): what counts as drifting; the watcher hands over numbers only and looks only during a
session; session arithmetic, nudges, restart, bad reports; the skills; the check-in hooks and `kick`; `announce`
taken, refused and never over him; and the whole path: off-task check-ins -> the hub -> the line played on a
stand-in laptop.
