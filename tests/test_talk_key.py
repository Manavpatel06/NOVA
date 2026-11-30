"""Hold-to-talk (ADR 0036): while the talk key is held on the laptop, what its mic hears is for NOVA."""
from __future__ import annotations

import numpy as np
import pytest

from nova.config import Config
from nova.ears import HOLD_MAX_S, RATE, Ears
from nova.hub.talk import Talk
from nova.system import winops


class _Seg:
    """Stands in for the speech detector: never finds a sentence on its own."""
    in_speech = False

    def __init__(self):
        self.seen = 0
        self.resets = 0

    def process(self, frame):
        self.seen += 1
        return None

    def reset(self):
        self.resets += 1


def _frame(ms=50):
    return np.full(int(RATE * ms / 1000), 0.1, dtype=np.float32)


def _ears(held):
    sent = []
    ears = Ears(lambda *a: sent.append(a) or {}, held=lambda: held["down"])
    ears.feed = lambda pcm, addressed=False, interrupt=False: sent.append((len(pcm), addressed))   # no worker thread here
    return ears, sent


def test_what_is_said_while_the_key_is_held_goes_to_nova_as_addressed():
    held = {"down": False}
    ears, sent = _ears(held)
    seg = _Seg()
    ears.frame(_frame(), seg)                 # key up: the usual path
    assert seg.seen == 1 and sent == []
    held["down"] = True
    for _ in range(20):                       # one second with the key down
        ears.frame(_frame(), seg)
    assert seg.seen == 1 and sent == []       # nothing leaves until the key comes up
    held["down"] = False
    ears.frame(_frame(), seg)
    assert sent == [(RATE * 2, True)]         # one second of 16-bit sound, marked as for NOVA
    ears.frame(_frame(), seg)
    assert seg.seen == 2                      # and back to the usual path


def test_a_slip_of_the_key_sends_nothing_and_a_long_hold_is_capped():
    held = {"down": True}
    ears, sent = _ears(held)
    seg = _Seg()
    ears.frame(_frame(), seg)                 # 50 ms
    held["down"] = False
    ears.frame(_frame(), seg)
    assert sent == []
    held["down"] = True
    for _ in range(int(HOLD_MAX_S * 20) + 100):
        ears.frame(_frame(), seg)
    held["down"] = False
    ears.frame(_frame(), seg)
    assert sent == [(int(HOLD_MAX_S * RATE) * 2, True)]


def test_the_key_does_nothing_while_nova_is_busy_or_the_hub_is_away():
    held = {"down": True}
    ears, sent = _ears(held)
    ears._busy.set()
    seg = _Seg()
    for _ in range(20):
        ears.frame(_frame(), seg)
    held["down"] = False
    ears.frame(_frame(), seg)
    assert sent == []


@pytest.mark.parametrize("spec,codes", [("right ctrl", [0xA3]), ("Ctrl + Alt + Space", [0x11, 0x12, 0x20]),
                                        ("f9", [0x78]), ("ctrl+j", [0x11, ord("J")]), ("", [])])
def test_key_names(spec, codes):
    assert winops.parse_talk_key(spec) == codes


def test_an_unknown_key_name_is_refused_not_guessed():
    with pytest.raises(ValueError):
        winops.parse_talk_key("hyper")
    assert winops.talk_key_held("hyper") is None and winops.talk_key_held("") is None


def test_the_default_key_is_one_nova_knows():
    assert winops.parse_talk_key(Config().hub.talk_key)


class _Echo:
    config = Config()

    async def turn(self, text, channel):
        return f"did: {text}"

    async def warm_up(self):
        pass


def test_the_hub_acts_on_a_held_key_sentence_without_the_name():
    talk = Talk(_Echo())
    assert talk.hear_text("laptop", "open spotify", want_audio=False) == {"ignored": True}
    out = talk.hear_text("laptop", "open spotify", want_audio=False, addressed=True)
    assert out["say"] == "did: open spotify"
    assert talk.heard_log[-1]["why"] == "talk key held"
    # the name still works with the key held, and silence is still nothing
    assert Talk(_Echo()).hear_text("laptop", "Nova, what time is it", want_audio=False, addressed=True)["say"] \
        == "did: what time is it"
    assert Talk(_Echo()).hear_text("laptop", "", want_audio=False, addressed=True) == {"ignored": True}


def test_every_session_has_its_own_number_for_dry_runs():
    """id() of a finished session can be handed to a new one; a later check then inherited an earlier
    check's conversation ("a correction first: I said cold coffee was saved...")."""
    import asyncio

    from nova.hub.talk import _Session

    loop = asyncio.new_event_loop()
    try:
        seen = set()
        for _ in range(50):
            s = _Session(loop)
            assert s.serial not in seen
            seen.add(s.serial)
            del s
    finally:
        loop.close()
