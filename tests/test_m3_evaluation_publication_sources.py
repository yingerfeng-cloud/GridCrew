"""Actual publication fact reader and SDK codec, with explicit native/SQL/transport doubles."""

from copy import copy
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_contracts.evaluation_native import (
    EvaluationNativeUnavailable,
    NativePublicationPreviewFact,
)
from gridcrew_contracts.execution import TaskWorkflowInput
from gridcrew_contracts.task_agent import TaskAgentBootstrap
from gridcrew_contracts.task_publication_dispatches import PUBLICATION_SEND_OPERATION
from gridcrew_persistence.evaluation_model_sources import _EvidenceReads
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from gridcrew_temporal_workflows.evaluation_revisions import EvaluationInputHistory
from gridcrew_temporal_workflows.task_agent import PUBLICATION_PREVIEW
from sqlalchemy.ext.asyncio import AsyncSession
from temporalio.api.common.v1 import Payloads
from temporalio.client import Client

from tests.fixtures.m3_evaluation_capabilities import EvaluationCapabilityFixture
from tests.fixtures.m3_evaluation_publications import publication_inventory


@pytest.mark.parametrize("state", ["prepared", "success", "unknown"])
async def test_preview_lookup_write_and_lost_response_remain_distinct_physical_facts(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str
) -> None:
    f, rows, source, registrations, transport = await publication_inventory(
        monkeypatch, tmp_path, state
    )
    holder = await EvaluationCapabilityFixture.create(monkeypatch)
    before = list(transport.phases)
    dispatches = await holder.reader._publications(
        cast(AsyncSession, f.p.database),
        source,
        rows,
        registrations,
        _EvidenceReads(f.p.artifacts, f.base.collector),
        f.base.collector,
        [],
    )
    assert transport.phases == before
    assert len(dispatches) == (1 if state == "prepared" else 3)
    by_kind = {d.kind: d for d in dispatches}
    assert by_kind["publication_preview"].observation == "metadata_only"
    if state != "prepared":
        assert by_kind["publication_lookup"].observation == "protocol_bytes_verified"
        assert by_kind["publication_write"].observation == (
            "not_recorded" if state == "unknown" else "protocol_bytes_verified"
        )
    assert all(d.service_journal_verification == "not_verified" for d in dispatches)
    assert "raw_base64" not in repr(dispatches) and "credential_ref" not in repr(dispatches)


async def test_orphan_publication_send_cannot_be_hidden_from_the_inventory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, rows, source, registrations, _ = await publication_inventory(monkeypatch, tmp_path)
    holder = await EvaluationCapabilityFixture.create(monkeypatch)
    clone = copy(next(o for o in rows.operations if o.operation_type == PUBLICATION_SEND_OPERATION))
    clone.operation_id = uuid4()
    changed = rows.__class__(**{**vars(rows), "operations": (*rows.operations, clone)})
    with pytest.raises(InvalidMutation, match=r"orphan|hidden"):
        await holder.reader._publications(
            cast(AsyncSession, f.p.database),
            source,
            changed,
            registrations,
            _EvidenceReads(f.p.artifacts, f.base.collector),
            f.base.collector,
            [],
        )


async def test_publication_response_needs_its_actual_fixed_service_protocol(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import base64

    from gridcrew_contracts.document_publications import publication_checksum
    from gridcrew_contracts.task_publication_dispatches import TaskPublicationResponseDocument

    f, rows, source, registrations, _ = await publication_inventory(monkeypatch, tmp_path)
    holder = await EvaluationCapabilityFixture.create(monkeypatch)
    row = next(
        o
        for o in rows.operations
        if o.operation_type == PUBLICATION_SEND_OPERATION
        and cast(dict[str, Any], (o.external_receipt or {}).get("dispatch", {})).get("phase")
        == "write"
    )
    assert row.external_receipt is not None
    response = TaskPublicationResponseDocument.model_validate(row.external_receipt["response"])
    response = response.model_copy(
        update={"raw_base64": base64.b64encode(b'{"success":true}').decode()}
    )
    row.external_receipt = {**row.external_receipt, "response": response.model_dump(mode="json")}
    row.result_digest = publication_checksum(response)
    with pytest.raises((InvalidMutation, ValueError)):
        await holder.reader._publications(
            cast(AsyncSession, f.p.database),
            source,
            rows,
            registrations,
            _EvidenceReads(f.p.artifacts, f.base.collector),
            f.base.collector,
            [],
        )


@pytest.mark.parametrize("completed", [False, True])
async def test_preview_activity_is_decoded_from_actual_sdk_payloads(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, completed: bool
) -> None:
    f, _rows, source, _registrations, _ = await publication_inventory(
        monkeypatch, tmp_path, "prepared"
    )
    original = source.runs[0].activities[0].fact
    assert isinstance(original, NativePublicationPreviewFact)
    codec = TemporalEvaluationHistoryReader(
        cast(Client, SimpleNamespace(data_converter=DATA_CONVERTER))
    )
    inputs = Payloads(payloads=await DATA_CONVERTER.encode([f.p.request]))
    result = (
        Payloads(payloads=await DATA_CONVERTER.encode([original.result])) if completed else None
    )
    fact = await codec._fact(PUBLICATION_PREVIEW, inputs, result, source.runs[0].target)
    assert isinstance(fact, NativePublicationPreviewFact) and fact.request == f.p.request
    assert (fact.result is not None) == completed
    c = f.p.request.opening.decision.inputs.context
    history = EvaluationInputHistory(
        source.runs[0].target,
        TaskWorkflowInput(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            correlation_id="synthetic",
            trace_id="a" * 32,
        ),
    )
    history.bootstrap = TaskAgentBootstrap(
        inputs=f.p.request.opening.decision.inputs,
        capabilities=(f.p.request.requirement.capability,),
    )
    history.check(fact, 2, 3 if completed else None)
    other_inputs = f.p.request.opening.decision.inputs.model_copy(update={"max_output_tokens": 999})
    different = fact.model_copy(
        update={
            "request": fact.request.model_copy(
                update={
                    "opening": fact.request.opening.model_copy(
                        update={
                            "decision": fact.request.opening.decision.model_copy(
                                update={"inputs": other_inputs}
                            )
                        }
                    )
                }
            )
        }
    )
    with pytest.raises(EvaluationNativeUnavailable, match="prepared_input_mismatch"):
        history.check(different, 4, 5)


async def test_preview_codec_does_not_accept_another_execution_principal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    f, _rows, source, _registrations, _ = await publication_inventory(
        monkeypatch, tmp_path, "prepared"
    )
    reader = TemporalEvaluationHistoryReader(
        cast(Client, SimpleNamespace(data_converter=DATA_CONVERTER))
    )
    payloads = Payloads(payloads=await DATA_CONVERTER.encode([f.p.request]))
    target = source.runs[0].target.model_copy(update={"execution_principal_id": uuid4()})
    with pytest.raises(EvaluationNativeUnavailable):
        await reader._fact(PUBLICATION_PREVIEW, payloads, None, target)
