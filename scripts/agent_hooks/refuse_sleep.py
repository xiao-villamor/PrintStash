"""Refuse a foreground command of a coding agent that only lets time pass.

A Claude Code `PreToolUse` hook for Bash. `scripts/worktree.py` declares it in the local
settings of the checkouts it makes. Agents spent hours a week in `sleep` loops, most of it
after the work they watched had ended. A loop that may wait for a minute or more is
refused with what to do instead. Short pauses and background commands pass.
"""

from __future__ import annotations

import json
import re
import sys

LONGEST_PAUSE = 60
HEREDOC = re.compile(r"<<-?\s*(['\"]?)(\w+)\1.*?^\s*\2\s*$", re.DOTALL | re.MULTILINE)
QUOTED = re.compile(r"'[^']*'|\"(?:\\.|[^\"\\])*\"")
SLEEP = re.compile(
    r"(?:^|[;&|\n(]|\bdo\b|\bthen\b)\s*sleep\s+(\d+(?:\.\d+)?)([smh]?)\b"
)
LOOP = re.compile(r"\b(for|while|until)\b(.*?)\bdo\b(.*?)\bdone\b", re.DOTALL)
COUNT = re.compile(r"\bseq\s+(?:\d+\s+)?(\d+)|\{\d+\.\.(\d+)\}")
UNITS = {"": 1, "s": 1, "m": 60, "h": 3600}

ADVICE = (
    "This command only waits. A background command, agent or monitor reports its own end: "
    "go on with other work, or end the turn. For any other process, log or address run "
    "`python3 scripts/wait_for.py --help`; it returns the moment the wait is over, "
    "failures included."
)


def _pauses(script: str) -> float:
    return sum(float(number) * UNITS[unit] for number, unit in SLEEP.findall(script))


def longest_wait(command: str) -> float:
    """How long the pauses of a command may take together."""
    script = QUOTED.sub("''", HEREDOC.sub("", command))
    total = _pauses(LOOP.sub("", script))
    for kind, condition, body in LOOP.findall(script):
        pause = _pauses(f"do {body}")
        if not pause:
            continue
        if kind != "for":
            return float("inf")
        counted = COUNT.search(condition)
        turns = int(counted[1] or counted[2]) if counted else len(condition.split()) - 2
        total += pause * max(1, turns)
    return total


def decide(event: dict) -> dict | None:
    given = event.get("tool_input", {})
    if event.get("tool_name") != "Bash" or given.get("run_in_background"):
        return None
    if longest_wait(given.get("command", "")) < LONGEST_PAUSE:
        return None
    return {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": ADVICE,
        }
    }


if __name__ == "__main__":
    if (decision := decide(json.load(sys.stdin))) is not None:
        json.dump(decision, sys.stdout)
