"""Run-scoped registration proof through real HTTP and M1 observers with memory I/O."""

import hashlib
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
from fastapi import FastAPI
from gridcrew_api.privacy_http_inventory import route_inventory
from gridcrew_application.authorization import ResourceScope
from gridcrew_application.authorization_capture import observe_authorizations
from gridcrew_application.evaluation_privacy_operations import OwnedM1OperationCapture
from gridcrew_application.evaluation_privacy_operations_replay import build_operation_ledger
from gridcrew_application.evaluation_privacy_sealed_sources import SealedNativeEvent
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.evaluation_runs import require_evaluation_action
from gridcrew_application.policy import Action, policy_checksum
from gridcrew_contracts.evaluation_privacy_runtime import RuntimePrivacyBinding
from gridcrew_contracts.evaluation_runs import EvaluationRunReceipt
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability.privacy_http import PrivacyHTTP, current_native_http_exchange

from tests.fixtures.m3_evaluation_comparisons import make_receipt
from tests.test_m3_privacy_openings import capture, prepare
from tests.test_m3_privacy_witness_chain import reference


async def test_registration_replays_observed_run_iam_and_rejects_missing_or_foreign_records() -> (
    None
):
    x = await prepare()
    opening = await capture(x)
    ref = reference(opening)
    s = x.snapshot.model_copy(update={"privacy_opening": opening})
    receipt = make_receipt(s).model_copy(update={"created_by": x.f.subject.principal_id})
    record = EvaluationRunReadRecord(s, receipt)
    runtime = RuntimePrivacyBinding(
        scope=s.scope,
        run_id=s.run_id,
        source_plan_checksum=x.plan.checksum,
        snapshot_checksum=x.plan.snapshot_checksum,
        window_id=uuid4(),
    )
    events: list[SealedNativeEvent] = []
    epoch, producer = uuid4(), uuid4()

    def emit(kind: str, value: Any, raw: bytes = b"") -> None:
        events.append(
            SealedNativeEvent(
                kind, "business", value, raw, producer, epoch, len(events) + 1, (ref,)
            )
        )

    load = x.iam.load

    async def registration_policy(**kw: Any) -> Any:
        stored = await load(**kw)
        (grant,) = stored.grants
        actions = (*grant.actions, "evaluation:run")
        return replace(
            stored,
            grants=(
                replace(
                    grant,
                    actions=actions,
                    checksum=policy_checksum(
                        effect=grant.effect, actions=actions, conditions=grant.conditions
                    ),
                ),
            ),
        )

    x.iam.load = registration_policy
    ops = OwnedM1OperationCapture(
        SimpleNamespace(emit=emit),
        cast(Any, SimpleNamespace(current=lambda: None)),
        http_exchange=current_native_http_exchange,
    )
    x.artifacts._privacy_operations = ops
    app = FastAPI(openapi_url=None, docs_url=None, redoc_url=None)
    route = "/api/v1/employee-releases/{release_id}/evaluation-runs"

    @app.post(route, status_code=202, operation_id="start_candidate_evaluation_run")
    async def register(release_id: UUID) -> EvaluationRunReceipt:
        await require_evaluation_action(
            x.authorization,
            x.f.subject,
            Action.EVALUATION_RUN,
            ResourceScope(s.scope.tenant_id, s.scope.organization_id, s.scope.workspace_id),
            release_id,
            receipt.created_by,
        )
        await x.artifacts.get_artifact(x.f.subject, opening.artifact.artifact_id)
        ops.registration_dataset(s.run_id, x.f.dataset.snapshot)
        return receipt

    server = PrivacyHTTP(
        app,
        emit,
        lambda: observe_authorizations(max_checks=8192),
        inventory_reader=route_inventory,
        epoch=str(epoch),
        source_checksum="a" * 64,
        descriptor_checksum="b" * 64,
        enabled=True,
    )
    server.open_window(
        str(s.run_id), x.plan.checksum, payload_checksum(s.scope.model_dump(mode="json"))
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=cast(Any, server)), base_url="http://test"
    ) as client:
        result = await client.post(route.format(release_id=s.candidate.object_id))
    assert EvaluationRunReceipt.model_validate_json(result.content) == receipt
    assert server.close_window()["gaps"] == []
    assert current_native_http_exchange() is None

    def replay(rows: list[SealedNativeEvent]) -> Any:
        return build_operation_ledger(
            rows,
            SimpleNamespace(binding=runtime, source_checksum="c" * 64),
            runtime,
            frozenset(a.task_id for a in receipt.tasks),
            "test",
            record,
        )

    valid = replay(events)
    assert (
        valid.registration_checksum
        and "business_operation_original_task_unavailable" not in valid.gaps
    )
    start = next(e for e in events if e.kind == "m1_operation_start")
    end = next(e for e in events if e.kind == "m1_operation_end")
    source = next(e for e in events if e.kind == "evaluation_registration_dataset")
    assert start.payload["task_id"] is None
    assert start.payload["http_exchange_id"] == source.payload["http_exchange_id"]
    # Alter both the returned bytes and their checksums to exercise the scope check itself.
    foreign = json.dumps({**json.loads(end.raw), "workspace_id": str(uuid4())}).encode()
    wrong_scope = replace(
        end,
        raw=foreign,
        payload={
            **end.payload,
            "result_source": {
                "document_checksum": hashlib.sha256(foreign).hexdigest(),
                "size_bytes": len(foreign),
            },
        },
    )
    for original, substitute in (
        (source, None),
        (source, replace(source, raw=b"{}")),
        (start, replace(start, payload={**start.payload, "http_exchange_id": str(uuid4())})),
        (end, replace(end, epoch_id=uuid4())),
        (end, replace(end, payload={**end.payload, "actor_id": str(uuid4())})),
        (end, wrong_scope),
    ):
        rows = [e if e is not original else substitute for e in events]
        bad = replay([e for e in rows if e is not None])
        assert (
            not bad.registration_checksum
            and "business_operation_original_task_unavailable" in bad.gaps
        )
    # Omitting both storage records must still be detected by the independent HTTP IAM inventory.
    incomplete = replay([e for e in events if e is not start and e is not end])
    assert "run_registration_originals_unreconciled" in incomplete.gaps
