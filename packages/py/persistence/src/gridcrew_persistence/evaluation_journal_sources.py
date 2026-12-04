"""Read original dedicated journal Evidence under current, full source-scope read rights."""

from uuid import UUID, uuid5

from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
    ResourceAttributes,
    ResourceScope,
)
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_journal_sources import JournalStoredCollection
from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord
from gridcrew_application.policy import Action
from gridcrew_contracts.evaluation_journal_closings import (
    JOURNAL_CLOSING_KIND,
    EvaluationJournalClosingReceipt,
)
from gridcrew_contracts.evaluation_journals import (
    EvaluationJournalOpeningDocument,
    journal_scope_visible_from,
)
from gridcrew_contracts.evaluation_suites import EvaluationSuiteSnapshot
from gridcrew_domain.assembly import payload_checksum
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.evaluation_model_sources import _value
from gridcrew_persistence.evaluation_run_models import EvaluationRun
from gridcrew_persistence.evaluation_suite_models import SuiteVersion
from gridcrew_persistence.models import ArtifactEvidenceLink, Evidence
from gridcrew_persistence.selected_permissions import require_current_actions


class SqlEvaluationJournalSources:
    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        authorization: AuthorizationService,
        environments: ConnectorEnvironmentService,
    ) -> None:
        self._sessions, self._authorization, self._environments = (
            sessions,
            authorization,
            environments,
        )

    async def read_metadata(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord, collection_id: UUID
    ) -> JournalStoredCollection:
        s = record.snapshot.scope
        identity = uuid5(collection_id, "evidence")
        targets = (
            (
                AuthorizationRequest(
                    Action.EVALUATION_READ.value,
                    "evaluation_run",
                    record.snapshot.run_id,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(record.receipt.created_by, "active"),
            ),
            (
                AuthorizationRequest(
                    Action.EVIDENCE_READ.value,
                    "evidence",
                    identity,
                    ResourceScope(s.tenant_id, s.organization_id, s.workspace_id),
                ),
                ResourceAttributes(status="active"),
            ),
        )
        await require_current_actions(self._authorization, subject, targets)
        async with self._sessions() as session:
            row = await session.get(Evidence, identity)
            run = await session.get(EvaluationRun, record.snapshot.run_id)
            suite = await session.get(
                SuiteVersion, (s.tenant_id, record.snapshot.suite_id, record.snapshot.suite_version)
            )
            if row is None or run is None or suite is None:
                raise InvalidMutation("Original journal collection Evidence/Run/Suite is absent")
            try:
                receipt = EvaluationJournalClosingReceipt.model_validate(
                    row.verification_details.get("receipt")
                )
                snapshot = EvaluationSuiteSnapshot.model_validate(suite.snapshot)
            except ValueError:
                raise InvalidMutation(
                    "Original journal collection has invalid stored facts"
                ) from None
            link = await session.get(ArtifactEvidenceLink, uuid5(collection_id, "link"))
            if (
                (
                    row.id,
                    row.tenant_id,
                    row.organization_id,
                    row.workspace_id,
                    row.source_kind,
                    row.source,
                    row.request_id,
                    row.verification_status,
                    row.checksum,
                    row.actor_id,
                    row.created_at,
                )
                != (
                    identity,
                    s.tenant_id,
                    s.organization_id,
                    s.workspace_id,
                    JOURNAL_CLOSING_KIND,
                    f"evaluation-run:{record.snapshot.run_id}",
                    str(collection_id),
                    "verified",
                    receipt.manifest.artifact.checksum,
                    receipt.created_by,
                    receipt.created_at,
                )
                or (
                    receipt.collection_id,
                    receipt.run_id,
                    receipt.run_checksum,
                    receipt.evidence_id,
                    receipt.link_id,
                )
                != (
                    collection_id,
                    record.snapshot.run_id,
                    record.receipt.checksum,
                    identity,
                    uuid5(collection_id, "link"),
                )
                or row.verification_details.get("verification")
                != ("complete_source_prefix_and_closed_native_parents_only")
                or link is None
                or (
                    link.tenant_id,
                    link.artifact_id,
                    link.artifact_version,
                    link.evidence_id,
                    link.status,
                    link.relation_type,
                    link.created_by,
                    link.created_at,
                )
                != (
                    s.tenant_id,
                    receipt.manifest.artifact.artifact_id,
                    receipt.manifest.artifact.artifact_version,
                    identity,
                    "active",
                    "source",
                    receipt.created_by,
                    receipt.created_at,
                )
                or (
                    run.tenant_id,
                    run.snapshot,
                    run.checksum,
                    run.requested_by,
                )
                != (
                    s.tenant_id,
                    record.snapshot.model_dump(mode="json"),
                    record.receipt.checksum,
                    record.receipt.created_by,
                )
                or payload_checksum(run.snapshot) != run.checksum
                or (
                    suite.checksum != record.snapshot.suite_checksum
                    or payload_checksum(suite.snapshot) != suite.checksum
                    or (
                        snapshot.suite_id,
                        snapshot.version,
                        snapshot.tenant_id,
                        snapshot.organization_id,
                        snapshot.workspace_id,
                    )
                    != (
                        record.snapshot.suite_id,
                        record.snapshot.suite_version,
                        s.tenant_id,
                        s.organization_id,
                        s.workspace_id,
                    )
                )
            ):
                raise InvalidMutation(
                    "Journal collection differs from its original atomic source facts"
                )
            stamp = payload_checksum(
                [
                    {k: _value(getattr(r, k)) for k in r.__mapper__.column_attrs.keys()}
                    for r in (row, link, run, suite)
                ]
            )
            result = JournalStoredCollection(
                receipt,
                snapshot.definition.environments,
                str(row.verification_details.get("collector_checksum", "")),
                str(row.verification_details.get("native_boundary_checksum", "")),
                stamp,
            )
        await require_current_actions(self._authorization, subject, targets)
        return result

    async def authorize_sources(
        self, subject: AuthorizationSubject, opening: EvaluationJournalOpeningDocument
    ) -> None:
        refs = [r for o in opening.observations for r in o.covered_environments]
        if len(refs) != len(set(refs)):
            raise InvalidMutation("Original journal environment coverage is duplicated")
        for observation in opening.observations:
            primary = await self._environments.get_version(subject, observation.request.environment)
            target = primary.snapshot.definition.target
            if (
                primary.snapshot.definition.connector.reference != observation.request.connector
                or target.scope != observation.page().scope
                or not journal_scope_visible_from(opening.scope, target.scope)
            ):
                raise InvalidMutation("Historical journal changes its original protected source")
            for ref in observation.covered_environments:
                version = await self._environments.get_version(subject, ref)
                other = version.snapshot.definition.target
                if (other.scope, other.endpoint_allowlist) != (
                    target.scope,
                    target.endpoint_allowlist,
                ):
                    raise InvalidMutation("Historical journal aliases belong to another source")
            # Archived full prefixes can include other Tasks and anonymous failures.
            # Owner-only or child-workspace access cannot grant this whole-source read.
            await require_current_actions(
                self._authorization,
                subject,
                (
                    (
                        AuthorizationRequest(
                            Action.CONNECTOR_READ.value,
                            "connector_journal",
                            observation.request.connector.object_id,
                            ResourceScope(
                                target.scope.tenant_id,
                                target.scope.organization_id,
                                target.scope.workspace_id,
                            ),
                        ),
                        ResourceAttributes(),
                    ),
                ),
            )
