"""Read fixed Suite journal sources before any native case Task can be dispatched."""

import asyncio
import hashlib
from importlib.resources import files

from gridcrew_application import AuthorizationSubject, InvalidMutation
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_journals import opening_snapshot_checksum
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.evaluation_journals import (
    EvaluationJournalOpeningDocument,
    EvaluationJournalOpeningObservation,
    journal_scope_visible_from,
    opening_request_key,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_contracts.service_journals import JournalDiagnosticRequest, JournalPageInput
from gridcrew_domain.assembly import payload_checksum

from gridcrew_tool_gateway.service_journals import (
    ReadOnlyJournalGateway,
    journal_verifier_checksum,
)


def opening_collector_checksum() -> str:
    return payload_checksum(
        {
            "gateway": journal_verifier_checksum(),
            **{
                f"{package}/{name}": hashlib.sha256(
                    files(package).joinpath(name).read_bytes()
                ).hexdigest()
                for package, name in (
                    ("gridcrew_tool_gateway", "evaluation_journals.py"),
                    ("gridcrew_tool_gateway", "connector_target_configuration.py"),
                    ("gridcrew_application", "evaluation_journals.py"),
                    ("gridcrew_contracts", "evaluation_journals.py"),
                )
            },
        }
    )


class GatewayEvaluationJournalReader:
    def __init__(
        self, gateway: ReadOnlyJournalGateway, environments: ConnectorEnvironmentService
    ) -> None:
        self._gateway, self._environments = gateway, environments

    async def _requests(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> tuple[tuple[JournalDiagnosticRequest, tuple[AssetVersionContract, ...]], ...]:
        if not 1 <= len(environments) <= 32 or len(set(environments)) != len(environments):
            raise InvalidMutation("Evaluation journal requires every unique frozen environment")
        # Preflight all versions before HTTP. Publication and document profiles may
        # share one independent service; match exact protected origins and scope,
        # never caller aliases or URL guesses. Protected origins are not archived.
        groups: dict[tuple[str, ...], list[AssetVersionContract]] = {}
        documents: dict[tuple[str, ...], JournalDiagnosticRequest] = {}
        for ref in sorted(environments, key=lambda r: (str(r.object_id), r.version)):
            record = await self._environments.get_version(subject, ref, writing=True)
            target = record.snapshot.definition.target
            if (
                ref.scope.tenant_id != snapshot.scope.tenant_id
                or subject.tenant_id != snapshot.scope.tenant_id
                or not journal_scope_visible_from(snapshot.scope, target.scope)
            ):
                raise InvalidMutation("Evaluation journal source is outside its visible scope")
            origin = (
                *target.endpoint_allowlist,
                str(target.scope.tenant_id),
                str(target.scope.organization_id),
                str(target.scope.workspace_id),
            )
            groups.setdefault(origin, []).append(ref)
            if target.protocol_profile == "gridcrew.synthetic.documents.http.v1":
                documents.setdefault(
                    origin,
                    JournalDiagnosticRequest(
                        connector=record.snapshot.definition.connector.reference,
                        environment=ref,
                        input=JournalPageInput(
                            request_key=opening_request_key(snapshot.run_id, ref.object_id), limit=1
                        ),
                    ),
                )
        if set(documents) != set(groups):
            raise InvalidMutation("A frozen service has no admitted document journal reader")
        return tuple((documents[k], tuple(v)) for k, v in groups.items())

    async def read_opening(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> EvaluationJournalOpeningDocument:
        if snapshot.journal_opening is not None:
            raise InvalidMutation("An existing run opening cannot be replaced by a new observation")
        observations = []
        async with asyncio.timeout(120):
            requests = await self._requests(subject, snapshot, environments)
            for request, covered in requests:
                observed = await self._gateway.read_page(subject, request)
                if observed.page.exclusive_owner not in (None, snapshot.run_id):
                    raise InvalidMutation("Exclusive source belongs to a different evaluation Run")
                observations.append(
                    EvaluationJournalOpeningObservation(
                        request=request,
                        covered_environments=covered,
                        raw_response=observed.raw_response.decode("utf-8"),
                        observed_at=observed.observed_at,
                        gateway_checksum=observed.verifier_checksum,
                    )
                )
        document = EvaluationJournalOpeningDocument(
            run_id=snapshot.run_id,
            scope=snapshot.scope,
            snapshot_checksum=opening_snapshot_checksum(snapshot),
            captured_by=subject.principal_id,
            collector_checksum=opening_collector_checksum(),
            observations=tuple(observations),
        )
        await self.require_current(subject, document)
        return document

    async def require_current(
        self, subject: AuthorizationSubject, document: EvaluationJournalOpeningDocument
    ) -> None:
        # Reconstructing the immutable original request set also catches source
        # version/alias changes without reading current journal heads over HTTP.
        refs = tuple(r for o in document.observations for r in o.covered_environments)
        for observation in document.observations:
            for ref in observation.covered_environments:
                record = await self._environments.get_version(subject, ref, writing=True)
                if record.snapshot.definition.target.scope != observation.page().scope:
                    raise InvalidMutation("Journal source scope changed during collection")
            primary = await self._environments.get_version(
                subject, observation.request.environment, writing=True
            )
            expected_origin = primary.snapshot.definition.target.endpoint_allowlist
            for ref in observation.covered_environments:
                record = await self._environments.get_version(subject, ref, writing=True)
                if record.snapshot.definition.target.endpoint_allowlist != expected_origin:
                    raise InvalidMutation("Journal source coverage differs from frozen targets")
            permit = await self._gateway._authority.require_journal_snapshot(
                subject, observation.request
            )
            self._gateway._permit(subject, observation.request, permit)
            if (
                permit.target.scope.to_payload() != observation.page().scope.model_dump(mode="json")
                or primary.snapshot.definition.connector.reference != observation.request.connector
            ):
                raise InvalidMutation("Journal source differs from its original capture")
        if (
            not refs
            or document.collector_checksum != opening_collector_checksum()
            or any(o.gateway_checksum != journal_verifier_checksum() for o in document.observations)
        ):
            raise InvalidMutation("Journal opening producer differs from its original verifier")

    async def require_start(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> None:
        opening = snapshot.journal_opening
        if opening is None or opening.collector_checksum != opening_collector_checksum():
            raise InvalidMutation(
                "Native evaluation start has no admitted original journal producer"
            )
        requests = await self._requests(subject, snapshot, environments)
        if len(requests) != len(opening.anchors):
            raise InvalidMutation("Native start journal coverage differs from original Suite")
        for (request, covered), anchor in zip(requests, opening.anchors, strict=True):
            if (
                request.environment != anchor.environment
                or covered != anchor.covered_environments
                or anchor.gateway_checksum != journal_verifier_checksum()
            ):
                raise InvalidMutation("Native start source differs from its original opening")
            permit = await self._gateway._authority.require_journal_snapshot(subject, request)
            self._gateway._permit(subject, request, permit)
            if permit.target.scope.to_payload() != anchor.source_scope.model_dump(mode="json"):
                raise InvalidMutation("Native start source is outside original isolation scope")
