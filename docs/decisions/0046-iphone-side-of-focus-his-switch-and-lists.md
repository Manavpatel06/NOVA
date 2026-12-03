# 0046 — The iPhone's side of focus, the morning rule, his switch and his lists, alerts out loud

Date: 2026-12-03. Status: built and tested here; needs `nova-hub update`, the laptop helper restarted, and one
Shortcuts automation made by him on the iPhone (`docs/IPHONE_SHORTCUT.md`). Nothing here has run on his phone yet.
Route step 5, second half. ADR 0043 listed these four as "not built".

## The iPhone tells the hub; the hub answers one line (`nova/hub/pocket.py`)
NOVA cannot see the iPhone, and iOS gives no app that could. Shortcuts can: an automation "when Instagram is
opened" sends `POST /v1/iphone/opened {"app": "instagram"}` to the hub and gets back `{"say": "...", "count": n}`.
With a line, the shortcut shows it and goes to the home screen; with an empty one the app just opens.

- **Who may call it:** it is one of the owner-only `/v1` calls (the Tailscale login header and the host check),
  so only his own devices on his tailnet. No token is typed into the phone.
- **What the hub takes from it:** `app`, and only if it is a short plain name (letters, digits, spaces, at most 24
  characters); anything else counts as an unnamed app. The name is used in the line and as a key in the day's
  count. It never chooses an action: a test sends instructions as the name and asserts the session stays on and
  none of the words reach the line or the files.
- **During a focus session:** "Instagram can wait. 20 minutes left on the lab report.", then "Second time this
  session...", then "That's 3 times this session...". The count is kept with the session and said in the wrap-up
  ("You reached for your phone 3 times."). YouTube and Vimeo are left alone when he has said videos are for the work.
- **Counts:** per app per day, kept two weeks in `data/pocket.json` (mode 600), at most 20 names a day.
  `phone_opens` (READ): "how many times did I open Instagram today?". `/v1/health` and `nova-hub doctor` say how
  many times the phone reached the hub today, which is how he checks the automation works.
- `nova-hub iphone` prints the steps with the hub's own address filled in (the tailnet name stays off GitHub).

## The morning rule (off until he turns it on)
`morning_rule` (ACT): "Nova, turn on the morning rule". Between 4 am and noon, until one task on his list is done
that day, the apps in the automation get "Morning rule: one task first. You have 3 tasks open." and the bounce.
- It never holds him with nothing to do: no open tasks, or a task list that cannot be read, means no line.
- "Skip the morning rule today" is for that day only.
- A focus session's line comes first when both apply.
"Tasks first" rather than "briefing first": a task done is something the hub can check; having listened is not.

## His switch for the laptop's look (`FocusPrefs`, `data/focus_prefs.json`)
The plan's rule is that drift watching is opt-in with an off switch. Starting a focus session is the opt-in; the
switch was missing. `focus_watching` (ACT): "Nova, stop watching my screen". The hub then tells the laptop
`focus: false` even during sessions, so the watcher never starts; sessions only keep time and NOVA says so when
one starts. The laptop is told at once (`kick`), not at its next check-in.

## His own lists
`focus_list` (ACT): "Discord is fine during focus", "count LinkedIn as a distraction", "forget what I said about
Discord". A word is one or two plain words, 30 of each kind at most. They are kept on the hub and handed to the
laptop with the check-in, only while a session is on and he allows looking. The watcher looks for them as whole
words in the app's name and the window title, and they win over NOVA's built-in lists (fine wins a tie). The
direction matters: his words go hub -> laptop; titles, sites and app names still never go laptop -> hub (the
existing test still asserts the report is numbers only). The laptop takes the list only if it is a list of short
strings.

## Reminders and the briefing out loud (off until he asks)
`speak_alerts` (ACT): "Nova, say my reminders out loud". When on and the laptop helper is there, a reminder that
comes due is also said on the laptop ("Reminder: call the bank") with `announce` from ADR 0043, and so is "Your
morning briefing is ready"; the conversation is open afterwards, so "brief me" needs no "Nova". The phone alert is
sent either way. A reminder is said once even if the phone alert has to be retried; a late one (the hub was off
when it was due) is not said. Off by default because his laptop goes to class with him.

## Not widened
None of the five new skills is on ADR 0042's own-words list (`own_words is None`, asserted): after NOVA has read
outside text in a turn they ask for "Nova, confirm" like any other action. Adding to that list is his call.

## Still not built
A drift nudge outside focus sessions. The laptop would have to look all day, so it stays unbuilt until he asks.

## Tests
`tests/test_hub_pocket.py` (48): the app name filter; counting and the two-week window; a broken file; lines and
the wrap-up count in a session; videos; hostile text as the name; the morning rule's hours, lifting, skipping and
failing open; the owner check through the real listener (nobody and a stranger get 403 and nothing is counted);
the switch; his lists on the hub, on the check-in and in the watcher; the out-loud setting and a reminder said
once, not when late, and never holding up the phone alert.
