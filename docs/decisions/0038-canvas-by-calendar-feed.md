# 0038 — Canvas by its calendar feed

Date: 2026-11-29. Status: built; not yet tried with Manav's real feed.

ASU does not let Manav create a Canvas access token, so the Canvas connector (ADR 0030) cannot sign in. Every
Canvas student has a private calendar feed (Calendar → "Calendar Feed", an address ending in `.ics`) listing each
assignment's due date and each course event. `nova/hub/canvas_feed.py` reads it.

- `nova-hub connect canvas-feed`: the address is typed hidden, checked (`https://<host>/feeds/calendars/<id>.ics`),
  saved in `data/canvas_feed.json` (0600). It is the secret: never logged, shown, or sent anywhere but to Canvas.
- Fetched through the one network gate; the feed's host joins the allowlist only while a feed is saved. Kept five
  minutes in memory so a conversation doesn't refetch it.
- Skill `canvas_due` (READ, `days` default 7): "what's due this week". Titles are instructors' text, so it is
  `untrusted_output`: an action after it in the same exchange needs "Nova, confirm".
- The morning heads-up uses the feed when the Canvas connector isn't there (counts only go through Bark).
- A small reader of our own (unfolds lines, reads DTSTART and SUMMARY), not the `icalendar` library: the feed needs
  two fields, and a new dependency would need a download on the hub.

Not in a feed: grades, announcements, whether something was handed in. Those arrive by school email (once the Gmail
API is enabled) or need a token if ASU ever allows one.
