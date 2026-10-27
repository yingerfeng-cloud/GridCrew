"""The independent input observer derives its view from real scoped immutable pins."""

from copy import copy
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_persistence.models import EmployeeRelease
from gridcrew_persistence.registry_models import PromptTemplateVersion
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_evaluation_messages import EvaluationMessageFixture
from tests.test_m3_evaluation_requests_history import collected_v2
from tests.test_m3_prompt_v11_history_compatibility import v11_bound_fixture
from tests.test_m3_prompt_v12_history_compatibility import history_fixture


@pytest.mark.parametrize("version", [11, 12])
async def test_independent_view_reads_the_exact_prompt_definition(
    monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    monkeypatch.setattr(
        "tests.test_m3_evaluation_requests_history.v2_fixture",
        history_fixture if version == 12 else v11_bound_fixture,
    )
    fixture, _, _, _ = await collected_v2(monkeypatch, repair=False)
    before = fixture.posts, fixture.blobs.writes, len(fixture.audit)
    observed = await fixture.reader._request_view_version(
        cast(AsyncSession, fixture), fixture.collector, fixture.producer_fixture.d.m.request
    )
    assert observed == (2 if version == 12 else 1)
    assert before == (fixture.posts, fixture.blobs.writes, len(fixture.audit))


@pytest.mark.parametrize(
    ("entity", "damage"),
    [
        (EmployeeRelease, "missing"),
        (EmployeeRelease, "release_version"),
        (EmployeeRelease, "checksum"),
        (EmployeeRelease, "source_kind"),
        (EmployeeRelease, "snapshot"),
        (PromptTemplateVersion, "missing"),
        (PromptTemplateVersion, "object_id"),
        (PromptTemplateVersion, "version"),
        (PromptTemplateVersion, "checksum"),
        (PromptTemplateVersion, "snapshot"),
    ],
)
async def test_changed_or_missing_prompt_authority_cannot_select_a_wire_view(
    monkeypatch: pytest.MonkeyPatch, entity: type[Any], damage: str
) -> None:
    monkeypatch.setattr("tests.test_m3_evaluation_requests_history.v2_fixture", history_fixture)
    fixture, _, _, _ = await collected_v2(monkeypatch, repair=False)
    original = fixture.scalar

    async def changed(query: Any) -> object:
        row = await original(query)
        if query.column_descriptions[0].get("entity") is not entity:
            return row
        if damage == "missing":
            return None
        value = cast(Any, copy(row))
        replacement: object
        if damage == "snapshot":
            replacement = {**value.snapshot, "unbound_extra": True}
        elif damage in {"version", "release_version"}:
            replacement = getattr(value, damage) + 1
        elif damage == "object_id":
            replacement = UUID(int=99901)
        else:
            replacement = "f" * 64 if damage == "checksum" else "acceptance_import"
        setattr(value, damage, replacement)
        return value

    monkeypatch.setattr(fixture, "scalar", changed)
    with pytest.raises(InvalidMutation, match=r"exact (Release|Prompt)"):
        await fixture.reader._request_view_version(
            cast(AsyncSession, fixture), fixture.collector, fixture.producer_fixture.d.m.request
        )


async def test_legacy_input_observation_never_reads_a_new_prompt_view_pin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = await EvaluationMessageFixture.create_messages(
        monkeypatch, repair=False, estimated_inputs=True
    )
    fixture.reader._observe_input_boundaries = True

    async def forbidden(*args: object) -> int:
        raise AssertionError("Legacy v1 input must not add a Prompt view SQL read")

    monkeypatch.setattr(fixture.reader, "_request_view_version", forbidden)
    result = await fixture.read_decisions()
    assert result.models.calls
