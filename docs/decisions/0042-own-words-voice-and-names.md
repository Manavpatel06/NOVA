# 0042 — No questions for what he asked in his own words; the British voice; names said right

Date: 2026-11-30. Status: built and tested here; needs `nova-hub update`.

Manav, 30 Nov: NOVA asks to confirm every time it remembers something, and for reminders and small tasks; that
should be automatic and fast (forgetting may still ask). And the voice says his name wrong; change the accent.

## Why it kept asking
After NOVA reads outside text (mail, calendar, Canvas, the briefing, the tray, a web search) every action its brain
proposes is raised to "Nova, confirm" for the next eight exchanges (the provenance floor: CLAUDE.md rule 2,
`SkillSpec.invoke`). He reads mail and calendar all day, so nearly every reminder, task and remembered fact asked.

## The rule now (`nova/security/ownwords.py`, `OwnWords` on a skill)
For a few small, undoable actions the floor is not applied when **the sentence he just said asked for it**:
- most of the words that would be stored (60%) are in his sentence, or
- he named that kind of thing (a cue word: remind, timer, list, task, log, done...) and at least a third of the
  words are his.

"The sentence he just said" means his last few sentences on the same device (up to five, from the last ten
minutes; added 2 Dec 2026): he often says what in one sentence and "remind me" in the next, and a reminder and
a task for a meeting he had just described were held for "Nova, confirm". Only his own sentences count, never
NOVA's replies or outside text.

Skills that carry it: `remember` (no cue word: "remember" must not let an email choose the fact), `remind_me`,
`set_timer`, `add_task`, `finish_task`, `log_it`. A reminder that phones him or rings as urgent still needs him to
have said "call" or "urgent". The call is audited with its origin as before.

Unchanged: `forget`, cancelling reminders, loops, anything on the laptop, drafts, calendar changes, and every
action whose words came from outside text. "Remind me about that" (where that is an email) still asks, because
the reminder's words would be the email's. An email saying "remember that..." or "add a task..." fails both
tests. This is a deliberate, owner-made exception to rule 2, recorded there.

The brain is also told never to ask whether to remember something and not to announce that it did.

## The voice and names (`nova/hub/saying.py`, `nova/hub/voice.py`)
- Measured on the laptop: Kokoro read "Manav" as /mænæv/. A different voice would not change that: the voice gives
  the accent, the sounds come from the spelling. So words can be swapped for a sound-spelling on their way to the
  voice only (`say_as`): "Manav" -> "Mahnuv" (/mɑːnʌv/) is built in; "Nova, say Priya like pree-ya" (`say_like`) adds
  more. The face, journal and memory keep the real spelling.
- He heard six samples (American woman, two Indian women, two Indian men, British woman) and chose the **British
  woman** (`bf_emma`, sounds worked out as British English). That is now `tts.voice`; he confirmed the name sounds
  right in it.
- `change_voice` by voice ("Nova, use the Indian voice", "go back to your old voice"): kept in `data/saying.json`
  on the hub, effective at once.

## Tests
`tests/test_own_words.py` (17): his own facts, reminders and tasks pass; words from an email don't; the real ladder
end to end after outside text (his fact saved with no question; an email's fact still asks; forget still asks).
`tests/test_hub_saying.py` (21): whole-word swaps, teaching and unteaching, voices by name, a damaged file, the
voice receiving the sound-spelling and the British language, changing voice live.
