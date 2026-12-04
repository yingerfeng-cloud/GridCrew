"""Actual historical SQL model reader; explicit original Run query/IAM/storage ports."""

from types import SimpleNamespace
from typing import Any

import pytest
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture


@pytest.mark.parametrize("witness", [None, "a" * 64])
async def test_inventory_stamp_is_opt_in_to_original_v2_and_preserves_old_nested_hashes(
    monkeypatch: pytest.MonkeyPatch, witness: str | None
) -> None:
    f = await EvaluationModelFixture.create(monkeypatch)
    before = await f.read()
    # The same actual model reader is embedded in both case content and costs.
    before_nested = payload_checksum(
        {
            "capabilities": {"decisions": {"models": before.model_dump(mode="json")}},
            "costs": {"models": before.model_dump(mode="json")},
        }
    )
    record = SimpleNamespace(
        receipt=SimpleNamespace(checksum=f.native.run_checksum),
        snapshot=SimpleNamespace(rules=SimpleNamespace(privacy_witness_verifier_checksum=witness)),
    )
    calls = []

    class OriginalRunQuery:
        async def _read(self, subject: Any, run_id: Any) -> Any:
            assert subject == f.collector and run_id == f.native.run_id
            calls.append(run_id)
            return record

    f.reader._privacy_run_queries = OriginalRunQuery()  # type: ignore[assignment]
    after = await f.read()
    assert len(calls) == 2
    if witness is None:
        assert after == before
        assert "sql_source_checksum" not in after.model_dump(mode="json")
        assert (
            payload_checksum(
                {
                    "capabilities": {"decisions": {"models": after.model_dump(mode="json")}},
                    "costs": {"models": after.model_dump(mode="json")},
                }
            )
            == before_nested
        )
    else:
        assert after.sql_source_checksum is not None
        assert after.model_dump(mode="json", exclude={"sql_source_checksum"}) == before.model_dump(
            mode="json"
        )
