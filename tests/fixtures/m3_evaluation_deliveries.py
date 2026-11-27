"""Actual Task/Skill/M1 publication with explicit SQL, native and content-source ports.

The default file is outside the frozen corpus and produces unmapped observations.
The corpus variant runs the file Skill and delivery publisher over frozen bytes.
Neither establishes a real model evaluation, real SQL/Temporal or a passing case.
"""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import (
    ActorContext,
    AuthorizationService,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_model_sources import native_model_source_checksum
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.evaluation_runtime_bindings import resolve_runtime_case_sources
from gridcrew_application.policy import Action, AuthorizationReader, SecurityAuditWriter
from gridcrew_application.tasks import TaskRecord, TaskService, TaskStore
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.evaluation import CaseId, PositionKey
from gridcrew_contracts.evaluation_capabilities import (
    EvaluationCaseCapabilitySources,
    HistoricalCapabilityRegistration,
    HistoricalCapabilityResult,
)
from gridcrew_contracts.evaluation_contents import (
    EvaluationCaseContentSources,
    HistoricalCapabilityContent,
)
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    VerifiedEvaluationFixture,
)
from gridcrew_contracts.evaluation_decisions import EvaluationCaseDecisionSources
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    EvaluationNativeRun,
    EvaluationNativeTarget,
    NativeDeliveryFact,
    NativeDeliveryReference,
)
from gridcrew_contracts.evaluation_runs import (
    EvaluationCaseInputs,
    EvaluationCaseTaskReference,
    EvaluationRunReceipt,
    EvaluationRunSnapshot,
    EvaluationRuntimeBindingPin,
)
from gridcrew_contracts.evaluation_suites import DatasetVersionReference
from gridcrew_contracts.task_delivery import TaskAgentDeliveryEvidence
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.evaluation_dataset_models import (
    DatasetFixture,
    DatasetVersion,
    EvaluationDataset,
)
from gridcrew_persistence.evaluation_delivery_sources import SqlEvaluationDeliverySources
from gridcrew_persistence.models import (
    ActivityOperation,
    Artifact,
    ArtifactVersion,
    Evidence,
)

from tests.fixtures.m3_task_delivery_publication import publication_fixture


class EvaluationDeliveryFixture:
    d: Any
    result: Any
    proof: TaskAgentDeliveryEvidence
    subject: AuthorizationSubject
    authorization: AuthorizationService
    artifacts: Any
    store: Any
    blobs: Any
    task: TaskRecord
    tasks: TaskService
    record: EvaluationRunReadRecord
    native: EvaluationCaseNativeSources
    contents: EvaluationCaseContentSources
    source_port: SimpleNamespace
    reader: SqlEvaluationDeliverySources

    def __init__(self) -> None:
        self.queries = 0
        self.content_reads = 0
        self.denied: set[str] = set()
        self.after_query: Any = None
        self.after_content: Any = None
        self.rows: dict[type[Any], list[Any]] = {}

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        *,
        corpus: bool = False,
        case_id: CaseId = "file_verify-N01",
        position_key: PositionKey = "file_verify",
        runtime_bindings: EvaluationRuntimeBindingPin | None = None,
    ) -> "EvaluationDeliveryFixture":
        x = cls()
        from tests.fixtures.m3_model_call_inputs import inputs as base_inputs

        def evaluation_inputs() -> Any:
            value = base_inputs()
            return value.model_copy(
                update={"context": value.context.model_copy(update={"purpose": "evaluation"})}
            )

        monkeypatch.setattr("tests.fixtures.m3_model_messages.inputs", evaluation_inputs)
        if corpus:
            from gridcrew_application.model_input_exports import approved_model_payloads

            payloads = approved_model_payloads()
            case = next(c for c in evaluation_preset().cases if c.case_id == case_id)
            source = case.input_fixture_references[0]
            file_payload = next(
                p
                for p in payloads
                if p.fixture is not None
                and (p.fixture.fixture_key, p.fixture.version)
                == (source.fixture_key, source.version)
            )
            goal_payload = next(p for p in payloads if p.case_id == case_id)
            monkeypatch.setattr(
                "tests.fixtures.m3_model_messages.approved_model_payloads",
                lambda: (
                    file_payload,
                    goal_payload,
                    *[p for p in payloads if p not in (file_payload, goal_payload)],
                ),
            )
        x.d, publisher = await publication_fixture(monkeypatch)
        x.result = await publisher.deliver(x.d.request)
        x.d.native.denied = True
        f = x.d.f
        old = f.f.f
        x.rows = {k: list(v) for k, v in old.rows.items()}
        proof = TaskAgentDeliveryEvidence.model_validate(
            next(r for r in x.rows[Evidence] if r.id == x.result.evidence_id).verification_details
        )
        x.proof = proof
        c = x.d.request.decision.inputs.context
        assert c.scope.organization_id and c.scope.workspace_id
        x.subject = replace(old.f.collector, principal_id=uuid4())
        x.authorization = AuthorizationService(
            cast(AuthorizationReader, x), cast(SecurityAuditWriter, x)
        )
        f.artifacts._authorization = x.authorization
        x.artifacts = f.artifacts
        x.store = f.store
        x.blobs = f.blobs
        x.task = TaskRecord(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            business_key="software-historical-delivery",
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            requester_principal_id=old.f.task.requester_principal_id,
            owner_principal_id=old.f.task.owner_principal_id,
            employee_release_id=c.release.object_id,
            goal="synthetic",
            risk_level="low",
            input_manifest=old.f.task.input_manifest,
            input_digest=c.input_digest,
            version=1,
            created_at=proof.delivered_at,
            dispatch_id=uuid4(),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )
        x.tasks = TaskService(
            x.authorization,
            cast(TaskStore, SimpleNamespace(get_task=x.task_record)),
            environment="test",
        )
        a = x.store.artifacts[proof.output.artifact_id]
        x.rows[Artifact] = [
            Artifact(
                id=a.id,
                tenant_id=a.tenant_id,
                workspace_id=a.workspace_id,
                business_key=a.business_key,
                title=a.title,
                status=a.status,
                current_version=a.current_version,
                version=a.version,
                created_by=proof.collector_principal_id,
            )
        ]
        x.rows[ArtifactVersion] = [
            ArtifactVersion(
                tenant_id=c.scope.tenant_id,
                artifact_id=v.artifact_id,
                version=v.version,
                checksum=v.checksum,
                size_bytes=v.size_bytes,
                media_type=v.media_type,
                storage_status=v.storage_status,
                scan_status=v.scan_status,
                created_by=v.created_by,
            )
            for v in x.store.versions.values()
        ]
        b = proof.binding
        target = EvaluationNativeTarget(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            execution_principal_id=c.actor_principal_id,
            namespace=b.namespace,
            workflow_id=b.workflow_id,
            run_id=b.run_id,
            run_generation=b.run_generation,
            parent_run_id=None,
            workflow_build_id=b.workflow_build_id,
            input_digest=c.input_digest,
            release_checksum=c.release.checksum,
        )
        result = NativeDeliveryReference(
            source_checksum=x.result.source_checksum,
            output_artifact_id=x.result.output_artifact_id,
            output_artifact_version=x.result.output_artifact_version,
            output_checksum=x.result.output_checksum,
            evidence_id=x.result.evidence_id,
            byte_count=x.result.byte_count,
        )
        activity = EvaluationNativeActivity(
            scheduled_event_id=1,
            activity_id="software-delivery",
            activity_type="gridcrew.task.agent.deliver.v1",
            task_queue="gridcrew.execution.artifact.v1",
            input_checksum="a" * 64,
            result_checksum="b" * 64,
            last_started_attempt=1,
            terminal_started_event_id=1,
            state="completed",
            failure_code=None,
            fact=NativeDeliveryFact(request=x.d.request, result=result),
        )
        run = EvaluationNativeRun(
            target=target,
            status="completed",
            started_at=proof.delivered_at,
            closed_at=proof.delivered_at,
            observed_at=proof.delivered_at,
            next_run_id=None,
            first_run_id=b.run_id,
            started_input_checksum="a" * 64,
            continued_input_checksum=None,
            memo_checksum="b" * 64,
            event_count=1,
            history_bytes=1,
            history_checksum="c" * 64,
            worker_build_ids=(),
            cancel_requested=False,
            activities=(activity,),
            result=result,
            failure_code=None,
        )
        run_id = uuid4()
        dataset_id = uuid4()
        dataset = EvaluationDatasetSnapshot(
            dataset_id=dataset_id,
            tenant_id=c.scope.tenant_id,
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            version=1,
            preset_checksum=PRESET_CHECKSUM,
            fixtures=tuple(
                VerifiedEvaluationFixture(
                    fixture_key=v.fixture_key,
                    source_version=v.version,
                    source_registration_id=uuid4(),
                    artifact=x.d.request.decision.inputs.input_references[1]
                    if corpus and (v.fixture_key, v.version) == (source.fixture_key, source.version)
                    else PayloadReference(
                        artifact_id=uuid4(), artifact_version=1, checksum=v.checksum
                    ),
                    evidence_id=uuid4(),
                    source_read_id=uuid4(),
                    checksum=v.checksum,
                    size_bytes=v.byte_length,
                    media_type=v.media_type,
                    data_time=proof.delivered_at,
                )
                for v in evaluation_preset().fixtures
            ),
        )
        sources = (
            resolve_runtime_case_sources(runtime_bindings, dataset) if runtime_bindings else {}
        )
        snapshot = EvaluationRunSnapshot(
            run_id=run_id,
            scope=c.scope,
            employee_id=uuid4(),
            candidate=c.release,
            dependency_checksum="a" * 64,
            suite_id=uuid4(),
            suite_version=1,
            suite_checksum="b" * 64,
            dataset=DatasetVersionReference(
                dataset_id=dataset_id,
                version=1,
                checksum=payload_checksum(dataset.model_dump(mode="json")),
            ),
            rules=evaluation_rules(),
            configuration_checksum="e" * 64,
            position_key=position_key,
            runtime_bindings=runtime_bindings,
            evaluation_context_id=uuid4(),
            execution_principal_id=c.actor_principal_id,
            cases=tuple(
                EvaluationCaseInputs(
                    case_id=v.case_id, goal_input=proof.source, sources=sources.get(v.case_id, ())
                )
                for v in evaluation_preset().cases
            ),
        )
        checksum = payload_checksum(snapshot.model_dump(mode="json"))
        receipt = EvaluationRunReceipt(
            run_id=run_id,
            checksum=checksum,
            created_by=old.f.collector.principal_id,
            created_at=proof.delivered_at,
            tasks=tuple(
                EvaluationCaseTaskReference(
                    round=number,
                    case_id=v.case_id,
                    task_id=c.owner_id
                    if (number, v.case_id) == (1, case_id)
                    else uuid5(run_id, f"{number}:{v.case_id}"),
                    input_digest=c.input_digest,
                )
                for number in (1, 2, 3)
                for v in evaluation_preset().cases
            ),
        )
        x.record = EvaluationRunReadRecord(snapshot, receipt)
        x.native = EvaluationCaseNativeSources(
            run_id=run_id,
            run_checksum=checksum,
            round_number=1,
            case_id=case_id,
            task_id=c.owner_id,
            runs=(run,),
        )
        models = EvaluationCaseModelSources(
            run_id=run_id,
            run_checksum=checksum,
            round_number=1,
            case_id=case_id,
            task_id=c.owner_id,
            native_source_checksum=native_model_source_checksum(x.native),
            calls=(),
            unresolved_cognition=(),
        )
        registrations = []
        proofs = []
        for receipt_value in x.d.request.receipts:
            row = next(
                r
                for kind in (SkillRunResult, ToolCallResult)
                for r in x.rows.get(kind, [])
                if r.id == receipt_value.execution_id
            )
            doc = CapabilityResultDocument.model_validate(row.body)
            registrations.append(
                HistoricalCapabilityRegistration(
                    registration_id=row.registration_id,
                    operation_id=uuid4(),
                    kind=doc.kind,
                    request_checksum=doc.request_checksum,
                    capability=doc.capability,
                    implementation_digest=doc.implementation_digest,
                    input_schema_checksum="a" * 64,
                    output_schema_checksum=doc.output_schema_checksum,
                    decision_evidence_id=x.d.request.plan.decision.evidence_id,
                    step_key=receipt_value.step_key,
                    input_revision=c.input_revision,
                    parent_skill_run_id=None,
                    created_at=doc.recorded_at,
                    attempts=(),
                    results=(
                        HistoricalCapabilityResult(
                            result_id=row.id,
                            attempt_id=row.attempt_id,
                            checksum=row.checksum,
                            output=doc.output,
                            evidence_id=row.evidence_id,
                            child_result_ids=doc.child_result_ids,
                            recorded_at=doc.recorded_at,
                        ),
                    ),
                )
            )
            proofs.append(
                HistoricalCapabilityContent(
                    result_id=row.id,
                    verification="verified",
                    output_bytes=x.store.versions[
                        row.output_artifact_id, row.output_artifact_version
                    ].size_bytes,
                    parameter_checksum=doc.parameter_checksum,
                )
            )
        x.contents = EvaluationCaseContentSources(
            capabilities=EvaluationCaseCapabilitySources(
                decisions=EvaluationCaseDecisionSources(
                    models=models, rechecker_checksum="f" * 64, decisions=(), repairs=()
                ),
                sql_source_checksum="a" * 64,
                registrations=tuple(registrations),
                dispatches=(),
                native_activities=(),
                reserved_tool_operations=1,
                exceeds_task_tool_limit=False,
            ),
            verifier_checksum="b" * 64,
            contents=tuple(proofs),
            pending_publication_registration_ids=(),
        )
        x.rows[EvaluationDataset] = [
            EvaluationDataset(
                id=dataset_id,
                tenant_id=c.scope.tenant_id,
                organization_id=c.scope.organization_id,
                workspace_id=c.scope.workspace_id,
                owner_principal_id=x.subject.principal_id,
                business_key="dataset-port",
                name="dataset-port",
                status="disabled",
                current_version=1,
            )
        ]
        x.rows[DatasetVersion] = [
            DatasetVersion(
                tenant_id=c.scope.tenant_id,
                dataset_id=dataset_id,
                version=1,
                snapshot=dataset.model_dump(mode="json"),
                checksum=payload_checksum(dataset.model_dump(mode="json")),
            )
        ]
        x.rows[DatasetFixture] = [
            DatasetFixture(
                tenant_id=c.scope.tenant_id,
                dataset_id=dataset_id,
                dataset_version=1,
                fixture_key=v.fixture_key,
                source_version=v.source_version,
                source_registration_id=v.source_registration_id,
                artifact_id=v.artifact.artifact_id,
                artifact_version=v.artifact.artifact_version,
                evidence_id=v.evidence_id,
            )
            for v in dataset.fixtures
        ]
        inventory = SimpleNamespace(
            _sessions=x,
            _authorization=x.authorization,
            _artifacts=x.artifacts,
            _tasks=x.tasks,
            _environment="test",
            _authorization_blobs=x.blobs,
        )
        x.source_port = SimpleNamespace(_inventory=inventory, read=x.read_contents)
        x.reader = SqlEvaluationDeliverySources(cast(SqlEvaluationContentSources, x.source_port))
        return x

    async def load(self, **args: Any) -> AuthorizationSnapshot | None:
        if (args["principal_id"], args["tenant_id"]) != (
            self.subject.principal_id,
            self.subject.tenant_id,
        ):
            return None
        scope = self.record.snapshot.scope
        assert scope.organization_id is not None and scope.workspace_id is not None
        context = ActorContext(
            args["principal_id"],
            args["actor_type"],
            args["authentication_method"],
            args["tenant_id"],
            uuid5(args["tenant_id"], str(args["principal_id"])),
            organization_scope=frozenset({scope.organization_id}),
            workspace_scope=frozenset({scope.workspace_id}),
            correlation_id=args["correlation_id"],
            trace_id=args["trace_id"],
        )
        actions = tuple(
            v.value
            for v in (
                Action.TASK_READ,
                Action.EXECUTION_READ,
                Action.EVALUATION_READ,
                Action.ARTIFACT_READ,
                Action.ARTIFACT_DOWNLOAD,
                Action.EVIDENCE_READ,
            )
            if v.value not in self.denied
        )
        checksum = policy_checksum(effect="allow", actions=actions, conditions={})
        grant = PolicyGrant(
            policy_id=uuid5(context.tenant_id, checksum),
            version=1,
            effect="allow",
            actions=actions,
            conditions={},
            schema_version=1,
            checksum=checksum,
            scope_type=ScopeType.TENANT,
        )
        return AuthorizationSnapshot(context, (grant,))

    async def record_denial(self, **_: Any) -> None:
        pass

    async def task_record(self, tenant: UUID, identity: UUID) -> TaskRecord | None:
        return self.task if (tenant, identity) == (self.task.tenant_id, self.task.id) else None

    async def read_contents(
        self, subject: AuthorizationSubject, native: EvaluationCaseNativeSources
    ) -> EvaluationCaseContentSources:
        self.content_reads += 1
        if self.after_content:
            self.after_content(self.content_reads)
        return self.contents

    def __call__(self) -> "EvaluationDeliveryFixture":
        return self

    async def __aenter__(self) -> "EvaluationDeliveryFixture":
        return self

    async def __aexit__(self, *_: Any) -> None:
        return None

    async def scalars(self, query: Any) -> tuple[Any, ...]:
        from sqlalchemy.sql import operators
        from sqlalchemy.sql.elements import BindParameter, BooleanClauseList, Grouping

        def value(expression: Any, row: Any) -> Any:
            if isinstance(expression, BindParameter):
                return expression.value
            if isinstance(expression, Grouping):
                return value(expression.element, row)
            if isinstance(expression, BooleanClauseList):
                children = [bool(value(c, row)) for c in expression.clauses]
                if expression.operator is operators.or_:
                    return any(children)
                assert expression.operator is operators.and_
                return all(children)
            if hasattr(expression, "left"):
                left, right = value(expression.left, row), value(expression.right, row)
                if expression.operator is operators.json_getitem_op:
                    return left.get(right)
                assert expression.operator is operators.eq
                return left == right
            assert expression.key is not None
            return getattr(row, expression.key)

        assert query._for_update_arg is None
        self.queries += 1
        if self.after_query:
            self.after_query(self.queries)
        kind = query.column_descriptions[0]["entity"]
        rows = self.rows.get(kind, [])
        for clause in query._where_criteria:
            rows = [r for r in rows if value(clause, r)]
        order = [c.key for c in query._order_by_clauses]
        if order:
            rows = sorted(rows, key=lambda r: tuple(getattr(r, k) for k in order))
        return tuple(rows[: query._limit_clause.value])

    async def collect(self) -> Any:
        return await self.reader.read(self.subject, self.record, self.native, self.contents)

    def rewrite_document(self, body: dict[str, Any]) -> None:
        """Coherent fixture forgery of final bytes/receipt hashes, not child Tool output."""
        import hashlib

        from gridcrew_contracts.employee_assembly import assembly_bytes

        raw = assembly_bytes(body)
        sha = hashlib.sha256(raw).hexdigest()
        pin = self.proof.output
        v = self.store.versions[pin.artifact_id, pin.artifact_version]
        self.blobs.data[v.object_key] = (raw, v.media_type)
        self.store.versions[pin.artifact_id, pin.artifact_version] = replace(
            v, checksum=sha, size_bytes=len(raw)
        )
        row = next(
            r
            for r in self.rows[ArtifactVersion]
            if r.artifact_id == pin.artifact_id and r.version == pin.artifact_version
        )
        row.checksum = sha
        row.size_bytes = len(raw)
        self.proof = self.proof.model_copy(
            update={"output": pin.model_copy(update={"checksum": sha}), "output_bytes": len(raw)}
        )
        evidence = next(r for r in self.rows[Evidence] if r.id == self.result.evidence_id)
        evidence.verification_details = self.proof.model_dump(mode="json")
        evidence.checksum = payload_checksum(evidence.verification_details)
        self.result = self.result.model_copy(
            update={
                "output_checksum": sha,
                "content_summary": {**self.result.content_summary, "manifest_checksum": sha},
            }
        )
        operation = next(
            r for r in self.rows[ActivityOperation] if r.operation_type == "agent_delivery"
        )
        operation.external_receipt = self.result.model_dump(mode="json")
        operation.result_digest = payload_checksum(operation.external_receipt)
        run = self.native.runs[0]
        activity = run.activities[0]
        fact = activity.fact
        assert isinstance(fact, NativeDeliveryFact) and fact.result is not None
        ref = fact.result.model_copy(update={"output_checksum": sha})
        self.native = self.native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={
                            "result": ref,
                            "activities": (
                                activity.model_copy(
                                    update={"fact": fact.model_copy(update={"result": ref})}
                                ),
                            ),
                        }
                    ),
                )
            }
        )
        self.refresh_native_stamp()

    def refresh_native_stamp(self) -> None:
        models = self.contents.capabilities.decisions.models.model_copy(
            update={"native_source_checksum": native_model_source_checksum(self.native)}
        )
        self.contents = self.contents.model_copy(
            update={
                "capabilities": self.contents.capabilities.model_copy(
                    update={
                        "decisions": self.contents.capabilities.decisions.model_copy(
                            update={"models": models}
                        )
                    }
                )
            }
        )
