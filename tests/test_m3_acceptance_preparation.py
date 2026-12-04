"""Actual preparation persistence with explicit SQL/IAM/time/qualification ports."""

import pytest
from gridcrew_application.acceptance_decisions import acceptance_decision_validator
from gridcrew_application.agent_decisions import agent_decision_validator

from tests.fixtures.m3_task_preparation import TaskPreparationFixture


async def test_new_task_preparation_pins_the_installed_v2_contract(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = TaskPreparationFixture(monkeypatch)
    result = await f.prepare()
    assert result.agent is not None
    assert result.agent.inputs.output_contract == acceptance_decision_validator().contract
    assert await f.prepare() == result and len(f.operations) == 1


async def test_original_v1_preparation_is_reused_after_v2_becomes_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Compile the first preparation with the original installed v1 compiler;
    # no original operation, result or receipt is hand-seeded or rewritten.
    with monkeypatch.context() as old:
        old.setattr(
            "gridcrew_persistence.task_agent_preparation.acceptance_decision_validator",
            agent_decision_validator,
        )
        old.setattr(
            "gridcrew_persistence.task_agent_preparation.acceptance_contracts",
            lambda: frozenset({agent_decision_validator().contract}),
        )
        f = TaskPreparationFixture(monkeypatch)
        original = await f.prepare()
    assert original.agent is not None
    assert original.agent.inputs.output_contract == agent_decision_validator().contract
    f.reset_preparer()
    restored = await f.prepare()
    assert restored == original and len(f.operations) == 1
    assert (
        restored.agent is not None
        and restored.agent.inputs.output_contract != acceptance_decision_validator().contract
    )
