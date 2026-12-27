# 0052 — NOVA recovers, understands, learns and looks ahead

Date: 2026-12-27. Manav: "continue with the updates to make it more intelligent and more towards my vision and your vision."

What the hub's own records showed first: it had restarted on 25 December before its network was up, Google failed its only try, and
for two days there was no mail or calendar while the screen said "Nothing on today." Three reminders in a row had failed: "Friday",
"next week" and "January 5th" were not times NOVA knew. It had saved one fact about him in a month.

- **Connected apps come back by themselves** (`Connectors.tend`): one that failed or died is tried again after 30 s, 1, 2, 5, then
  every 10 minutes. After half an hour he is told, once a day; also when Google wants a new sign-in.
- **It says when it can't see.** The brain is told which app is away; the screen says "I can't see your calendar right now".
- **Any day he names** (`nova/when.py`): weekdays, dates, "in two weeks", parts of the day, "half past nine". A day without a time
  means 9 am, and the reply always says the time that was set. Tasks use the same days. A phrase it can't read is still None.
- **One reminder or task can be moved or dropped** (`move_reminder`, `cancel_reminders(which)`, `change_task`). Before, cancelling
  one reminder cancelled them all.
- **Follow-ups remember what was looked up.** The last two exchanges keep a short copy of the tool results, so "what did the second
  one say?" works. They are marked as information, and the exchange stays tainted: actions after it keep the rules of ADR 0049.
- **Corrections become lessons** (`learn.lesson`): "no, I meant the school one" is kept as how he wants it done. Only his own two
  sentences are read, half of the lesson must be his words, and one about confirming, sending, buying, deleting or signing in is
  dropped. Lessons are text for the brain; the ladder doesn't read them.
- **Yesterday is read once** after midnight for lasting facts (`learn.Daily`): his sentences only, private ones left out first.
- **The look ahead** (a loop, 13:00): calendar, Canvas, tasks, reminders and mail thought about together, for the ONE thing he would
  want raised. It stays silent otherwise. The phone alert says only that there is something; the screen shows it; it is said aloud
  only if he turned alerts aloud on. "Stop the look ahead" removes it for good.
