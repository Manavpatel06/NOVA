# 0050 — A screen that tells him something, and a NOVA that speaks first

Date: 2026-12-22. Manav, after a drawing of today's face beside a proposed one: "make NOVA as you want, even the functionality".

- **Resting:** the nova moves to the corner and the day takes the screen (`nova/hub/day.py`): one line ("Nothing needs you until
  2:00."), what is waiting, and today in order from Google Calendar (all accounts), Canvas and reminders. Read every ten minutes. With
  no calendar, or in a focus session, the big nova stays.
- **Working:** each step as it happens (`Face.step`), the seconds, and how to stop.
- **Asking:** the message itself, and the words that approve it. **Finished:** the answer with its last steps for 25 seconds.
- Titles, messages and button names are outside text: the page sets them as text, never markup.
- **"Stop" by voice while NOVA works:** the laptop passes on sentences of three seconds or less while it waits; the hub ignores them
  unless they mean stop. What was already done stays done.
- **Heads-up:** ten minutes before a calendar entry, once, on the phone (and aloud if he turned alerts aloud on). `heads_up` turns it off.
- **"What did you do?"** lists the last day's actions (memory only, gone after a restart).
- **Learning** (`nova/hub/learn.py`): the brain saved one fact in three weeks. Now, after a turn, a sentence of his about himself gets
  its own small question to Claude. Only his sentence is sent; health, money, religion, politics, legal and password talk is left out
  before that; 60% of the fact must be his words.
- A conversation lasts half an hour instead of ten minutes, on every device: the laptop, phone page and calls already shared it.

Not built: a page of everything NOVA knows (asking "what do you know about me" works), and echo cancelling for the hub's own mic.
