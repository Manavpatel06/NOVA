# 0039 — Background loops and a task list

Date: 2026-11-29. Status: built; not yet run on the hub. Route step 3 (the "what's waiting?" tray comes with step 4).

From the reels: "the products don't make the agent, the loops do" (OpenJarvis's morning digest, the ring app's task
list). Until now NOVA only answered; its one background job was the warnings (battery, heat, a Canvas count).

## Task list (`nova/hub/tasks.py`)
One list NOVA owns: `data/memory/tasks.txt` in todo.txt form, inside the memory folder so it is backed up and
readable anywhere. Skills `add_task` (ACT), `list_tasks` (READ), `finish_task` (ACT; asks when two tasks match,
never guesses). Due dates as said: today, tomorrow, a weekday, or a date. Timed nudges stay with `remind_me`.

## Loops (`nova/hub/loops.py`)
A loop is a name, a time, the days it runs and what to prepare, in `data/loops.json`. Once a minute (its own
thread) the hub runs the loops that are due: one ordinary turn of NOVA's brain with the request, on a
`LoopChannel`, which is the command check's dry-run switch: **read-only skills really run; anything that would
change something is written down, not done**. A loop cannot send, create, remember or change anything; that is
enforced by the same code path that is already tested for dry runs, not by the prompt.

- What a loop prepared stays on the hub (`data/loop_results.json`, 0600). The iPhone alert says only "Your
  morning briefing is ready. Say: Nova, brief me." No subject, name or event goes through Apple.
- `briefing` (READ, `untrusted_output` since it carries email subjects and titles) reads it out for six hours. Asked
  before anything is prepared, it tells NOVA to gather it in the turn it is already in (a second turn inside the
  first would wait on itself).
- A loop that fails is tried again each minute for four hours, then waits for tomorrow; it tells nobody it failed
  (the reason is in `nova-hub doctor`).
- `add_loop`, `list_loops`, `remove_loop` by voice. The morning briefing exists from the first start at
  `hub.heads_up_hour` (8:00), covers calendar, Canvas, important email, weather and tasks, and replaces the Canvas
  count alert so there is one alert in the morning.

## Decided against
- **APScheduler** (named on the map): the schedules here are "at HH:MM on these days", checked once a minute by a
  loop the hub already runs. A scheduler library would be a download on the hub for nothing it needs yet.
- **pytodotxt**: the todo.txt lines used are three fields; a dependency would need a download too.
- Putting content in the alert, speaking unasked in the room, or phoning him with it: private text through Apple,
  noise at 8 am, and his Twilio trial minutes. He asks for it instead.

## Cost
One brain turn per loop run (the briefing: a handful of look-ups), on the API credit: a few cents a day.
