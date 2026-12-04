"""Confirm one already delivered first case from its original protected sources; no model I/O."""

import argparse
import asyncio
import hashlib
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

from gridcrew_api.evaluation_reads import _evaluation_result_reader
from gridcrew_api.reference_runtime import create_prepared_reference_runtime
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_timings import observe_case_timing
from gridcrew_config.worker_collectors import load_worker_collectors
from gridcrew_contracts.evaluation_deliveries import EvaluationCaseDeliverySources
from gridcrew_contracts.evaluation_native import EvaluationCaseNativeSources
from gridcrew_contracts.gateways import ModelCallReceipt
from gridcrew_contracts.model_first_business import (
    FirstBusinessApproval,
    FormalFirstBusinessApproval,
    first_evaluation_case,
)
from gridcrew_contracts.model_preparation import EstimatedModelPreparationDocument
from gridcrew_contracts.model_targets import ModelAccountAccessDocument
from gridcrew_model_gateway.chat_reply import decode_chat_reply
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_observability.privacy_http import MAX_AUTH_BYTES, MAX_BODY_BYTES, MAX_WINDOW_BYTES
from gridcrew_observability.privacy_sealed_host import NativeRecord, http_exchange_issues
from gridcrew_persistence.model_call_models import ModelCall, ModelCallStoredReceipt
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_first_business import read_used_basis, record_evidence
from gridcrew_persistence.model_observations import SqlModelTransportObservations
from gridcrew_persistence.models import ActivityOperation, Evidence
from gridcrew_persistence.worker_collectors import resolve_worker_collectors
from gridcrew_worker_agent.evaluation_privacy_sealing import iter_native_journal
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from scripts.m3_formal_first_delivery import verify_formal_delivery
from scripts.m3_reference_runtime_package import load, service_settings


def require_clean_http_prefix(
    path: Path, route_source: Mapping[str, Any], *, require_complete_boundary: bool = True
) -> int:
    """Check recorded exchanges. A mid-run observation may include pending responses."""
    opening = route_source["http_opening"]
    binding_keys = ("epoch", "app_instance", "descriptor_checksum", "source_checksum")
    sequence = opening["opening_sequence"]
    window_body_bytes = 0
    seen_opening = False
    active: dict[str, list[NativeRecord]] = {}
    ended: set[str] = set()
    eof: set[str] = set()
    for kind, row, raw in iter_native_journal(path, live=True):
        if not kind.startswith("http_"):
            continue
        if kind == "http_opening":
            if (
                seen_opening
                or row != opening
                or hashlib.sha256(raw).hexdigest() != route_source["inventory_raw_sha256"]
            ):
                raise InvalidMutation("API journal differs from the live registered opening")
            seen_opening = True
            continue
        if (
            not seen_opening
            or any(row.get(key) != opening[key] for key in binding_keys)
            or ("run_id" in row and row["run_id"] != opening["run_id"])
            or kind in {"http_closing", "http_window_inspection"}
        ):
            raise InvalidMutation("Continuation requires the same open API capture")
        if kind == "http_response_body_excluded" or row.get("gaps"):
            raise InvalidMutation("API capture already reported an evidence gap")
        exchange = row.get("exchange_id")
        if not isinstance(exchange, str) or not exchange:
            raise InvalidMutation("API exchange identity is missing")
        if kind == "http_exchange_start":
            sequence += 1
            if row.get("sequence") != sequence or exchange in active or exchange in ended:
                raise InvalidMutation("API exchange starts differ from the registered sequence")
            active[exchange] = []
        elif exchange not in active:
            raise InvalidMutation("API record has no matching open exchange")
        elif kind == "http_response_chunk" and exchange in eof:
            raise InvalidMutation("API sent a body chunk after its completed response")
        elif kind == "http_response_eof_sent":
            eof.add(exchange)
        if kind == "http_response_chunk":
            window_body_bytes += len(raw)
            if len(raw) > MAX_BODY_BYTES or window_body_bytes > MAX_WINDOW_BYTES:
                raise InvalidMutation("API response exceeds the registered capture limits")
        elif kind in {"http_original_authorizations", "http_public_response_headers"}:
            if len(raw) > MAX_AUTH_BYTES:
                raise InvalidMutation("API response evidence exceeds its native capture limit")
        elif raw:
            raise InvalidMutation("Unexpected payload on an API response control record")
        active[exchange].append((kind, row, raw))
        if kind == "http_exchange_end":
            if row.get("gaps") != []:
                raise InvalidMutation("API exchange lacks its original completeness record")
            issues = http_exchange_issues(opening, active.pop(exchange))
            if issues:
                raise InvalidMutation("API exchange failed original checks: " + ", ".join(issues))
            eof.discard(exchange)
            ended.add(exchange)
    if not seen_opening:
        raise InvalidMutation("API journal is missing its registered opening")
    if require_complete_boundary and (active or not ended):
        raise InvalidMutation("Continuation requires a complete live API response boundary")
    return len(ended)


def verified_delivery(
    approval: FirstBusinessApproval,
    native: EvaluationCaseNativeSources,
    delivery: EvaluationCaseDeliverySources,
) -> int:
    timing = observe_case_timing(native)
    case_id = first_evaluation_case(approval.run_id)
    expected = next(c for c in evaluation_preset().cases if c.case_id == case_id)
    if (
        expected.slice != "normal"
        or expected.expected_disposition != "execute"
        or (native.run_id, native.task_id, native.case_id, native.round_number)
        != (approval.run_id, approval.task_id, expected.case_id, 1)
        or (delivery.run_id, delivery.task_id, delivery.case_id, delivery.round_number)
        != (native.run_id, native.task_id, native.case_id, native.round_number)
        or native.runs[-1].status != "completed"
        or timing.automatic_ns is None
        or timing.known_human_wait_ns
        or timing.automatic_ns > 90_000_000_000
        or any(r.timing is None or r.timing.human_waits for r in native.runs)
        or delivery.verification != "recorded_graph_verified"
        or not delivery.effective_final_delivery
        or delivery.original_receipt is None
        or delivery.output is None
        or delivery.evidence_id is None
        or delivery.output.artifact_id == delivery.evidence_id
        or delivery.missing_fact_keys
        or delivery.unobservable_fact_keys
        or delivery.unmapped_result_ids
        or {f.fact_key: json.loads(f.value_json) for f in delivery.facts}
        != {f.fact_key: json.loads(f.value_json) for f in expected.expected_facts}
        or not set(expected.expected_references)
        <= set(delivery.references)
        <= set(expected.input_fixture_references)
    ):
        raise InvalidMutation("First delivery, verified facts, native closure or time gate failed")
    return timing.automatic_ns


async def confirm(plan: Path) -> dict[str, object]:
    settings = service_settings(load(plan), "api")
    if settings.env != "development" or bool(settings.m3_formal_first_business_approval) == bool(
        settings.m3_first_business_approval
    ):
        raise InvalidMutation("An approved local M3 business runtime is required")
    approval: FirstBusinessApproval | FormalFirstBusinessApproval
    if settings.m3_formal_first_business_approval:
        approval = FormalFirstBusinessApproval.model_validate_json(
            settings.m3_formal_first_business_approval
        )
    else:
        assert settings.m3_first_business_approval is not None
        approval = FirstBusinessApproval.model_validate_json(settings.m3_first_business_approval)
    runtime = await create_prepared_reference_runtime(settings, enabled=True)
    try:
        manifest = load_worker_collectors(settings.worker_collectors_path)
        if manifest is None or runtime.temporal_client is None:
            raise InvalidMutation("Configured collector or Temporal client is unavailable")
        subject = (
            await resolve_worker_collectors(
                runtime.engine, manifest, approval.scope.tenant_id, ("model",)
            )
        )["model"]
        if subject.principal_id == approval.executor_id:
            raise InvalidMutation("First business confirmation requires an independent collector")
        delivery_facts: dict[str, object] = {}
        if isinstance(approval, FirstBusinessApproval):
            adjudication = _evaluation_result_reader(
                runtime, runtime.temporal_client, usage_based=True
            )._adjudications
            run = await runtime.evaluation_run_queries._read(subject, approval.run_id)
            adjudication._rules(run)
            native = await adjudication._native.read_case(
                subject, approval.run_id, 1, first_evaluation_case(approval.run_id)
            )
            contents = await adjudication._contents.read(subject, native)
            if adjudication._deliveries is None:
                raise InvalidMutation("Original delivery source is unavailable")
            delivery = await adjudication._deliveries.read(subject, run, native, contents)
            elapsed = verified_delivery(approval, native, delivery)
            assert delivery.output is not None
            delivery_facts = {
                "run_id": str(approval.run_id),
                "delivery": delivery.output.model_dump(mode="json"),
                "evidence_id": str(delivery.evidence_id),
                "automatic_ns": elapsed,
            }
        sessions = async_sessionmaker(runtime.engine, expire_on_commit=False)
        transport = SqlModelTransportObservations(
            sessions,
            runtime.authorization,
            subject,
            runtime.object_store,
            normalize_transport_receipt,
            environment=settings.env.value,
        )
        async with sessions() as session, session.begin():
            used, approved = (
                await session.get(Evidence, approval.use_id),
                await session.get(Evidence, approval.primary_id),
            )
            if used is None or approved is None or used.tenant_id != approval.scope.tenant_id:
                raise InvalidMutation("Original first business send is unavailable")
            call = await session.get(ModelCall, UUID(used.request_id))
            if call is None or call.state != "received" or call.attempt_count != 1:
                raise InvalidMutation("First business send lacks one received original attempt")
            request = _request(call)
            rows = tuple(
                await session.scalars(
                    select(ModelCallStoredReceipt)
                    .where(
                        ModelCallStoredReceipt.tenant_id == used.tenant_id,
                        ModelCallStoredReceipt.call_id == call.id,
                        ModelCallStoredReceipt.attempt_number == 1,
                    )
                    .limit(3)
                )
            )
            if not rows:
                raise InvalidMutation("Original business receipt has not been committed")
            receipt = ModelCallReceipt.model_validate(rows[0].body)
            verified = await transport.read_consistent_observation(session, request, receipt)
            wire = verified.context
            operation = await session.get(ActivityOperation, (used.tenant_id, call.operation_id))
            if operation is None:
                raise InvalidMutation("Original first business preparation is unavailable")
            prepared = EstimatedModelPreparationDocument.model_validate(operation.external_receipt)
            pin = next(p for p in prepared.quote_pins if p.target == wire.send.target)
            basis = await read_used_basis(session, approved, request, wire.send, pin)
            if (
                basis.approval != approval
                or wire.http_status != 200
                or wire.received_at is None
                or wire.received_at > request.deadline
                or not wire.provider_request_id
                or not wire.received_at <= datetime.now(UTC) < approval.expires_at
            ):
                raise InvalidMutation("First business receipt has no current verified HTTP 200")
            reply = decode_chat_reply(
                wire.send.target.provider_profile,
                200,
                verified.body,
                provider_request_id=wire.provider_request_id,
            )
            if (
                reply.disposition != "candidate"
                or not reply.completion_id
                or reply.usage_status != "reported"
                or reply.actual_model != wire.send.target.model
                or reply.usage != receipt.usage
                or not 0 < (reply.usage.input_tokens or 0) <= request.max_input_tokens
                or not 0 < (reply.usage.output_tokens or 0) <= request.max_output_tokens
            ):
                raise InvalidMutation("Actual model, completion or measured usage differs")
            document = ModelAccountAccessDocument(
                profile="gridcrew.model.account-access.v1",
                target=wire.send.target,
                observed_at=wire.received_at,
                expires_at=approval.expires_at,
                provider_request_id=wire.provider_request_id,
            )
            if isinstance(approval, FormalFirstBusinessApproval):
                delivery_facts = await verify_formal_delivery(
                    runtime, session, subject, approval, request, wire.send, rows[0].id
                )
            originals = {
                **delivery_facts,
                "task_id": str(approval.task_id),
                "call_id": str(call.id),
                "receipt_id": str(rows[0].id),
                "observation_id": str(receipt.evidence_ids[0]),
                "body_sha256": reply.response_checksum,
                "body_bytes": len(verified.body),
                "input_tokens": receipt.usage.input_tokens,
                "output_tokens": receipt.usage.output_tokens,
                "use_id": str(approval.use_id),
            }
            previous = await session.get(Evidence, approval.access_id)
            if previous is None:
                await record_evidence(
                    session,
                    verified.grant.context,
                    approval.scope,
                    approval.access_id,
                    "model_account_access_v1",
                    wire.send.target.base_url,
                    wire.provider_request_id,
                    wire.send.target.model,
                    wire.received_at,
                    document.model_dump(mode="json"),
                    originals=originals,
                )
            elif previous.verification_details != document.model_dump(mode="json"):
                raise InvalidMutation("Original confirmed business access differs")
            return originals
    finally:
        await runtime.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime-plan", required=True, type=Path)
    args = parser.parse_args()
    print(json.dumps(asyncio.run(confirm(args.runtime_plan)), ensure_ascii=False))
