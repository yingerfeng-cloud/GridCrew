"""Actual source service/claim compiler over explicit authorized/native transport ports.

The original business rows use the real reader and declared SQL/IAM fixtures.
The native current-rights and raw-transport ports are explicit software ports;
there are no live Temporal, database, provider or original-runtime operations.
"""

import asyncio
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from gridcrew_application import AuthorizationDenied, AuthorizationSubject, InvalidMutation
from gridcrew_application import evaluation_history_member_sources as source_module
from gridcrew_application.evaluation_history_member_sources import (
    EvaluationHistoryMemberSourceService,
)
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_contracts.evaluation_history_boundary import (
    NativeHistoryDescendantRun,
    NativeHistoryDescendantSources,
    descendant_history_verifier_checksum,
)
from gridcrew_contracts.evaluation_history_member_sources import EvaluationCaseHistoryMemberSources
from gridcrew_contracts.evaluation_history_members import NativeHistoryMemberInventory
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeTarget,
    EvaluationNativeUnavailable,
)
from gridcrew_contracts.evaluation_preparations import EvaluationCasePreparationSources
from gridcrew_temporal_workflows.evaluation_history_boundary import observe_history_boundary
from gridcrew_temporal_workflows.evaluation_history_members import observe_history_members
from temporalio.api.common.v1 import Payload
from temporalio.api.history.v1 import HistoryEvent
from temporalio.exceptions import CancelledError

from tests.test_m3_history_members import checksum
from tests.test_m3_history_registration_contents import example


@dataclass
class Ports:
    subject: AuthorizationSubject
    native: EvaluationCaseNativeSources
    preparations: EvaluationCasePreparationSources
    events: list[HistoryEvent]
    current: AsyncMock
    targets: list[tuple[EvaluationNativeTarget, str, str]]
    after_raw: Any = None
    wrong_owner: bool = False

    async def read_members(
        self,
        target: EvaluationNativeTarget,
        *,
        expected_history_checksum: str,
        workflow_type: str = "DigitalEmployeeTaskWorkflow",
    ) -> NativeHistoryMemberInventory:
        self.targets.append((target, expected_history_checksum, workflow_type))
        returned_target = (
            target.model_copy(update={"workflow_id": "foreign-workflow"})
            if self.wrong_owner
            else target
        )
        inventory = observe_history_members(
            self.events, target=returned_target, history_checksum=expected_history_checksum
        )
        if self.after_raw is not None:
            self.after_raw()
        return inventory

    def service(self) -> EvaluationHistoryMemberSourceService:
        return EvaluationHistoryMemberSourceService(
            cast(EvaluationCaseNativeSourceService, SimpleNamespace(read_case=self.current)),
            self,
        )


async def ports(monkeypatch: pytest.MonkeyPatch) -> Ports:
    fixture, _, events = await example(monkeypatch)
    run = fixture.native.runs[0]
    digest = checksum(events)
    run = run.model_copy(
        update={
            "history_checksum": digest,
            "timing": run.timing.model_copy(update={"history_checksum": digest})
            if run.timing
            else None,
        }
    )
    fixture.native = fixture.native.model_copy(update={"runs": (run,)})
    preparations = await fixture.collect()
    return Ports(
        fixture.subject,
        fixture.native,
        preparations,
        events,
        AsyncMock(return_value=fixture.native),
        [],
    )


async def test_real_private_read_produces_only_bounded_source_and_claim_summaries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    result = await p.service().read(p.subject, p.native, p.preparations)
    assert isinstance(result, EvaluationCaseHistoryMemberSources)
    assert len(result.inventories) == result.claims.run_count == 1
    assert result.claims.expected_members == result.inventories[0].member_count
    assert result.claims.status == "not_recheckable"
    assert result.case_privacy == "not_established"
    assert p.current.await_count == 2 and len(p.targets) == 1
    for call in p.current.await_args_list:
        assert call.args == (p.subject, p.native.run_id, p.native.round_number, p.native.case_id)
    target, expected, workflow_type = p.targets[0]
    assert target == p.native.runs[0].target
    assert expected == p.native.runs[0].history_checksum
    assert workflow_type == "DigitalEmployeeTaskWorkflow"
    wire = result.model_dump_json()
    assert all(
        private not in wire
        for private in ("value_base64", "raw_event_base64", '"members":', '"claims":[')
    )


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_current_native_scope_and_approval_read_revocation_prevent_any_receipt(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    p = await ports(monkeypatch)
    error = AuthorizationDenied("synthetic-current-native-read-revoked")
    p.current.side_effect = [error] if phase == "before" else [p.native, error]
    with pytest.raises(AuthorizationDenied) as observed:
        await p.service().read(p.subject, p.native, p.preparations)
    assert observed.value is error
    assert len(p.targets) == (0 if phase == "before" else 1)


@pytest.mark.parametrize("phase", ["before", "after"])
async def test_changed_original_case_is_not_followed_or_returned(
    monkeypatch: pytest.MonkeyPatch,
    phase: str,
) -> None:
    p = await ports(monkeypatch)
    altered = p.native.model_copy(update={"run_checksum": "e" * 64})
    assert altered.run_checksum != p.native.run_checksum
    p.current.side_effect = [altered] if phase == "before" else [p.native, altered]
    with pytest.raises(EvaluationNativeUnavailable, match="member_original_changed"):
        await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == (0 if phase == "before" else 1)


async def test_foreign_raw_history_owner_never_becomes_a_summary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    p.wrong_owner = True
    with pytest.raises(EvaluationNativeUnavailable, match="member_source_changed"):
        await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == 1


async def test_current_implementation_pin_is_rechecked_after_complete_raw_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    current_pin = [source_module.history_member_sources_verifier_checksum()]
    monkeypatch.setattr(
        source_module, "history_member_sources_verifier_checksum", lambda: current_pin[0]
    )
    p.after_raw = lambda: current_pin.__setitem__(0, "f" * 64)
    with pytest.raises(InvalidMutation, match="implementation changed"):
        await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == 1 and p.current.await_count == 2


@pytest.mark.parametrize("error", [asyncio.CancelledError(), CancelledError()])
async def test_both_cancellation_objects_escape_without_being_downgraded_to_coverage_gap(
    monkeypatch: pytest.MonkeyPatch,
    error: BaseException,
) -> None:
    p = await ports(monkeypatch)
    p.current.side_effect = error
    with pytest.raises(type(error)) as observed:
        await p.service().read(p.subject, p.native, p.preparations)
    assert observed.value is error and not p.targets


def descendants(p: Ports, *, missing: bool) -> None:
    root = p.native.runs[0]
    value = NativeHistoryDescendantSources(
        parent_history_checksum=root.history_checksum,
        verifier_checksum=descendant_history_verifier_checksum(),
        expected_children_checksum="a" * 64,
        expected_child_count=1,
        runs=()
        if missing
        else (
            NativeHistoryDescendantRun(
                namespace=root.target.namespace,
                workflow_id="approval-original",
                run_id="approval-run",
                parent_workflow_id=root.target.workflow_id,
                parent_run_id=root.target.run_id,
                initiated_event_id=1,
                previous_run_id=None,
                status="completed",
                observation=observe_history_boundary(p.events, history_checksum=checksum(p.events)),
            ),
        ),
        unverified_codes=("child_collection_timeout",) if missing else (),
    )
    p.native = p.native.model_copy(
        update={"runs": (root.model_copy(update={"descendant_histories": value}),)}
    )
    p.preparations = p.preparations.model_copy(
        update={"native_source_checksum": native_model_source_checksum(p.native)}
    )
    p.current.return_value = p.native


async def test_every_known_child_is_read_with_same_task_scope_and_counted_as_unclaimed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    descendants(p, missing=False)
    result = await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == len(result.inventories) == result.claims.run_count == 2
    root, child = (target for target, _, _ in p.targets)
    assert (child.tenant_id, child.task_id, child.organization_id, child.workspace_id) == (
        root.tenant_id,
        root.task_id,
        root.organization_id,
        root.workspace_id,
    )
    assert (child.workflow_id, child.run_id) == ("approval-original", "approval-run")
    assert p.targets[1][2] == "HumanApprovalWorkflow"
    assert result.claims.status == "not_recheckable"
    assert result.claims.missing_members >= result.inventories[1].member_count


async def test_missing_child_never_discards_a_known_root_credential_violation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = await ports(monkeypatch)
    p.events[0].workflow_execution_started_event_attributes.header.fields["authorization"].CopyFrom(
        Payload(metadata={"encoding": b"json/plain"}, data=b'"Bearer syntheticcredentialvalue"')
    )
    run = p.native.runs[0]
    digest = checksum(p.events)
    p.native = p.native.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "history_checksum": digest,
                        "history_bytes": sum(event.ByteSize() for event in p.events),
                        "timing": run.timing.model_copy(update={"history_checksum": digest})
                        if run.timing
                        else None,
                    }
                ),
            )
        }
    )
    descendants(p, missing=True)
    result = await p.service().read(p.subject, p.native, p.preparations)
    assert len(p.targets) == 1
    assert result.claims.status == "failed"
    assert "native_member_violation" in result.claims.violation_codes
    assert "native_run_member_inventory_differs" in result.claims.unverified_codes
    assert "syntheticcredentialvalue" not in result.model_dump_json()
