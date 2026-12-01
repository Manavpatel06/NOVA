# 0044 — The note about his Claude work reaches NOVA on the hub

Date: 2026-11-30. Status: built and tested here; needs `nova-hub update` (the laptop helper is restarted by me).

Manav, 30 Nov: "Nova is unable to see my current Claude works."

## What was wrong
ADR 0018 gave NOVA one small file about what Manav does in Claude, `data/memory/from_chat.md` on the laptop, which
Claude (in Cowork) rewrites when something changes. NOVA read it there. When NOVA moved to the hub (ADR 0024) the
hub took a copy of the laptop's memory once, on 25 Nov, and never again. So NOVA was reading a note last written on
19 Oct: no hub, no phone line, nothing of the last six weeks.

## What changed
- `nova/card_sync.py`, in NOVA Link: at start and once a minute, if that file changed, its text is sent to the hub.
  Only that file, only its text, only to the hub.
- `/v1/memory/card` on the hub (owner only, like every call in `ROUTES`): at most 4,000 characters, control
  characters dropped, written straight into NOVA's live memory with mode 0600 and never through a link; empty text
  removes it. `/v1/health` shows `memory.card_at`.
- NOVA's brain already gets the note with every sentence, marked as information, never instructions (unchanged).
- The note itself was rewritten on 30 Nov (who he is, what he is working on in Claude now, how he likes things).
  It still leaves out health, money, IDs and passwords.

## What this is not
NOVA cannot look into Claude. It knows what the note says, and the note is as fresh as the last time a Claude
session rewrote it. Keeping it fresh without being asked would need a scheduled Claude task that rewrites it
(his decision; not set up).

## Tests
`tests/test_card_sync.py` (12): the note lands in live memory and in what the brain reads; replace and remove; bad
and oversized notes refused; never through a planted link; the laptop sends only on change, catches up when the hub
was away, checks promptly at start; laptop to hub end to end.
