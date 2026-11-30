"""How long NOVA takes to start speaking (a look-only check: asks a few harmless questions)."""
import base64, io, secrets, sys, time, wave
from nova.config import load_config
from nova.security.egress import Egress


class _NoAudit:
    def record(self, entry):
        pass


def secs(b64):
    with wave.open(io.BytesIO(base64.b64decode(b64))) as w:
        return w.getnframes() / w.getframerate()


config = load_config()
host = config.hub.host.strip().lower()
eg = Egress(list(config.security.egress_allowlist) + [host], audit=_NoAudit(),
            redact_terms=config.security.redact_terms, keep_alive_hosts=[host])
for said in sys.argv[1:]:
    session = "time-" + secrets.token_hex(6)
    t0 = time.monotonic()
    out = eg.post_json(f"https://{host}/v1/talk", {"session": session, "text": said, "timing": True},
                       headers={}, timeout=180)
    wall = time.monotonic() - t0
    audio = out.get("audio") or ""
    first = secs(audio) if audio else 0.0
    print(f"\n> {said}\n  say: {out.get('say')!r}")
    print(f"  wall {wall:.2f}s  ms={out.get('ms')}  first piece {first:.2f}s of sound  more parts={out.get('parts', 0)}")
    for i in range(out.get("parts", 0) or 0):
        t1 = time.monotonic()
        got = eg.post_json(f"https://{host}/v1/talk/more", {"id": out["more"], "part": i}, headers={}, timeout=60)
        a = got.get("audio") or ""
        print(f"    part {i}: fetched in {time.monotonic() - t1:.2f}s, {secs(a) if a else 0:.2f}s of sound")
