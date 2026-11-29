# 0037 — Memory on the hub, found by meaning

Date: 2026-11-29. Status: built; not yet tried by Manav. Route step 2 (first part).

Manav's choices: memory lives on the hub (27 Nov); NOVA saves lasting facts he states by itself, skipping
sensitive topics (29 Nov); the model download onto the hub is approved (29 Nov).

## What changed
- **Plain files stay the truth** (`data/memory/facts.json`, the journal, the chat card: ADR 0019 and
  `nova/memory/store.py`). Nothing moved.
- **Found by meaning.** `nova/memory/embed.py` runs bge-small-en-v1.5 (BAAI, MIT; the 34 MB 8-bit ONNX build) on the
  hub's CPU with onnxruntime and tokenizers, both already installed for voice and hearing. `nova/memory/index.py`
  keeps each fact's numbers in one SQLite file (`data/memory_index.db`) that is rebuilt from the files whenever it
  is missing or a fact changed. `MemoryStore.search` asks it first and still matches words as before.
- **Questions are compared the way facts are written.** Facts say "Manav ..."; questions say "I" and "my", so the
  question's "I/my" becomes "Manav/Manav's" before comparing. Measured on ten sample memories and twenty questions:
  right memories scored 0.70-0.84 and were always in the top three; questions about nothing remembered scored at
  most 0.57. Cut-off 0.62 (`CLOSE_ENOUGH`). Without the rewrite the two groups overlapped (0.49-0.77 vs 0.40-0.57).
- **A long memory sends less.** Up to 40 facts go to the brain every turn as before; past that, the 12 that bear on
  the sentence plus the 12 newest, with a note to use `recall` for the rest. Limit raised from 300 to 2000 facts.
- **Secrets are refused in code**, not only by instruction: passwords, PINs, keys and card-length numbers
  (`MemoryStore.looks_secret`). Health, money and other sensitive topics stay excluded by the brain's instructions.
- `nova-hub update` fetches the two model files (checksums pinned). `nova-hub doctor` says how many things are
  remembered and whether meaning search is on.

## Decided against, for now
- **fastembed and sqlite-vec** (named on the map). fastembed wraps exactly the two libraries used here and would
  download the model itself, outside NOVA's one network gate; sqlite-vec is pre-1.0 and needs SQLite extension
  loading. Comparing against every stored row takes under a millisecond for thousands of memories.
- A graph or cloud memory service (mem0, Graphiti): personal data would leave the hub or need a server.

## Not done yet
Tasks, logs and routines as kinds of memory (route steps 3-4); the journal in the index ("memory from everything");
an MCP door so Claude Desktop can read the same memory over Tailscale.
