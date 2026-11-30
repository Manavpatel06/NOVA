"""A one-off sound test (30 Nov 2026): how much of NOVA's own voice does the laptop mic hear, and how
much does the echo canceller remove? Plays NOVA's voice, records the mic, prints numbers. Nothing is saved."""
import base64, io, json, secrets, sys, threading, time, wave

import numpy as np
import sounddevice as sd

from nova.audio.capture import Capture
from nova.audio.vad import Vad
from nova.config import load_config
from nova.security.egress import Egress

SR = 16000
_dumps = json.dumps
json.dumps = lambda o, **k: _dumps(o, default=float)


class _NoAudit:
    def record(self, entry):
        pass


def wav(data):
    with wave.open(io.BytesIO(data)) as w:
        x = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768.0
        return x, w.getframerate()


def to16(x, rate):
    n = int(len(x) * SR / rate)
    return np.interp(np.arange(n) * rate / SR, np.arange(len(x)), x).astype(np.float32)


def rms(x):
    return float(np.sqrt(np.mean(np.square(x)) + 1e-12)) if len(x) else 0.0


def db(v):
    return round(20 * np.log10(v + 1e-9), 1)


config = load_config()
host = config.hub.host.strip().lower()
eg = Egress(list(config.security.egress_allowlist) + [host], audit=_NoAudit(),
            redact_terms=config.security.redact_terms, keep_alive_hosts=[host])
out = eg.post_json(f"https://{host}/v1/talk", {"session": "echo-" + secrets.token_hex(6),
                                               "text": sys.argv[1] if len(sys.argv) > 1 else "how does a vaccine work, in two sentences"},
                   headers={}, timeout=120)
parts = [base64.b64decode(out["audio"])]
for i in range(out.get("parts", 0) or 0):
    parts.append(base64.b64decode(eg.post_json(f"https://{host}/v1/talk/more", {"id": out["more"], "part": i},
                                               headers={}, timeout=60)["audio"]))
chunks = [wav(p) for p in parts if p]
rate = chunks[0][1]
speech = np.concatenate([c[0] for c in chunks])
speech = speech[: rate * 18]
print("voice:", round(len(speech) / rate, 1), "s at", rate, "Hz")

# --- play and record -------------------------------------------------------------
cap = Capture()
cap.start()
frames, stamps = [], []
stop = threading.Event()


def listen():
    while not stop.is_set():
        try:
            f = cap.read(timeout=0.5)
        except Exception:
            continue
        frames.append(np.asarray(f, dtype=np.float32).copy())
        stamps.append(time.monotonic())


threading.Thread(target=listen, daemon=True).start()
time.sleep(1.5)                      # the room by itself first
pos = [0]
first = {}
blocks = []


def cb(outdata, n, t, status):
    if "t" not in first:
        first["t"] = time.monotonic() + max(0.0, t.outputBufferDacTime - t.currentTime)
        first["lat"] = t.outputBufferDacTime - t.currentTime
    chunk = speech[pos[0]: pos[0] + n]
    outdata[: len(chunk), 0] = chunk
    outdata[len(chunk):, 0] = 0
    blocks.append(n)
    pos[0] += n
    if pos[0] >= len(speech):
        raise sd.CallbackStop


done = threading.Event()
stream = sd.OutputStream(samplerate=rate, channels=1, dtype="float32", callback=cb, finished_callback=done.set)
stream.start()
done.wait(30)
out_latency = stream.latency
stream.close()
time.sleep(1.0)
stop.set()
time.sleep(0.6)
cap.stop()

flen = len(frames[0])
mic = np.concatenate(frames)
# the mic's clock: sample counts, anchored at the least-delayed frame
ends = np.array(stamps) - (np.arange(1, len(frames) + 1) * flen / SR)
anchor = float(np.min(ends))
jitter_ms = float(np.percentile(ends - anchor, 90) * 1000)
ref16 = to16(speech, rate)
ref = np.zeros(len(mic), dtype=np.float32)
start = int(round((first["t"] - anchor) * SR))
a, b = max(0, start), min(len(mic), start + len(ref16))
ref[a:b] = ref16[a - start: b - start]
print(json.dumps({"frame": flen, "frames": len(frames), "mic_s": round(len(mic) / SR, 1), "out_latency_ms": round(out_latency * 1000),
                  "dac_delay_ms": round(first["lat"] * 1000), "arrival_jitter_p90_ms": round(jitter_ms, 1),
                  "block": int(np.median(blocks)), "capture_rate": cap.profile.samplerate, "mic": cap.profile.name[:40]}))


# --- how late does the echo come back? ------------------------------------------------
def env(x, hop=160):
    n = len(x) // hop
    return np.sqrt(np.mean(np.square(x[: n * hop]).reshape(n, hop), axis=1))


em, er = env(mic), env(ref)
em, er = em - em.mean(), er - er.mean()
best, lag_ms = -1.0, 0
for lag in range(-20, 80):           # 10 ms steps
    if lag >= 0:
        c = float(np.dot(em[lag:], er[: len(er) - lag]))
    else:
        c = float(np.dot(em[: lag], er[-lag:]))
    c /= (np.linalg.norm(em) * np.linalg.norm(er) + 1e-9)
    if c > best:
        best, lag_ms = c, lag * 10
print(json.dumps({"echo_delay_ms": lag_ms, "match": round(best, 2)}))

play0, play1 = a / SR, b / SR
quiet = rms(mic[: int(1.2 * SR)])
echo = rms(mic[a + SR: b - SR])
print(json.dumps({"room_db": db(quiet), "mic_while_nova_talks_db": db(echo), "echo_above_room_db": round(db(echo) - db(quiet), 1),
                  "played_db": db(rms(ref16))}))

# --- the echo canceller ---------------------------------------------------------------
try:
    from pyaec import Aec
except Exception as exc:
    print("pyaec not installed:", type(exc).__name__)
    sys.exit(0)

vad = Vad()
vad.load()


def clean(mic_sig, delay_ms, filt=3200, pre=True):
    F = 160
    d = int(delay_ms / 1000 * SR)
    shifted = np.concatenate([np.zeros(max(d, 0), dtype=np.float32), ref])[: len(mic_sig)] if d >= 0 else ref
    aec = Aec(F, filt, SR, pre)
    res = np.zeros_like(mic_sig)
    m16 = (np.clip(mic_sig, -1, 1) * 32767).astype(np.int16)
    r16 = (np.clip(shifted, -1, 1) * 32767).astype(np.int16)
    for i in range(0, len(mic_sig) - F, F):
        res[i:i + F] = np.array(aec.cancel_echo(m16[i:i + F].tolist(), r16[i:i + F].tolist()), dtype=np.float32) / 32767
    return res


def speech_share(x, s, e):
    vad.reset()
    hits = total = 0
    for i in range(int(s * SR), int(e * SR) - 480, 480):
        total += 1
        hits += vad.process(x[i:i + 480]) >= 0.5
    return round(hits / max(total, 1), 2)


def sec(x, s, e):
    return rms(x[int(s * SR): int(e * SR)])


rows = []
for delay in sorted({max(0, lag_ms - 40), max(0, lag_ms - 20), max(0, lag_ms - 10), 0}):
    for filt, pre in ((1600, True), (3200, True), (3200, False)):
        t0 = time.perf_counter()
        c = clean(mic, delay, filt, pre)
        per = (time.perf_counter() - t0) / (len(mic) / 160) * 1000
        rows.append({"ref_delay_ms": delay, "filter": filt, "pre": pre,
                     "first_2s_db": db(sec(c, play0, play0 + 2)), "2_5s_db": db(sec(c, play0 + 2, play0 + 5)),
                     "after_5s_db": db(sec(c, play0 + 5, play1 - 0.5)), "raw_db": db(sec(mic, play0 + 5, play1 - 0.5)),
                     "vad_raw": speech_share(mic, play0 + 2, play1 - 0.5), "vad_clean_first2": speech_share(c, play0, play0 + 2),
                     "vad_clean_after2": speech_share(c, play0 + 2, play1 - 0.5), "ms_per_10ms": round(per, 3)})
        print(json.dumps(rows[-1]))

# --- would it hear him? a second voice mixed into the recording, as loud as / quieter than the echo --------
best_row = min(rows, key=lambda r: r["after_5s_db"])
near_src, nr = wav(open(sys.argv[2], "rb").read()) if len(sys.argv) > 2 else (None, 0)
if near_src is not None:
    near16 = to16(near_src, nr)[: 3 * SR]
    at = int((play0 + 8) * SR)
    for rel_db in (0, -6, -12):
        g = echo * (10 ** (rel_db / 20)) / (rms(near16) + 1e-9)
        mixed = mic.copy()
        mixed[at: at + len(near16)] += near16 * g
        c = clean(mixed, best_row["ref_delay_ms"], best_row["filter"], best_row["pre"])
        s, e = at / SR, (at + len(near16)) / SR
        print(json.dumps({"him_vs_echo_db": rel_db, "clean_while_he_talks_db": db(sec(c, s, e)),
                          "clean_just_before_db": db(sec(c, s - 3, s)), "clean_after_db": db(sec(c, e + 0.5, min(e + 3.5, play1 - 0.3))),
                          "vad_clean_while": speech_share(c, s, e), "vad_clean_before": speech_share(c, s - 3, s),
                          "ratio_while": round(sec(c, s, e) / (sec(mixed, s, e) + 1e-9), 2),
                          "ratio_before": round(sec(c, s - 3, s) / (sec(mixed, s - 3, s) + 1e-9), 2)}))
