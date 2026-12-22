# 0051 — Speak while Claude writes, one unbroken stream, words with the voice

Date: 2026-12-22. Manav: "laggy ... the sentence is shown way before and the voice is pretty broken, delayed, and probably the
animation is also making it a little laggy." Measured on his hub and laptop the same day:

| What he noticed | Cause | Measured |
|---|---|---|
| Delayed | the first piece was only sent once Claude had written the whole reply | first sound 4.1 to 6.2 s |
| Broken | the laptop opened and closed the speaker for each of 6-7 pieces | about 0.4 s of nothing at every join |
| Words way before | the whole text was shown at the first sound | up to 40 s ahead of the voice |
| Animation | ~4,000 stamps a frame over the full screen, on the processor that makes the voice | 80% of a core while speaking (test machine) |

## Now
- `_Live` (`nova/hub/talk.py`): a device that says `live: true` gets the first piece as soon as it can't change, and asks for the next
  until told it was the last. Before a tool that takes a moment NOVA says so ("Checking your calendar."), once, unless Claude already
  wrote something; before a quick one it says nothing.
- `Speaker` (`nova/ears.py`): one open stream per reply; quiet is played while the next piece is made. `shape()` gives each piece the
  pause its punctuation asks for.
- The laptop reports the piece being heard (`/v1/link/playing`, id, number and seconds only). The page brings the words in over that time.
- Animation: the sky painted once, the nova's shell once as three layers; a frame turns those in a canvas the size of the nova and then
  sleeps. 7.6% of a core while speaking. The day view is worked out every 5 s, not at every request.
- Cutting in with NOVA's name or the key while Claude is still writing starts the new question. The conversation's minute starts when
  the voice ends.

The phone page and phone calls keep the older way. An older laptop helper or hub on the other end still works, without the gains.

Tests: `tests/test_live_speech.py`.
