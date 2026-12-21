# 0047 — NOVA uses the laptop's screen, and longer requests finish

Date: 2026-12-21. Status: built; the laptop half was run on the real laptop, the whole path (voice -> hub -> Claude ->
laptop) not yet. Manav: "I don't think it can still do the tasks or actions, whatever I want." He agreed to: fix the
failures, then let NOVA read the screen, click, type and browse, "asking before sending, buying or deleting anything".

## What was wrong first
- Everything Claude filled in was turned into text, so a list for a connected app arrived as one odd string (a guest list
  became the single guest "['a@b.com']"). Lists, numbers and yes/no now arrive as they are; null means not given.
- Six steps per request, then silence or the last tool's raw text. Now 14, and when they run out Claude gets one last turn,
  without tools, to say where it got to. An email's text is never read out as a fallback.
- 600 tokens per reply cut long drafts in half. Now 2,000, and a call that is cut off is not run.
- An email looked up in the wrong account was "not found". A look-up (never a change) is tried in his other accounts too.
- NOVA asked again for the same thing after no answer. Once per turn now. "Not confirmed" is recorded apart from
  failures, and failures carry a kind (not found, needs signing in, no answer...), never their text.

## Hands (`nova/hands.py` on the laptop, `nova/hub/laptop_job.py` on the hub)
`use_laptop(job)` starts a separate small conversation with Claude that sees the job and the window in front and picks
one step at a time. The laptop reads the window with Windows' own accessibility interface: names and places of controls
and the text on show. No screenshots, nothing installed (0.1-0.9 s a look on his laptop).

This is an exception to security rule 2 (outside text never chooses an action), agreed by him, so it is boxed in:
- **Nothing worth stealing in the box.** That conversation has no email, memory, calendar or other skill, and starts empty.
- **The laptop decides what is risky**, from the real button's name: sending, posting, buying, booking, deleting, accepting,
  signing in, installing, saving, a nameless button, and Enter outside a search box all need "Nova, confirm", and the
  question names the button. Approval is for that one button; it is looked up again before the click.
- **Never:** passwords, cards, PINs, codes; terminals, editors, password managers, Windows security, the Claude app;
  banks and payment sites (their screens are not even sent to Claude).
- **Sites:** only ones named in the job, or approved; always the front page, so nothing rides along in an address.
- **He is stronger:** a key, a click or a real mouse movement ends the job. "Nova, stop using my laptop" switches it off.
- 30 steps, 140 seconds, 4 questions at most. Its report counts as outside text afterwards. The log has step kinds only.

Known limits: a button whose name hides what it does ("Go") is clicked without asking; apps that draw their own controls
(games, some canvases such as Google Docs' page) show little; it needs the API credit, not the Max plan.

## Tests
`tests/test_long_jobs.py`, `tests/test_laptop_hands.py` (a hostile page gets a question, not a click; the test asserts the
hostile text was really in front of Claude).
