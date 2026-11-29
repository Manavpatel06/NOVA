"""What went wrong lately, for `nova-hub doctor` (2026-11-29)."""
from __future__ import annotations

import logging

from nova import problems


def test_reasons_are_kept_short_masked_and_merged():
    problems.clear()
    problems.note("brain", "api: 400: Your credit balance is too low sk-ant-abc123def456 call +14805550100 " + "x" * 300)
    problems.note("skill", "weather: TimeoutError")
    problems.note("skill", "weather: TimeoutError")
    seen = problems.recent()
    assert [e["kind"] for e in seen] == ["brain", "skill"]
    assert "credit balance" in seen[0]["what"] and "sk-ant" not in seen[0]["what"] and "4805550100" not in seen[0]["what"]
    assert len(seen[0]["what"]) <= 140
    assert seen[1]["times"] == 2
    for _ in range(40):
        problems.note("skill", f"s{_}: failed")
    assert len(problems.recent()) == problems.KEPT
    problems.clear()


def test_warnings_in_the_log_are_kept_and_info_is_not():
    problems.clear()
    problems.watch_log()
    problems.watch_log()   # twice is still one
    log = logging.getLogger("nova.hub.something")
    log.info("all fine")
    log.warning("Brain %s couldn't answer; trying the next", "api")
    seen = problems.recent()
    assert len(seen) == 1 and seen[0]["kind"] == "hub.something" and "couldn't answer" in seen[0]["what"]
    problems.clear()
