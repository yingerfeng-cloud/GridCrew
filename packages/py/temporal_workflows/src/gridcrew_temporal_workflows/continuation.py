"""Frozen safe-checkpoint budgets; no I/O or database-driven execution decisions."""

from __future__ import annotations

HISTORY_EVENT_THRESHOLD = 2048
HISTORY_SIZE_THRESHOLD = 1024 * 1024
INPUT_ROUNDS_PER_RUN = 8
COMMANDS_PER_RUN = 32
MAX_CONTINUATION_BYTES = 16 * 1024


def should_continue(
    *, history_events: int, history_bytes: int, input_rounds: int, commands: int, suggested: bool
) -> bool:
    return (
        suggested
        or history_events >= HISTORY_EVENT_THRESHOLD
        or history_bytes >= HISTORY_SIZE_THRESHOLD
        or input_rounds >= INPUT_ROUNDS_PER_RUN
        or commands >= COMMANDS_PER_RUN
    )
