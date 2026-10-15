"""Run creation with real planning/corpus code and explicit IAM/SQL/blob/qualification doubles."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDecision,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    PlatformService,
)
from gridcrew_application.artifacts import ArtifactDownload, ArtifactService
from gridcrew_application.employee_assembly import AssemblyDraftService
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_runs import (
    EvaluationActorReader,
    EvaluationCaseInputRegistrar,
    EvaluationCaseInputStore,
    EvaluationRunAuthorizer,
)
from gridcrew_application.evaluation_suites import EvaluationSuiteService
from gridcrew_application.execution import ExecutionFactService, QualifiedReleaseRecord
from gridcrew_application.model_input_exports import case_input_payload
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    EvaluationDatasetVersionView,
    EvaluationDatasetView,
    VerifiedEvaluationFixture,
)
from gridcrew_contracts.evaluation_runs import StartEvaluationRun
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetScope, payload_checksum
from gridcrew_domain.release_use import require_release_use

from tests.fixtures.m3_candidate_evaluation import Fixture as PlanFixture


class EvaluationRunFixture(PlanFixture):
    def __init__(self) -> None:
        super().__init__()
        c = self.history.receipt
        snapshot = c.snapshot.model_copy(
            update={
                "workflow": c.snapshot.workflow.model_copy(
                    update={
                        "type": "DigitalEmployeeTaskWorkflow",
                        "build_id": "gridcrew-m2-file-verifier-v1",
                    }
                )
            }
        )
        c = c.model_copy(
            update={
                "snapshot": snapshot,
                "checksum": payload_checksum(snapshot.model_dump(mode="json")),
            }
        )
        self.history = self.history.model_copy(update={"receipt": c})
        q = self.inspection.qualified
        assert q is not None
        self.inspection = replace(
            self.inspection,
            qualified=QualifiedReleaseRecord(
                replace(
                    q.record,
                    checksum=c.checksum,
                    workflow_type=snapshot.workflow.type,
                    workflow_build_id=snapshot.workflow.build_id,
                ),
                replace(q.facts, checksum=c.checksum),
                snapshot,
            ),
        )
        self.blobs: dict[UUID, ArtifactDownload] = {}
        self.goals: dict[str, PayloadReference] = {}
        self.artifact_keys: dict[str, UUID] = {}
        self.uploads = 0
        self.denied_actions: set[str] = set()
        self.actor_denied = False
        self.bad_scope = False
        self.revoke_after_reads: int | None = None
        self.reads = 0
        self.auth_calls: list[dict[str, Any]] = []
        fixtures = []
        for f in evaluation_preset().fixtures:
            reference = PayloadReference(
                artifact_id=uuid4(), artifact_version=1, checksum=f.checksum
            )
            self.blobs[reference.artifact_id] = ArtifactDownload(
                "synthetic", f.media_type, f.checksum, f.byte_length, f.content_utf8.encode()
            )
            fixtures.append(
                VerifiedEvaluationFixture(
                    fixture_key=f.fixture_key,
                    source_version=f.version,
                    source_registration_id=uuid4(),
                    artifact=reference,
                    evidence_id=uuid4(),
                    source_read_id=uuid4(),
                    checksum=f.checksum,
                    size_bytes=f.byte_length,
                    media_type=f.media_type,
                    data_time=datetime.now(UTC),
                )
            )
        ds = EvaluationDatasetSnapshot(
            dataset_id=self.suite.snapshot.definition.dataset.dataset_id,
            tenant_id=self.workspace.tenant_id,
            organization_id=self.workspace.organization_id,
            workspace_id=self.workspace.id,
            version=1,
            preset_checksum=PRESET_CHECKSUM,
            fixtures=tuple(fixtures),
        )
        self.dataset = EvaluationDatasetVersionView(
            dataset=EvaluationDatasetView(
                id=ds.dataset_id,
                tenant_id=ds.tenant_id,
                organization_id=ds.organization_id,
                workspace_id=ds.workspace_id,
                owner_principal_id=self.subject.principal_id,
                business_key="synthetic.dataset",
                name="Synthetic",
                current_version=1,
                status="active",
            ),
            snapshot=ds,
            checksum=payload_checksum(ds.model_dump(mode="json")),
            created_by=self.subject.principal_id,
            created_at=datetime.now(UTC),
        )
        definition = self.suite.snapshot.definition.model_copy(
            update={
                "dataset": self.suite.snapshot.definition.dataset.model_copy(
                    update={"checksum": self.dataset.checksum}
                )
            }
        )
        ss = self.suite.snapshot.model_copy(update={"definition": definition})
        self.suite = self.suite.model_copy(
            update={"snapshot": ss, "checksum": payload_checksum(ss.model_dump(mode="json"))}
        )
        self.request_run = StartEvaluationRun(
            release_id=c.release_id,
            candidate_checksum=c.checksum,
            suite_id=self.suite.suite.id,
            suite_version=1,
            suite_checksum=self.suite.checksum,
        )
        self.authority = EvaluationRunAuthorizer(
            cast(AuthorizationService, self),
            cast(AssemblyDraftService, SimpleNamespace(get_candidate_history=self.candidate)),
            self.service,
            cast(EvaluationSuiteService, SimpleNamespace(verify_for_run=self.verify_suite)),
            cast(EvaluationDatasetService, SimpleNamespace(verify_for_run=self.verify_dataset)),
            cast(PlatformService, SimpleNamespace(get_workspace=self.read_workspace)),
            cast(
                ExecutionFactService, SimpleNamespace(resolve_employee_release=self.resolve_release)
            ),
            cast(EvaluationActorReader, SimpleNamespace(actor=self.actor)),
            cast(EvaluationCaseInputStore, self),
            cast(ArtifactService, self),
        )
        self.registrar = EvaluationCaseInputRegistrar(
            cast(AuthorizationService, self),
            cast(EvaluationDatasetService, SimpleNamespace(verify_for_run=self.verify_dataset)),
            cast(ArtifactService, self),
            cast(EvaluationCaseInputStore, self),
        )
        self.populate_goals()

    def populate_goals(self) -> None:
        for c in evaluation_preset().cases:
            approved = case_input_payload(c)
            r = PayloadReference(
                artifact_id=uuid4(), artifact_version=1, checksum=approved.checksum
            )
            self.goals[c.case_id] = r
            self.blobs[r.artifact_id] = ArtifactDownload(
                "synthetic",
                approved.media_type,
                approved.checksum,
                len(approved.content),
                approved.content,
            )

    async def authorize(self, **args: Any) -> tuple[ActorContext, AuthorizationDecision]:
        self.auth_calls.append(args)
        return ActorContext(
            args["principal_id"],
            args["actor_type"],
            args["authentication_method"],
            args["tenant_id"],
            uuid4(),
            correlation_id="synthetic",
            trace_id="a" * 32,
        ), AuthorizationDecision(
            args["request"].action not in self.denied_actions, ("synthetic:1",), "synthetic"
        )

    async def verify_suite(self, *_: object) -> Any:
        return self.suite

    async def verify_dataset(self, *_: object) -> Any:
        return self.dataset

    async def actor(self, subject: AuthorizationSubject, *_: object) -> AuthorizationSubject:
        return AuthorizationSubject(
            self.history.receipt.evaluation_principal_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            subject.tenant_id,
            "synthetic-actor",
            "synthetic",
            "a" * 32,
        )

    async def resolve_release(
        self, subject: AuthorizationSubject, identity: UUID, **kwargs: Any
    ) -> Any:
        q = self.inspection.qualified
        assert q is not None
        require_release_use(
            q.facts,
            purpose=kwargs["purpose"],
            scope=AssetScope(subject.tenant_id, kwargs["organization_id"], kwargs["workspace_id"]),
            employee_id=kwargs["employee_id"],
            actor_principal_id=subject.principal_id,
            environment="test",
            evaluation_context_id=kwargs["evaluation_context_id"],
        )
        return q.record

    async def bindings(self, *_: object) -> dict[str, PayloadReference]:
        return dict(self.goals)

    async def save(
        self,
        context: ActorContext,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
        artifact: PayloadReference,
    ) -> PayloadReference:
        self.goals[case_id] = artifact
        return artifact

    async def get_artifact(self, subject: AuthorizationSubject, identity: UUID) -> Any:
        if (
            self.actor_denied
            and subject.principal_id == self.history.receipt.evaluation_principal_id
        ):
            raise AuthorizationDenied("synthetic-actor-revoked")
        return SimpleNamespace(
            tenant_id=self.workspace.tenant_id,
            organization_id=self.workspace.organization_id,
            workspace_id=uuid4() if self.bad_scope else self.workspace.id,
            status="active",
        )

    async def download(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> ArtifactDownload:
        self.reads += 1
        if self.revoke_after_reads == self.reads:
            self.denied_actions.add("evaluation:run")
        return self.blobs[identity]

    async def create_artifact(self, subject: AuthorizationSubject, **kwargs: Any) -> Any:
        identity = self.artifact_keys.setdefault(kwargs["business_key"], uuid4())
        return SimpleNamespace(id=identity)

    async def upload_version(
        self, subject: AuthorizationSubject, identity: UUID, **kwargs: Any
    ) -> Any:
        payload = b"".join([chunk async for chunk in kwargs["chunks"]])
        self.blobs[identity] = ArtifactDownload(
            kwargs["filename"],
            kwargs["media_type"],
            kwargs["expected_checksum"],
            len(payload),
            payload,
        )
        self.uploads += 1
        return SimpleNamespace(
            state="committed",
            artifact_version=SimpleNamespace(version=1, checksum=kwargs["expected_checksum"]),
        )
