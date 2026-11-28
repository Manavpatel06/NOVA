# 0035 — Hearing the right things: no more answering random sounds

Date: 2026-11-27. Manav: "Nova is picking up random things and telling me 'still here'. We need to fix that.
Maybe the threshold should be tweaked, and it should be more capable to understand things."

"Still here" is not a phrase of NOVA's code: it is Claude answering something NOVA thought was meant for it.
The likely ways in, and what each now does:

1. **NOVA hearing itself.** The mic picks up the tail of NOVA's reply (or another device's speaker), and in a
   conversation, or when the reply contains its name ("NOVA here..."), that became a new request: Claude answered
   its own words. Now every heard sentence is compared with NOVA's replies of the last 30 s on any device
   (contained in one, 60 % similar, or 80 % of its words from one) and dropped as an echo. The laptop mic also
   stays deaf 1 s (was 0.4 s) after NOVA stops talking.
2. **Noise that Whisper turned into words.** Faster-whisper reports how sure it was. Measured: real commands
   -0.41 at worst (average log-probability of the least sure part); garbled sound transcribed as words -0.46 to
   -1.31 ("I hope you enjoyed this video", "If you like this video, feel free to subscribe"). On the always-open
   mics, anything less sure than `hub.min_confidence` (-0.8) is ignored, even if it starts with "Nova". The phone
   page (push to talk) is unaffected.
3. **The word list read back.** With his words as Whisper's prompt (ADR 0034), noise can come out as the list
   itself ("Canvas, Tempe, Canvas, Canvas"). A sentence made only of list words, or one word repeated, counts as
   noise.
4. **Conversation mode too eager.** A lone word or any question within 8 s of a reply was taken as a follow-up
   without asking. Now only a clear follow-up shape of 3+ words ("and close it", "what about Friday") skips the
   judge; "what?", "louder" and every question go to the judge, which is now told that TV, video, song,
   podcast and anything repeating NOVA are NOT for NOVA.

**Finding out what happened:** `nova-hub heard` lists the last 30 sentences NOVA acted on from the mics, with why
("said 'Nova'", "right after a bare 'Nova'", "conversation: judged to be for NOVA") and how sure Whisper was. Kept
in memory only; speech NOVA ignored is never kept. If real commands get dropped, lower `hub.min_confidence` (e.g.
-1.0); if junk still gets through, raise it (e.g. -0.6).
