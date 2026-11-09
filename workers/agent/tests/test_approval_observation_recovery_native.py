"""Real Temporal retry/Replay with one declared native-query fault and SQL/IAM/blob doubles.

This does not prove the cause of the earlier intermittent timeout. It isolates a
read-only observation failure; no model, external Tool, PostgreSQL or S3 is used.
"""

import asyncio
import hashlib
import json
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal, cast

import pytest
from gridcrew_contracts import (
    ApprovalCommandMessage,
    ApprovalWorkflowOutcome,
    CommandProcessingResult,
)
from gridcrew_contracts.approval_authorizations import (
    APPROVAL_AUTHORIZATION_KIND,
    ApprovalDecisionAuthorizationBinding,
    ApprovalDecisionAuthorizationDocument,
    ApprovalDecisionAuthorizationEnvelope,
    approval_authorization_checksum,
    approval_authorization_identity,
)
from gridcrew_contracts.task_agent_approval_round import (
    ApprovalRoundPhase,
    TaskAgentApprovalWorkflowInput,
)
from gridcrew_temporal_workflows import DATA_CONVERTER, HumanApprovalWorkflow
from gridcrew_temporal_workflows.constants import (
    TASK_CONTROL_TASK_QUEUE,
    TASK_WORKFLOW_TASK_QUEUE,
)
from temporalio import activity
from temporalio.client import Client, WorkflowFailureError
from temporalio.service import RPCError, RPCStatusCode
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import Replayer, Worker

from tests.fixtures.m3_approval_round import ApprovalRoundFixture
from workers.agent.tests.test_agent_approval_round_native import (
    BUILD,
    ApprovalRoundParentProbe,
    RecordingRoundProof,
    RoundActivities,
)

Mode = Literal[
    "begin",
    "decide",
    "decide_after_flush",
    "before_write",
    "after_flush",
    "exhausted",
    "denied",
    "malformed",
]


class QueryFaultHandle:
    def __init__(self, actual: Any, mode: Mode) -> None:
        self.actual, self.mode = actual, mode

    def __getattr__(self, name: str) -> Any:
        return getattr(self.actual, name)

    async def query(self, *args: object, **kwargs: object) -> object:
        if self.mode == "malformed":
            return {"synthetic_invalid_frame": True}
        raise RPCError(
            "synthetic-only RPC observation fault",
            RPCStatusCode.PERMISSION_DENIED
            if self.mode == "denied"
            else RPCStatusCode.DEADLINE_EXCEEDED,
            b"",
        )


class QueryFaultClient:
    def __init__(self, actual: Client, mode: Mode) -> None:
        self.actual, self.mode = actual, mode

    def __getattr__(self, name: str) -> Any:
        return getattr(self.actual, name)

    def get_workflow_handle(
        self, workflow_id: str, *, run_id: str | None = None
    ) -> QueryFaultHandle:
        return QueryFaultHandle(
            self.actual.get_workflow_handle(workflow_id, run_id=run_id), self.mode
        )


class FaultingRoundProof(RecordingRoundProof):
    def __init__(self, client: Client, f: ApprovalRoundFixture, mode: Mode) -> None:
        super().__init__(client)
        self.f, self.mode = f, mode
        self.injected = False
        self.timeout_attempts: list[int] = []
        self.fault_attempts: list[int] = []
        self.phase_attempts: dict[str, list[int]] = {}

    @property
    def focus(self) -> ApprovalRoundPhase:
        return (
            "begin"
            if self.mode == "begin"
            else "decide"
            if self.mode.startswith("decide")
            else "timeout"
        )

    async def verify(
        self, request: TaskAgentApprovalWorkflowInput, phase: ApprovalRoundPhase
    ) -> None:
        if phase != self.focus:
            return await super().verify(request, phase)
        attempt = activity.info().attempt
        self.phase_attempts.setdefault(phase, []).append(attempt)
        if phase == "timeout":
            self.timeout_attempts.append(attempt)
        should_inject = self.mode == "exhausted" or (
            not self.injected
            and (self.mode not in {"after_flush", "decide_after_flush"} or bool(self.f.decisions))
        )
        if not should_inject:
            return await super().verify(request, phase)
        self.injected = True
        self.fault_attempts.append(attempt)
        original = self.client
        self.client = cast(Client, QueryFaultClient(original, self.mode))
        try:
            return await super().verify(request, phase)
        finally:
            self.client = original


class ObservedRoundActivities(RoundActivities):
    round_proof: FaultingRoundProof

    def __init__(self, client: Client, f: ApprovalRoundFixture, mode: Mode) -> None:
        super().__init__(client, f, "timeout")
        self.round_proof = FaultingRoundProof(client, f, mode)


@pytest.fixture
def round_cache() -> str:
    return str(Path(".tools/temporal-test-server").absolute())


@pytest.mark.integration
@pytest.mark.parametrize(
    "mode",
    [
        "begin",
        "decide",
        "decide_after_flush",
        "before_write",
        "after_flush",
        "exhausted",
        "denied",
        "malformed",
    ],
)
async def test_native_timeout_observation_recovers_or_stops_with_original_bounds(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, round_cache: str, mode: Mode
) -> None:
    f = await ApprovalRoundFixture.create(monkeypatch, prepare_subject=False)
    # Use a whole-second synthetic deadline, representable by the time-skipping
    # service, before the original subject is prepared. No verifier is weakened.
    f.request = f.request.model_copy(
        update={"deadline_at": f.request.deadline_at.replace(microsecond=0)}
    )
    environment = await WorkflowEnvironment.start_time_skipping(
        data_converter=DATA_CONVERTER, download_dest_dir=round_cache
    )
    async with environment as env:
        actions = ObservedRoundActivities(env.client, f, mode)
        async with (
            Worker(
                env.client,
                task_queue=TASK_CONTROL_TASK_QUEUE,
                activities=[
                    actions.prepare,
                    actions.begin,
                    actions.control.decide_approval,
                    actions.control.timeout_approval,
                ],
                max_heartbeat_throttle_interval=timedelta(milliseconds=20),
            ),
            Worker(
                env.client,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
                workflows=[ApprovalRoundParentProbe, HumanApprovalWorkflow],
                build_id=BUILD,
            ),
        ):
            handle = await env.client.start_workflow(
                ApprovalRoundParentProbe.run,
                f.request,
                id="approval-observation-" + f.task.id.hex,
                task_queue=TASK_WORKFLOW_TASK_QUEUE,
            )
            try:
                await asyncio.wait_for(actions.begun.wait(), timeout=12)
                initial_writes = f.blobs.writes
                initial_blobs, initial_metadata = dict(f.blobs.data), dict(f.blobs.meta)
                if mode in {"begin", "decide", "decide_after_flush"}:
                    command = f.command("approved")
                    result = await env.client.get_workflow_handle(
                        f.frame.child_workflow_id
                    ).execute_update(
                        "decide",
                        ApprovalCommandMessage(
                            tenant_id=f.task.tenant_id,
                            task_id=f.task.id,
                            approval_id=f.frame.approval_id,
                            command_id=command.command_id,
                            round=1,
                        ),
                        result_type=CommandProcessingResult,
                    )
                    assert result.phase == "completed"
                    outcome = await asyncio.wait_for(handle.result(), timeout=20)
                    assert outcome.decision == "approved" and outcome == result.approval_outcome
                    assert len(f.commands) == len(f.decisions) == 1
                    assert (
                        len(f.command_receipts) == 2
                    )  # one accepted and one completed, same command
                    assert {r.command_id for r in f.command_receipts} == {command.command_id}
                    assert sorted(
                        set(actions.round_proof.phase_attempts[actions.round_proof.focus])
                    ) == [1, 2]
                    assert actions.round_proof.fault_attempts == [1]
                elif mode in {"before_write", "after_flush"}:
                    outcome = await asyncio.wait_for(handle.result(), timeout=20)
                    assert isinstance(outcome, ApprovalWorkflowOutcome)
                    assert outcome.decision == "timed_out"
                    assert sorted(set(actions.round_proof.timeout_attempts)) == [1, 2]
                    assert actions.round_proof.fault_attempts == [1]
                    assert len(f.commands) == len(f.decisions) == 1
                    assert f.decisions[0].command_id == outcome.command_id
                    assert f.decisions[0].authorization_result == {
                        "source": "temporal_timer",
                        "allowed": False,
                    }
                    completed = [r for r in f.command_receipts if r.phase == "completed"]
                    assert len(completed) == 1 and completed[0].command_id == outcome.command_id
                else:
                    with pytest.raises(WorkflowFailureError):
                        await asyncio.wait_for(handle.result(), timeout=20)
                    expected = [1, 2, 3, 4, 5] if mode == "exhausted" else [1]
                    assert sorted(set(actions.round_proof.timeout_attempts)) == expected
                    assert not f.commands and not f.decisions and not f.command_receipts
                assert all(f.blobs.data[key] == raw for key, raw in initial_blobs.items())
                assert all(f.blobs.meta[key] == meta for key, meta in initial_metadata.items())
                if mode in {"begin", "decide", "decide_after_flush"}:
                    assert isinstance(outcome, ApprovalWorkflowOutcome)
                    _decision_archives(f, mode, initial_blobs, initial_writes, outcome)
                else:
                    assert f.blobs.writes == initial_writes
                    assert f.blobs.data == initial_blobs and f.blobs.meta == initial_metadata
            finally:
                # Retain actual, controlled native input/attempt/history on failures too.
                histories = [
                    await handle.fetch_history(),
                    await env.client.get_workflow_handle(f.frame.child_workflow_id).fetch_history(),
                ]
                await asyncio.to_thread(_save, tmp_path, mode, histories, actions.round_proof)
            before = (
                len(f.commands),
                len(f.decisions),
                len(f.command_receipts),
                len(f.usage_events),
                f.blobs.reads,
                f.blobs.writes,
            )
            replayer = Replayer(
                workflows=[ApprovalRoundParentProbe, HumanApprovalWorkflow],
                data_converter=DATA_CONVERTER,
                namespace=env.client.namespace,
            )
            for history in histories:
                await replayer.replay_workflow(history)
            assert before == (
                len(f.commands),
                len(f.decisions),
                len(f.command_receipts),
                len(f.usage_events),
                f.blobs.reads,
                f.blobs.writes,
            )


def _save(root: Path, mode: Mode, histories: list[Any], proof: FaultingRoundProof) -> None:
    for i, history in enumerate(histories):
        (root / f"{mode}-{i}-history.json").write_text(history.to_json())
    (root / f"{mode}-observation.json").write_text(
        json.dumps(
            {
                "timeout_attempts": proof.timeout_attempts,
                "fault_attempts": proof.fault_attempts,
                "phase_attempts": proof.phase_attempts,
                "last_rejection": proof.reason,
            },
            indent=2,
        )
        + "\n"
    )


def _decision_archives(
    f: ApprovalRoundFixture,
    mode: Mode,
    initial_blobs: dict[str, bytes],
    initial_writes: int,
    outcome: ApprovalWorkflowOutcome,
) -> None:
    # A human decision archives its actual IAM. A failure after flush rolls back
    # SQL, retaining one uncommitted private original before the successful retry.
    expected = 2 if mode == "decide_after_flush" else 1
    additions = set(f.blobs.data) - set(initial_blobs)
    assert f.blobs.writes == initial_writes + expected and len(additions) == expected
    envelopes = {}
    for key in additions:
        raw = f.blobs.data[key]
        checksum = hashlib.sha256(raw).hexdigest()
        envelope = ApprovalDecisionAuthorizationEnvelope.model_validate_json(raw)
        assert key == (
            f"test/tenants/{f.task.tenant_id}/approval-authorizations/"
            f"{outcome.command_id}/{checksum}.bin"
        )
        assert f.blobs.meta[key] == ("application/octet-stream", checksum)
        assert (
            envelope.message.tenant_id,
            envelope.message.task_id,
            envelope.message.approval_id,
            envelope.message.command_id,
            envelope.message.round,
        ) == (f.task.tenant_id, f.task.id, f.frame.approval_id, outcome.command_id, f.frame.round)
        assert envelope.outcome.decision == "approved"
        envelopes[key] = envelope
    evidence = [
        row for row in f.evidence.values() if row.source_kind == APPROVAL_AUTHORIZATION_KIND
    ]
    assert len(evidence) == 1 and evidence[0].id == approval_authorization_identity(
        outcome.command_id
    )
    document = ApprovalDecisionAuthorizationDocument.model_validate(
        evidence[0].verification_details
    )
    assert evidence[0].checksum == approval_authorization_checksum(document)
    binding = ApprovalDecisionAuthorizationBinding.model_validate(
        f.decisions[0].authorization_result["original_authorization"]
    )
    assert (binding.evidence_id, binding.evidence_checksum) == (
        evidence[0].id,
        evidence[0].checksum,
    )
    assert document.object_key in envelopes
    accepted = envelopes[document.object_key]
    assert (
        accepted.outcome == outcome
        and accepted.decision_id == document.decision_id == f.decisions[0].id
    )
    raw = f.blobs.data[document.object_key]
    assert document.body_checksum == hashlib.sha256(raw).hexdigest() and document.body_bytes == len(
        raw
    )
    assert len({envelope.decision_id for envelope in envelopes.values()}) == expected
