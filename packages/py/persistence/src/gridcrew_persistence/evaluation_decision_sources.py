"""Read original validation/repair Evidence, never reuse live execution or write Evidence."""

import asyncio
import base64
import hashlib
from datetime import UTC, datetime
from importlib.resources import files
from types import MappingProxyType
from typing import Literal
from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.agent_decisions import (
    AgentDecisionChecker,
    AgentDecisionError,
    HistoricalAgentDecisionCheck,
    decision_identity,
)
from gridcrew_application.artifacts import ArtifactService, EvidenceRecord
from gridcrew_application.evaluation_cohorts import V58_DECISION_VERIFIER, uses_v58_original_sources
from gridcrew_application.evaluation_decision_sources import HistoricalDecisionAnalysis
from gridcrew_application.evaluation_message_sources import HistoricalModelMessageReader
from gridcrew_application.evaluation_model_sources import EvaluationModelSourceReader
from gridcrew_application.gateways import StructuredOutputError
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_repairs import repair_messages
from gridcrew_application.policy import Action
from gridcrew_application.position_blueprints import match_platform_position_template
from gridcrew_contracts.acceptance_decisions import AcceptanceAgentDecisionV2
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.evaluation_decisions import (
    EvaluationCaseDecisionSources,
    HistoricalDecisionSource,
    HistoricalRepairSource,
)
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    NativeCognitionFact,
    NativePlanFact,
)
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.model_input_estimates import EstimatedModelInputEnvelopeDocument
from gridcrew_contracts.model_observations import (
    ModelObservationDocumentV2,
    ModelSendSnapshot,
    ModelWireContext,
)
from gridcrew_contracts.model_repairs import (
    REPAIR_KIND,
    REPAIR_SOURCE,
    STRUCTURAL_REASONS,
    ModelRepairDocument,
    repair_evidence_id,
)
from gridcrew_contracts.model_sending import ModelInputEnvelopeDocument
from gridcrew_contracts.task_agent import TaskAgentInputRequirement
from gridcrew_domain.assembly import payload_checksum
from pydantic import TypeAdapter
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.agent_decision_evidence import (
    KIND,
    NAMESPACE,
    SOURCE,
    CandidateDecoder,
    _reference,
)
from gridcrew_persistence.evaluation_case_materialization import CaseSourceMaterialization
from gridcrew_persistence.evaluation_model_sources import _EvidenceReads, _rows, _value
from gridcrew_persistence.evaluation_request_inputs import required_evaluation_observations
from gridcrew_persistence.model_calls import _request
from gridcrew_persistence.model_input_evidence import ESTIMATED_KIND
from gridcrew_persistence.model_observation_documents import (
    ModelSourceBlobs,
    observation_document,
    read_model_bytes,
    read_observation_bytes,
)
from gridcrew_persistence.models import EmployeeRelease, Evidence
from gridcrew_persistence.selected_permissions import require_current_actions


def _observed_input_requirements(
    checked: HistoricalAgentDecisionCheck,
) -> tuple[TaskAgentInputRequirement, ...]:
    declared = {(v.step_key, v.parameter): v for v in checked.proposal.missing_inputs}
    actual = {(s.proposal.step_key, p): s for s in checked.steps for p in s.missing_parameters}
    if declared.keys() != actual.keys() or len(declared) != len(checked.proposal.missing_inputs):
        raise InvalidMutation("Historical input declarations differ from checked parameters")
    result = []
    for key, parameter in sorted(actual):
        step = actual[key, parameter]
        field = step.contract.input_type.model_fields.get(parameter)
        if (
            field is None
            or declared[key, parameter].input_schema_checksum
            != step.contract.binding.input_schema_checksum
        ):
            raise InvalidMutation("Historical missing input has no exact deployed Schema")
        result.append(
            TaskAgentInputRequirement(
                step_key=key,
                capability=step.proposal.capability,
                parameter=parameter,
                input_schema_checksum=step.contract.binding.input_schema_checksum,
                parameter_schema_checksum=payload_checksum(
                    TypeAdapter(field.rebuild_annotation()).json_schema()
                ),
            )
        )
    return tuple(result)


def _stamp(rows: tuple[Evidence, ...]) -> str:
    return payload_checksum(
        [{k: _value(getattr(row, k)) for k in row.__mapper__.column_attrs.keys()} for row in rows]
    )


async def _manifest(
    session: AsyncSession, tenant: UUID, calls: tuple[UUID, ...]
) -> tuple[Evidence, ...]:
    rows = tuple(
        await session.scalars(
            select(Evidence)
            .where(
                Evidence.tenant_id == tenant,
                Evidence.source_kind.in_((KIND, REPAIR_KIND)),
                Evidence.verification_details["call_id"].astext.in_([str(c) for c in calls]),
            )
            .order_by(Evidence.id)
            .limit(101)
            .execution_options(populate_existing=True)
        )
    )
    if (
        sum(r.source_kind == KIND for r in rows) > 64
        or sum(r.source_kind == REPAIR_KIND for r in rows) > 36
        or len({r.id for r in rows}) != len(rows)
    ):
        raise InvalidMutation("Historical validation/repair source bound exceeded")
    return rows


class SqlEvaluationDecisionSources:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        models: EvaluationModelSourceReader,
        authorization: AuthorizationService,
        artifacts: ArtifactService,
        blobs: ModelSourceBlobs,
        checker: AgentDecisionChecker,
        decoder: CandidateDecoder,
        *,
        environment: str,
        messages: HistoricalModelMessageReader | None = None,
        estimated_inputs_enabled: bool = False,
        materialization: CaseSourceMaterialization | None = None,
    ) -> None:
        self._materialization = materialization
        if environment not in {"local", "test", "development", "staging", "production"}:
            raise ValueError("explicit historical decision storage environment required")
        self._sessions, self._models, self._authorization = sessions, models, authorization
        self._artifacts, self._blobs, self._checker, self._decoder = (
            artifacts,
            blobs,
            checker,
            decoder,
        )
        self._environment = environment
        self._message_sources = messages
        self._estimated_inputs_enabled = estimated_inputs_enabled
        from gridcrew_application.historical_descriptors import (
            historical_descriptor_verifier_checksum,
        )

        self._checksum = payload_checksum(
            {
                "decoder": decoder.checksum,
                "capabilities": checker.capabilities_checksum,
                "sources": {
                    f"{package}/{name}": hashlib.sha256(
                        files(package).joinpath(name).read_bytes()
                    ).hexdigest()
                    for package, names in (
                        (
                            "gridcrew_application",
                            (
                                "agent_decisions.py",
                                "source_observations.py",
                                "acceptance_decisions.py",
                                "position_blueprints.py",
                                "gateways.py",
                                "model_repairs.py",
                                "evaluation_input_rechecks.py",
                                "evaluation_message_sources.py",
                                "authorization_capture.py",
                                "historical_model_authorization.py",
                                "evaluation_model_egress.py",
                                "model_egress_capture.py",
                                "authorization.py",
                                "policy.py",
                            ),
                        ),
                        (
                            "gridcrew_contracts",
                            (
                                "agent_decisions.py",
                                "source_observations.py",
                                "acceptance_decisions.py",
                                "agent_evidence.py",
                                "acceptance_wire_v3.py",
                                "model_repairs.py",
                                "json_values.py",
                                "evaluation_decisions.py",
                                "task_agent.py",
                                "evaluation_models.py",
                                "evaluation_inputs.py",
                                "evaluation_messages.py",
                                "gateways.py",
                                "model_observations.py",
                                "model_sending.py",
                                "model_authorizations.py",
                                "model_egress.py",
                            ),
                        ),
                        (
                            "gridcrew_persistence",
                            (
                                "evaluation_decision_sources.py",
                                "evaluation_model_sources.py",
                                "evaluation_model_inputs.py",
                                "evaluation_message_sources.py",
                                "historical_model_revisions.py",
                                "model_observation_documents.py",
                                "agent_decision_evidence.py",
                                "model_calls.py",
                                "model_authorizations.py",
                                "selected_permissions.py",
                                "model_budget_admission.py",
                                "evaluation_request_inputs.py",
                                "model_input_exports.py",
                                "task_input_revisions.py",
                            ),
                        ),
                    )
                    for name in names
                },
            }
        )
        self._checksum = payload_checksum(
            {
                "current_reader": self._checksum,
                "historical_descriptors": historical_descriptor_verifier_checksum(),
            }
        )

    async def _release(
        self, session: AsyncSession, subject: AuthorizationSubject, request: ModelCallRequest
    ) -> AssembledReleaseSnapshot:
        c = request.context
        await require_current_actions(
            self._authorization,
            subject,
            (
                (
                    AuthorizationRequest(
                        Action.EMPLOYEE_RELEASE_READ.value,
                        "employee_release",
                        c.release.object_id,
                        ResourceScope(
                            c.release.scope.tenant_id,
                            c.release.scope.organization_id,
                            c.release.scope.workspace_id,
                        ),
                    ),
                    ResourceAttributes(),
                ),
            ),
        )
        row = await session.scalar(
            select(EmployeeRelease)
            .where(
                EmployeeRelease.tenant_id == subject.tenant_id,
                EmployeeRelease.id == c.release.object_id,
            )
            .execution_options(populate_existing=True)
        )
        if (
            row is None
            or (row.id, row.tenant_id, row.release_version, row.checksum, row.source_kind)
            != (
                c.release.object_id,
                c.scope.tenant_id,
                c.release.version,
                c.release.checksum,
                "assembly",
            )
            or payload_checksum(row.snapshot) != c.release.checksum
        ):
            raise InvalidMutation("Historical decision Release is unavailable or changed")
        return AssembledReleaseSnapshot.model_validate(row.snapshot)

    async def _decision(
        self,
        session: AsyncSession,
        subject: AuthorizationSubject,
        evidence: EvidenceRecord,
        request: ModelCallRequest,
        send: ModelSendSnapshot,
        receipt_id: UUID,
        receipt: ModelCallReceipt,
        receipt_hash: str,
        reads: _EvidenceReads,
        release: AssembledReleaseSnapshot,
        models: EvaluationCaseModelSources,
    ) -> tuple[HistoricalDecisionSource, HistoricalAgentDecisionCheck | None]:
        doc = AgentDecisionEvidenceDocument.model_validate(evidence.verification_details)
        c = request.context
        facts = doc.model_dump(
            mode="json",
            exclude={"profile", "checked_at", "body_checksum", "body_bytes", "object_key"},
        )
        observation = await reads.get_evidence(subject, doc.observation_evidence_id)
        observed = observation_document(observation)
        call = next(v for v in models.calls if v.call_id == send.call_id)
        attempt = next(v for v in call.attempts if v.number == send.attempt)
        source_input = attempt.input
        if (
            (evidence.tenant_id, evidence.organization_id, evidence.workspace_id)
            != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
            or evidence.source_kind != KIND
            or evidence.source != SOURCE
            or evidence.verification_status != "verified"
            or evidence.schema_version != 1
            or evidence.checksum != payload_checksum(doc.model_dump(mode="json"))
            or evidence.id != uuid5(NAMESPACE, payload_checksum(facts))
            or evidence.request_id != str(evidence.id)
            or evidence.data_time != doc.checked_at
            or evidence.service_or_model_version != doc.checker_checksum
            or evidence.actor_id.int == 0
            or evidence.actor_id == c.actor_principal_id
            or (
                doc.tenant_id,
                doc.task_id,
                doc.call_id,
                doc.receipt_id,
                doc.request_hash,
                doc.receipt_checksum,
            )
            != (
                c.scope.tenant_id,
                c.owner_id,
                send.call_id,
                receipt_id,
                request.request_hash,
                receipt_hash,
            )
            or (doc.observation_evidence_id, doc.observation_evidence_checksum)
            != (observation.id, observation.checksum)
            or receipt.evidence_ids != (observation.id,)
            or source_input is None
            or doc.identity != decision_identity(request)
            or (doc.input_evidence_id, doc.input_evidence_checksum)
            != (source_input.evidence_id, source_input.evidence_checksum)
            or not observed.observed_at <= doc.checked_at <= datetime.now(UTC)
            or doc.object_key
            != (
                f"{self._environment}/tenants/{send.tenant_id}/agent-decisions/"
                f"{send.call_id}/{receipt_id}/{doc.body_checksum}.bin"
            )
        ):
            raise InvalidMutation("Historical decision Evidence differs from its original sources")
        raw = await read_model_bytes(self._blobs, doc.object_key, doc.body_checksum, doc.body_bytes)
        bundle = decode_json(raw, max_bytes=262144)
        if (
            not isinstance(bundle, dict)
            or set(bundle) != {"facts", "candidate_b64", "parsed_decision"}
            or bundle["facts"] != facts
            or not isinstance(bundle["candidate_b64"], str)
        ):
            raise InvalidMutation("Historical decision bundle differs from its recorded facts")
        candidate = base64.b64decode(bundle["candidate_b64"], validate=True)
        response = await read_observation_bytes(
            self._blobs, self._authorization, subject, observation
        )
        context = ModelWireContext(
            request=request,
            send=send,
            observed_at=observed.observed_at,
            http_status=observed.http_status,
            received_at=observed.received_at,
            transport_error=observed.transport_error,
            provider_request_id=receipt.provider_request_id,
            retry_hint=observed.retry_hint
            if isinstance(observed, ModelObservationDocumentV2)
            else None,
        )
        if (
            self._decoder.extract(context, response) != candidate
            or hashlib.sha256(candidate).hexdigest() != doc.candidate_checksum
        ):
            raise InvalidMutation("Historical candidate differs from the actual model response")
        parsed = bundle["parsed_decision"]
        if doc.result == "checked_candidate":
            validated = (
                self._checker.validator_for(request.output_contract).validate(candidate).value
            )
            if (
                parsed != validated.model_dump(mode="json")
                or payload_checksum(parsed) != doc.parsed_decision_checksum
            ):
                raise InvalidMutation("Historical parsed decision differs from its original bytes")
        elif parsed is not None:
            raise InvalidMutation("Invalid historical decision cannot contain a checked proposal")
        checked = None
        result: Literal["invalid", "checked_candidate"] = "invalid"
        reason = "agent.invalid_decision"
        requirements = await required_evaluation_observations(
            session, request, release, historical=True
        )
        try:
            checked = await self._checker.recheck_for_evaluation(
                subject=subject,
                request=request,
                release=release,
                response=candidate,
                requirements=requirements,
            )
        except StructuredOutputError as error:
            reason = f"agent.structure.{error.reason_code}"
        except AgentDecisionError as error:
            reason = error.reason_code
        else:
            result, reason = "checked_candidate", "agent.decision.checked_candidate"
        digest = payload_checksum(checked.proposal.model_dump(mode="json")) if checked else None
        approval = checked.requires_approval if checked else None
        role = match_platform_position_template(
            release.content.responsibilities,
            release.content.prohibited_goals,
            release.content.escalation_rules,
        )
        source = HistoricalDecisionSource(
            position_source_version=(
                5
                if role.version == 5
                else 4
                if role.version == 4
                else 3
                if role.version == 3
                else 2
            )
            if role is not None and role.version in {2, 3, 4, 5}
            else None,
            reference=_reference(evidence.id, doc),
            attempt=send.attempt,
            candidate_checksum=doc.candidate_checksum,
            recorded_checker_checksum=doc.checker_checksum,
            recorded_parsed_checksum=doc.parsed_decision_checksum,
            checked_at=doc.checked_at,
            recheck_result=result,
            recheck_reason=reason,
            recheck_parsed_checksum=digest,
            recheck_requires_approval=approval,
            planned_tool_operations=checked.planned_tool_operations if checked else None,
            disposition=checked.proposal.disposition if checked else None,
            selected_skill=checked.proposal.selected_skill if checked else None,
            agrees_with_recorded=(result, reason, digest, approval)
            == (doc.result, doc.reason_code, doc.parsed_decision_checksum, doc.requires_approval),
            semantics=checked.proposal.semantics
            if checked is not None and isinstance(checked.proposal, AcceptanceAgentDecisionV2)
            else None,
            input_requirements=_observed_input_requirements(checked)
            if checked is not None and isinstance(checked.proposal, AcceptanceAgentDecisionV2)
            else None,
        )
        return source, checked

    async def _messages(
        self, subject: AuthorizationSubject, reads: _EvidenceReads, identity: UUID
    ) -> bytes:
        evidence = await reads.get_evidence(subject, identity)
        if evidence.source_kind == ESTIMATED_KIND:
            if self._estimated_inputs_enabled is not True:
                raise InvalidMutation("Estimated repair source reading is disabled")
            doc: ModelInputEnvelopeDocument | EstimatedModelInputEnvelopeDocument = (
                EstimatedModelInputEnvelopeDocument.model_validate(evidence.verification_details)
            )
        else:
            doc = ModelInputEnvelopeDocument.model_validate(evidence.verification_details)
        raw = await read_model_bytes(
            self._blobs, doc.object_key, doc.body_checksum, doc.body_bytes, kind="input"
        )
        bundle = decode_json(raw, max_bytes=262144)
        if not isinstance(bundle, dict):
            raise InvalidMutation("Historical repair input envelope is invalid")
        encoded = bundle.get("messages_b64")
        if not isinstance(encoded, str):
            raise InvalidMutation("Historical repair input envelope is invalid")
        return base64.b64decode(encoded, validate=True)

    async def _repair(
        self,
        subject: AuthorizationSubject,
        row: EvidenceRecord,
        models: EvaluationCaseModelSources,
        decisions: dict[UUID, HistoricalDecisionSource],
        reads: _EvidenceReads,
    ) -> HistoricalRepairSource:
        doc = ModelRepairDocument.model_validate(row.verification_details)
        call = next((c for c in models.calls if c.call_id == doc.call_id), None)
        if call is None:
            raise InvalidMutation("Historical repair has no original model call")
        attempt = next((a for a in call.attempts if a.number == doc.attempt), None)
        original = next((a for a in call.attempts if a.number == doc.source_attempt), None)
        source = decisions.get(doc.source.evidence_id)
        c = call.inputs.context
        if (
            row.source_kind != REPAIR_KIND
            or row.source != REPAIR_SOURCE
            or row.verification_status != "verified"
            or row.schema_version != 1
            or (row.tenant_id, row.organization_id, row.workspace_id)
            != (c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id)
            or (doc.tenant_id, doc.task_id, doc.request_hash)
            != (c.scope.tenant_id, c.owner_id, call.request_hash)
            or row.id != repair_evidence_id(doc.tenant_id, doc.call_id, doc.attempt)
            or row.request_id != str(row.id)
            or row.checksum != payload_checksum(doc.model_dump(mode="json"))
            or row.data_time != doc.bound_at
            or row.service_or_model_version != doc.checker_checksum
            or row.actor_id != doc.collector_id
            or row.actor_id == c.actor_principal_id
            or attempt is None
            or original is None
            or source is None
            or source.reference != doc.source
            or source.attempt != doc.source_attempt
            or source.candidate_checksum != doc.candidate_checksum
            or source.recorded_checker_checksum != doc.checker_checksum
            or source.recheck_reason not in STRUCTURAL_REASONS
            or source.recheck_reason != doc.source.reason_code
            or not source.agrees_with_recorded
            or (attempt.fence, attempt.target_key, original.target_key)
            != (doc.fence, doc.target_key, doc.target_key)
            or not source.checked_at <= doc.bound_at < call.inputs.deadline
            or doc.bound_at > datetime.now(UTC)
        ):
            raise InvalidMutation("Historical repair differs from its earlier structural failure")
        assert attempt is not None and original is not None
        if attempt.sent_at is not None:
            if original.input is None or attempt.input is None or doc.bound_at > attempt.sent_at:
                raise InvalidMutation("Historical repair has no complete original input")
            before = await self._messages(subject, reads, original.input.evidence_id)
            after = await self._messages(subject, reads, attempt.input.evidence_id)
            if decode_json(after) != decode_json(repair_messages(before, doc)):
                raise InvalidMutation("Historical repair feedback differs from its fixed message")
        return HistoricalRepairSource(
            evidence_id=row.id,
            evidence_checksum=row.checksum,
            call_id=doc.call_id,
            attempt=doc.attempt,
            source=doc.source,
            bound_at=doc.bound_at,
            feedback_status="verified" if attempt.sent_at is not None else "not_sent",
        )

    async def read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> EvaluationCaseDecisionSources:
        return (await self.read_with_checks(subject, source)).source

    async def read_with_checks(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> HistoricalDecisionAnalysis:
        try:
            async with asyncio.timeout(45):
                if self._materialization is not None:
                    return await self._materialization.read(
                        self, "decisions", subject, source, lambda: self._read(subject, source)
                    )
                return await self._read(subject, source)
        except TimeoutError:
            raise InvalidMutation(
                "Historical validation source reads exceeded their bound"
            ) from None
        except ValueError:
            raise InvalidMutation("Historical validation source has invalid stored data") from None

    async def _read(
        self, subject: AuthorizationSubject, source: EvaluationCaseNativeSources
    ) -> HistoricalDecisionAnalysis:
        if source.runs[-1].status in {"running", "continued_as_new"}:
            raise InvalidMutation("Historical decisions require a closed native Task chain")
        models = await self._models.read(subject, source)
        model_stamp = payload_checksum(models.model_dump(mode="json"))
        reads = _EvidenceReads(self._artifacts, subject)
        decisions: dict[UUID, HistoricalDecisionSource] = {}
        checks: dict[UUID, HistoricalAgentDecisionCheck] = {}
        repairs: list[HistoricalRepairSource] = []
        async with self._sessions() as session:
            rows = await _rows(session, subject.tenant_id, source.task_id)
            row_stamp = rows.stamp()
            calls = {r.id: _request(r) for r in rows.calls}
            ids = tuple(calls)
            manifest = await _manifest(session, subject.tenant_id, ids)
            manifest_stamp = _stamp(manifest)
            releases: dict[UUID, AssembledReleaseSnapshot] = {}
            for raw in manifest:
                if raw.source_kind != KIND:
                    continue
                evidence = await reads.get_evidence(subject, raw.id)
                doc = AgentDecisionEvidenceDocument.model_validate(evidence.verification_details)
                receipt_row = next(
                    (
                        r
                        for r in rows.receipts
                        if r.id == doc.receipt_id and r.call_id == doc.call_id
                    ),
                    None,
                )
                if receipt_row is None or doc.call_id not in calls:
                    raise InvalidMutation(
                        "Historical decision refers to an absent original receipt"
                    )
                request = calls[doc.call_id]
                binding = next(
                    (
                        b
                        for b in rows.bindings
                        if (b.call_id, b.attempt_number)
                        == (doc.call_id, receipt_row.attempt_number)
                    ),
                    None,
                )
                if binding is None:
                    raise InvalidMutation("Historical decision has no original send binding")
                release = await self._release(session, subject, request)
                releases[doc.call_id] = release
                decision, checked = await self._decision(
                    session,
                    subject,
                    evidence,
                    request,
                    ModelSendSnapshot.model_validate(binding.snapshot),
                    receipt_row.id,
                    ModelCallReceipt.model_validate(receipt_row.body),
                    receipt_row.checksum,
                    reads,
                    release,
                    models,
                )
                decisions[evidence.id] = decision
                if checked is not None:
                    checks[evidence.id] = checked
            for raw in manifest:
                if raw.source_kind == REPAIR_KIND:
                    repairs.append(
                        await self._repair(
                            subject,
                            await reads.get_evidence(subject, raw.id),
                            models,
                            decisions,
                            reads,
                        )
                    )
            sent_repairs = [r.call_id for r in repairs if r.feedback_status == "verified"]
            if len(set(sent_repairs)) != len(sent_repairs):
                raise InvalidMutation("Historical repair exceeds the one-repair-per-call bound")
            repair_attempts = {(r.call_id, r.attempt) for r in repairs}
            for call in models.calls:
                for attempt in call.attempts:
                    if attempt.input is None:
                        continue
                    messages = decode_json(
                        await self._messages(subject, reads, attempt.input.evidence_id),
                        max_bytes=65536,
                    )
                    if (
                        not isinstance(messages, list)
                        or len(messages) not in {2, 3}
                        or (len(messages) == 3)
                        != ((call.call_id, attempt.number) in repair_attempts)
                    ):
                        raise InvalidMutation(
                            "Historical input has absent or unexpected repair intent"
                        )
            for run in source.runs:
                for activity in run.activities:
                    fact = activity.fact
                    cognition = (
                        fact.result
                        if isinstance(fact, NativeCognitionFact)
                        else (fact.request.cognition if isinstance(fact, NativePlanFact) else None)
                    )
                    if cognition is None:
                        continue
                    repair_ref = cognition.invocation.repair_source
                    if repair_ref is not None and not any(
                        r.call_id == cognition.invocation.call_id and r.source == repair_ref
                        for r in repairs
                    ):
                        raise InvalidMutation(
                            "Native repair reference has no original repair intent"
                        )
                    if isinstance(fact, (NativeCognitionFact, NativePlanFact)):
                        inputs = (
                            fact.inputs
                            if isinstance(fact, NativeCognitionFact)
                            else fact.request.inputs
                        )
                        if cognition.invocation.request_hash != model_request_hash(inputs):
                            raise InvalidMutation("Native decision uses another cognition input")
                    for ref in (cognition.decision, cognition.invocation.repair_source):
                        if ref is not None and (
                            ref.evidence_id not in decisions
                            or decisions[ref.evidence_id].reference != ref
                        ):
                            raise InvalidMutation(
                                "Native decision differs from original validation Evidence"
                            )
            if (
                await _rows(session, subject.tenant_id, source.task_id)
            ).stamp() != row_stamp or _stamp(
                await _manifest(session, subject.tenant_id, ids)
            ) != manifest_stamp:
                raise InvalidMutation("Historical decision rows changed during collection")
            for call_id, release in releases.items():
                if await self._release(session, subject, calls[call_id]) != release:
                    raise InvalidMutation("Historical Release changed during decision reads")
        if (
            payload_checksum((await self._models.read(subject, source)).model_dump(mode="json"))
            != model_stamp
        ):
            raise InvalidMutation("Historical model sources changed during decision reads")
        await reads.recheck()
        message_sources = (
            await self._message_sources.read(subject, source, models, tuple(repairs))
            if self._message_sources is not None
            else None
        )
        if message_sources is not None:
            if (
                payload_checksum((await self._models.read(subject, source)).model_dump(mode="json"))
                != model_stamp
            ):
                raise InvalidMutation(
                    "Original model sources changed during message reconstruction"
                )
            await reads.recheck()
        return HistoricalDecisionAnalysis(
            EvaluationCaseDecisionSources(
                models=models,
                rechecker_checksum=V58_DECISION_VERIFIER
                if uses_v58_original_sources(source.run_id, source.run_checksum)
                else self._checksum,
                decisions=tuple(decisions.values()),
                repairs=tuple(repairs),
                message_sources=message_sources,
            ),
            MappingProxyType(checks),
        )
