# 0040 — Your day: the "what's waiting?" tray, inbox triage, wrap and review, quick logs

Date: 2026-11-30. Status: built; not yet run on the hub. Route step 4.

From the reels: the assistant that "handles the inbox while you sleep" (Atticus, OpenJarvis). NOVA will not act on
email by itself: an email is outside text, and outside text may never choose or fill in an action (CLAUDE.md rule 2).
So the loop prepares, and Manav decides.

## The tray (`nova/hub/tray.py`)
A loop already cannot do anything (ADR 0039): what it tries is written down on its `LoopChannel`, not run. For a
loop marked `stage`, the hub now keeps those attempts in `data/tray.json` (0600, hub only) instead of dropping them.

- Only three kinds are kept: a draft (a connector tool with "draft" in its name; NOVA has no send tool), `add_task`
  and `remind_me`. Anything else the loop tried is dropped, whatever an email told it to do.
- At most 12 items, long fields cut at 600 characters, the same proposal kept once, gone after 7 days.
- `whats_waiting` (READ, `untrusted_output`) reads the tray out. Nothing in it has happened.
- **There is no "approve" path.** To do an item, Manav says so and NOVA makes the same call again in his live turn.
  Because `whats_waiting` is outside text, that call goes through the ladder as any action after outside text does:
  it needs "Nova, confirm", and the confirm line says what will be done. The tray remembers proposals; it cannot
  run them.
- `clear_waiting` (ACT) removes one item or all of them.

## Inbox triage (`nova/hub/loops.py`)
One built-in loop, `inbox triage`, a quarter of an hour before the briefing: unread email from the last day on
both accounts; a short draft reply where a person needs one, a task where something has a date; five things at
most. It is made once (when Google is connected) and stays removed if Manav removes it. It announces nothing; the
morning briefing now also says how many things are waiting.

Only this loop stages. A loop made by voice never does (`add_loop` cannot set the flag), so "every evening draft
replies to everything" still only looks things up.

## Quick logs (`nova/hub/quicklog.py`)
"Nova, log gym", "log three glasses of water": one line in `data/memory/log.jsonl` (when, what, a number if given).
"How's my gym this week" counts them back (`show_log`, READ). Money is refused unless `hub.log_money` is turned on
in the config; passwords, PINs and long numbers are refused always, by the same check memory uses.

## The rest of the day
- **Evening wrap** and **weekly review** are ready-made loops, off until asked for: "Nova, turn on the evening wrap"
  (9 pm daily: what got done, what is left, tomorrow's first thing) and "turn on the weekly review" (Sunday 6 pm:
  the week from the log, what slipped, three things for next week). `add_loop` needs only the name for these; a
  time or days he gives wins. Like every loop they only look things up.
- **"What should I do now?"** (`what_now`, READ): his open tasks and the tray count, and it tells NOVA to check the
  rest of today's calendar and Canvas before naming one thing.

## Not built
- The tray does not show the draft's body by voice (it would be long); the draft itself is in Gmail's Drafts once
  he says to make it.

## Tests
`tests/test_hub_tray.py`: what is kept and dropped; a damaged tray file; a real assistant turn on a loop channel
where the look-up runs and the draft and task do not; triage made once and not brought back; only the staging loop
gets the staging wording; money and secrets refused.
