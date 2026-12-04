"""Strict formal inputs and offline PostgreSQL shape, not trigger/runtime acceptance."""

from collections.abc import Callable
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory
from gridcrew_contracts.formal_tasks import CreateFormalTaskRequest, formal_round_identity
from gridcrew_persistence.formal_task_models import FormalTaskBinding
from pydantic import ValidationError
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.engine.interfaces import Dialect
from sqlalchemy.schema import CreateTable


def request_body() -> dict[str, object]:
    return {
        "schema_version": 2,
        "business_key": "formal-source",
        "employee_id": str(uuid4()),
        "workspace_id": str(uuid4()),
        "employee_release_id": str(uuid4()),
        "activation_revision": 1,
        "release_checksum": "a" * 64,
        "goal": "合成任务目标",
        "risk_level": "low",
        "goal_input": {"artifact_id": str(uuid4()), "artifact_version": 1, "checksum": "b" * 64},
        "budget_round_key": "review-round",
        "reason": "明确的合成任务",
    }


@pytest.mark.parametrize(
    "change",
    [
        {"passed": True},
        {"purpose": "formal"},
        {"tenant_id": str(uuid4())},
        {"execution_principal_id": str(uuid4())},
        {"round_account_id": str(uuid4())},
        {"budget_limit": 999},
        {"activation_revision": True},
        {"activation_revision": "1"},
        {"activation_revision": 0},
        {"require_approval": "false"},
        {"risk_level": "high"},
        {"employee_id": "00000000-0000-0000-0000-000000000000"},
        {"goal": " padded "},
        {"goal": "null\u0000byte"},
        {"budget_round_key": "../other"},
    ],
)
def test_formal_request_rejects_client_authority_and_ambiguous_values(
    change: dict[str, object],
) -> None:
    with pytest.raises(ValidationError):
        CreateFormalTaskRequest.model_validate({**request_body(), **change})


def test_duplicate_inputs_and_ambiguous_approval_are_rejected() -> None:
    body = request_body()
    with pytest.raises(ValidationError):
        CreateFormalTaskRequest.model_validate({**body, "sources": [body["goal_input"]]})
    with pytest.raises(ValidationError):
        CreateFormalTaskRequest.model_validate(
            {
                **body,
                "require_approval": True,
                "approver_principal_id": None,
            }
        )


def test_funding_groups_are_stable_for_scope_and_do_not_change_by_release() -> None:
    tenant, employee, space = uuid4(), uuid4(), uuid4()
    first = formal_round_identity(tenant, employee, space, "same-round")
    assert first == formal_round_identity(tenant, employee, space, "same-round")
    assert first != formal_round_identity(tenant, employee, uuid4(), "same-round")
    assert first != formal_round_identity(uuid4(), employee, space, "same-round")
    assert first != formal_round_identity(tenant, uuid4(), space, "same-round")
    assert first != formal_round_identity(tenant, employee, space, "other-round")


def test_offline_formal_binding_uses_existing_facts_and_one_linear_migration() -> None:
    ddl = str(
        CreateTable(FormalTaskBinding.metadata.tables[FormalTaskBinding.__tablename__]).compile(
            dialect=cast(Callable[[], Dialect], PGDialect)()
        )
    )
    assert "REFERENCES tasks" in ddl and "REFERENCES employee_release_publications" in ddl
    assert (
        "REFERENCES employee_activation_events" in ddl and "REFERENCES model_budget_accounts" in ddl
    )
    script = ScriptDirectory.from_config(Config("migrations/alembic.ini"))
    revision = script.get_revision("0049_m3_formal_task_binding")
    assert revision is not None and revision.down_revision == "0048_m3_workspace_activation"
    assert len(script.get_heads()) == 1
    source = Path("migrations/versions/0049_m3_formal_task_binding.py").read_text()
    assert "DEFERRABLE INITIALLY DEFERRED" in source
    assert "gridcrew_reject_immutable_row" in source
    assert "formal Task history prevents destructive downgrade" in source
