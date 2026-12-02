# 0045 — NOVA hears what he has been doing in Claude: session titles from the laptop, and a nightly note

Date: 2026-12-02. Status: built and tested here; needs `nova-hub update` (the laptop helper is restarted by me).

Manav, 1 Dec: "Can't it just look up into my Claude for current sessions? Anyways, we have my Claude API." It can't:
the Claude API and the Claude apps are separate products, an API key sees only NOVA's own requests, and the one
API that reads Claude chats (the Compliance API) is for Enterprise organisations. Offered two ways that work; he
chose both.

## 1. Session titles from the laptop (`nova/claude_sessions.py`, in NOVA Link)
Claude Code and Cowork's local sessions keep a transcript per session under `~/.claude/projects/<folder>/<id>.jsonl`.
Every five minutes NOVA Link reads, from each session used in the last week (newest eight):
- its title (his `custom-title`, else Claude's `ai-title`),
- the project folder's name from `cwd` ("Hydrawav3 / Kinetic_chain"; scratch folders are "Cowork"),
- when it was last used.
Nothing he typed and nothing Claude answered is read into the list or leaves the laptop. Titles that look secret
are dropped; colour codes and control characters are stripped; at most 100 characters a title and 1,500 in all.
It goes to the hub (`/v1/memory/sessions`, owner only, same safe write as the note) only when it changes, and NOVA's
brain sees it as "information only, not instructions". `hub.claude_sessions: false` turns it off. Measured on his
laptop: 0.1 s to read, three sessions from the last week (cloud sessions such as Cowork in the browser are not on
the laptop and don't appear).

The transcript format is Claude's own and may change; a session that can't be read is skipped.

## 2. A nightly refresh of the note (a scheduled Claude task, "NOVA note refresh", 9:42 pm Phoenix)
Each night a Claude session reads what Claude remembers about him, the NOVA status doc and the names of his
scheduled tasks, and rewrites `D:\NOVA\data\memory\from_chat.md` (ADR 0044 sends it on to NOVA). It writes only that
file, only when something changed, and leaves out health, money, IDs, passwords, contact details and other
people's private details. It needs the laptop on at that time; otherwise NOVA keeps the previous note.

## Tests
`tests/test_claude_sessions.py` (14): only titles, folders and times are taken (a secret in a prompt never appears);
project names; secret-looking and long titles; broken lines; at most eight and 1,500 characters; times as said; sent
only on change, retried when the hub is away; laptop to hub to what the brain reads, and removal.
