# 0041 — Cutting in, a voice that starts sooner, and replies that sound like a person

Date: 2026-11-30. Status: built and tested here; needs `nova-hub update` and a try by ear. Route step 8 ("interruptions"), brought forward.

Manav, 30 Nov: the replies "feel like AI", he wants to stop NOVA by talking, and "the face shows the sentence, but the voice takes time".

## What was measured first
- `scripts/voice_timing.py` against the hub: the Kokoro voice needs about 0.3 s + 0.03 s per character, a little under half
  the time the words take to say. The first piece of a reply was 60-90 characters, so 2-2.6 s of silence after Claude
  had already answered ("tell me a joke": think 1.0 s, voice 2.6 s).
- `scripts/echo_test.py` on the laptop: NOVA's voice played at -22 dB arrives in the laptop mic at -88 dB (10 dB over
  the room) and the speech detector never fires on it. His laptop mic does not hear NOVA; no echo canceller is
  needed there. (pyaec/speexdsp was tried and is not used. With no echo to cancel it could not be validated, and
  it needs the play-to-mic delay, about half a second on this laptop, which cannot be measured without an echo.)

## The voice starts sooner (`nova/hub/talk.py`)
- `split_speech` cuts a reply at clauses (after , ; : . ! ? and before a dash, not inside "9 a.m." or "Dr. Rao").
  The first piece is one short clause (30 characters at most when the text allows), and each later piece may be about
  twice the last (`GROW`), since it is made while the earlier one plays. Bigger pieces end at a sentence end.
- A reply that opens with a long clause and no comma ("Your calendar is clear tomorrow on both your personal and
  school accounts.") is cut once, before the first small word a person could pause at (on, and, because...), and
  that opening is voiced with a comma so it sounds unfinished rather than ended. Only the opening, only when over 50
  characters, never when it would leave a few words. **Not checked by ear**: if it sounds choppy, `SOFT_OVER` in
  `talk.py` set very high turns it off.
- Every piece but the last is final as soon as it appears, so `_Prespeak` starts the voice on the first clause while
  Claude is still writing (three pieces ahead).
- The words go on the hub's face when the first sound is ready, not before.
- A new turn (or a "stop") cancels the voice still being made for the old reply: the voice is one at a time.
- Simulated with the measured voice speed (not yet measured on the hub): first sound for the joke 3.7 s -> 1.3 s
  (with one 0.7 s pause after "Here's one:"), for the calendar answer 7.3 s -> 5.8 s (the look-up itself takes 5.8 s),
  for the two-sentence explanation 3.8 s -> 2.8 s. To be confirmed with `voice_timing.py` after the update.

## Cutting in (`nova/ears.py`, both the laptop helper and the hub's own mic)
- Playback can be stopped (`play_wav(data, stop)`), and the mic is no longer ignored while NOVA speaks.
- **Talk key**: pressing it stops the voice at once and what he says goes to NOVA; a tap just stops it.
- **Voice**: `EchoGuard` knows how loud NOVA is playing and learns how much of it comes back into the mic. Speech
  three times louder than that echo could be, for 240 ms, is him. Before anything is learned it assumes a loud
  echo; a mic that hears nothing of NOVA (his laptop) lets any speech through; a mic that hears NOVA well needs him
  to speak up or use the key. The last 450 ms heard are kept so the start of his sentence isn't lost.
- His sentence goes to the hub with `interrupt: true`. The hub answers one of three ways:
  - `{"ignored": true}`: not for NOVA (its own voice heard back, noise, talk to someone else, judged as in ADR
    0029). The device carries on from the piece it was cut in and the guard gets stricter (`false_alarm`).
  - `{"stopped": true}`: he said only "stop", "wait", "got it"... NOVA goes quiet and says nothing.
  - a reply: NOVA answers that; the rest of the old reply is never said.
- Talking over NOVA counts as part of the conversation even when its open minute has run out.
- A noise that never becomes a sentence within 1.2 s is a false alarm: the reply carries on.
- `hub.barge_in: false` in the config restores the old behaviour (mic ignored while NOVA speaks).

## Replies that sound like a person (`nova/brain/agent.py`, shared by both brains)
The "How to talk" part of the instructions was rewritten: answer first in a short sentence; say only the part he
needs; no assistant phrases, no repeating the question, no closing offers; confirmations the way a person says them
and not the same each time; numbers and dates as spoken; never lists; he may cut in, carry on from there. A short
first sentence also lets the voice start sooner.

## Also found
The Google connector was killed (signal 9) seconds after every hub start: `bwrap --die-with-parent` means "die when
the thread that started me ends", and connectors were started from a short helper thread. They are now started from
one thread that lives as long as NOVA (`_Spawner` in `nova/hub/mcp_client.py`).

## Not built
- NOVA saying "one sec" before a slow look-up (calendar, mail take 5-9 s): needs a reply in two parts.
- Stopping NOVA while it is still thinking (only its speaking can be cut).
- Echo cancelling for a device whose mic hears its own speaker well (the hub's mic, untested).

## Tests
`tests/test_cut_in.py` (34): the guard (echo never counts, louder speech does, clicks and mumbles don't, nothing
learned yet, a silent mic, false alarms); the ears (voice cut, carry on when ignored, false alarm, talk key, tap,
switched off, a player that can't stop); the hub (stop words, judged like the conversation, own voice ignored, old
voice cancelled); the pieces (sizes, where they break, final while still being written, face after voice).
`tests/test_hub_connectors.py::test_a_connector_outlives_the_thread_that_started_it` fails without the spawner.
