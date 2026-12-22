# 0049 — NOVA asks only about serious things, in plain words

Date: 2026-12-22. Manav: "drop the confirmation completely, it's asking even for small things. Maybe ask for serious things."
The day before, NOVA had asked for "Nova, confirm" before changing the volume, because it had read an email earlier.

## The rule now
| | After reading an email or page | Otherwise |
|---|---|---|
| Undoable: volume, apps, tasks, reminders, notes and files, drafts, his own calendar entries | done | done |
| `lasting`: remember, forget, a new loop, calling his phone, a build, an unknown website, a laptop job | asked, unless his own words asked for it | done |
| Serious (CONFIRM): sending, inviting, buying, deleting, signing in, sleep/shut down, upgrades | asked | asked |

Google tools that do both kinds are judged per call (`google_serious`): adding an entry is small, with guests or deleting is
serious. Changing his own entry sets `send_updates: none`, so guests are not mailed unasked. Tools of apps NOVA doesn't know
keep the careful rule.

## How he answers
The question says what to say: "Should I click Send in brave? It says: See you at six. Say 'send it' to go ahead, or tell me
what to change." The exact words, "confirm" or "Nova, confirm" approve. A bare "yes" gets "Really ...?" once; a second yes counts.
"Make it seven" is handed back to the brain as a change, and he is asked again about the new version.

## What this gives up
An email with hidden instructions can now cause small undoable things (a volume change, an unwanted draft, a task). It still cannot
send, spend, delete, sign in, plant a memory or a loop, or point his browser or a laptop job somewhere he didn't name. Two clear
yeses from anyone near the microphone approve a serious action.

Supersedes the floor in ADR 0042 and the "Nova, confirm" wording everywhere. Tests: `tests/test_quiet_and_day.py`; a list there
pins exactly which skills are `lasting`.
