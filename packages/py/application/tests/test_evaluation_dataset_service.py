"""Dataset registration with explicit ports, not native provenance or evaluation proof."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthorizationDenied,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    PlatformService,
    WorkspaceRecord,
)
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_datasets import (
    EvaluationDatasetService,
    EvaluationDatasetStore,
)
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.policy import M3_AUTHORING_ACTIONS, Action, AuthorizationService
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_datasets import (
    CreateEvaluationDataset,
    EvaluationDatasetSnapshot,
    EvaluationDatasetVersionView,
    EvaluationDatasetView,
    EvaluationFixtureBinding,
    VerifiedEvaluationFixture,
)
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from packages.py.application.tests.test_source_registrations import Fixture


class Store:
    def __init__(self) -> None:
        self.record: EvaluationDatasetVersionView | None = None
        self.writes = 0

    async def save(
        self,
        context: ActorContext,
        snapshot: EvaluationDatasetSnapshot,
        _: MutationMetadata,
        creation: CreateEvaluationDataset | None,
        __: int,
    ) -> EvaluationDatasetVersionView:
        self.writes += 1
        assert creation is not None
        self.record = EvaluationDatasetVersionView(
            dataset=EvaluationDatasetView(
                id=snapshot.dataset_id,
                tenant_id=context.tenant_id,
                organization_id=snapshot.organization_id,
                workspace_id=snapshot.workspace_id,
                owner_principal_id=context.principal_id,
                business_key=creation.business_key,
                name=creation.name,
                current_version=1,
                status="active",
            ),
            snapshot=snapshot,
            checksum=payload_checksum(snapshot.model_dump(mode="json")),
            created_by=context.principal_id,
            created_at=datetime.now(UTC),
        )
        return self.record

    async def get(self, _: UUID, __: UUID) -> EvaluationDatasetView | None:
        return self.record.dataset if self.record else None

    async def get_version(self, _: UUID, __: UUID, ___: int) -> EvaluationDatasetVersionView | None:
        return self.record

    async def recent(self, _: UUID, __: int) -> tuple[EvaluationDatasetView, ...]:
        return (self.record.dataset,) if self.record else ()


class Sources:
    def __init__(self) -> None:
        self.calls: list[bool] = []
        self.records: dict[UUID, VerifiedEvaluationFixture] = {}
        self.denied = False

    async def resolve(
        self,
        _: AuthorizationSubject,
        __: WorkspaceRecord,
        binding: EvaluationFixtureBinding,
        expected: Any,
        *,
        verify_bytes: bool,
    ) -> VerifiedEvaluationFixture:
        if self.denied:
            raise AuthorizationDenied("Source permission revoked")
        self.calls.append(verify_bytes)
        if binding.source_registration_id not in self.records:
            self.records[binding.source_registration_id] = VerifiedEvaluationFixture(
                **binding.model_dump(),
                artifact=PayloadReference(
                    artifact_id=uuid4(), artifact_version=1, checksum=expected.checksum
                ),
                evidence_id=uuid4(),
                source_read_id=uuid4(),
                checksum=expected.checksum,
                size_bytes=expected.byte_length,
                media_type=expected.media_type,
                data_time=datetime.now(UTC),
            )
        return self.records[binding.source_registration_id]


def fixture() -> tuple[Fixture, Store, Sources, EvaluationDatasetService, CreateEvaluationDataset]:
    f, store, sources = Fixture(), Store(), Sources()
    workspace = WorkspaceRecord(
        f.artifact.workspace_id,
        f.artifact.tenant_id,
        f.artifact.organization_id,
        "fixture.workspace",
        "Fixture",
        "active",
        1,
    )

    async def read_workspace(_: AuthorizationSubject, __: UUID) -> WorkspaceRecord:
        return workspace

    service = EvaluationDatasetService(
        cast(AuthorizationService, f),
        cast(PlatformService, SimpleNamespace(get_workspace=read_workspace)),
        cast(EvaluationSourceReader, sources),
        cast(EvaluationDatasetStore, store),
    )
    request = CreateEvaluationDataset(
        workspace_id=workspace.id,
        business_key="fixture.dataset",
        name="Fixture dataset",
        fixtures=tuple(
            EvaluationFixtureBinding(
                fixture_key=v.fixture_key, source_version=v.version, source_registration_id=uuid4()
            )
            for v in evaluation_preset().fixtures
        ),
    )
    return f, store, sources, service, request


async def test_create_verifies_all_twenty_sources_and_keeps_sixty_cases_pending_runtime() -> None:
    f, store, sources, service, request = fixture()
    result = await service.create(f.subject, request, "fixture-create")
    assert len(sources.calls) == 20 and all(sources.calls)
    assert result.snapshot.case_count == 60 and result.snapshot.preset_checksum == PRESET_CHECKSUM
    assert result.snapshot.qualification == "registered_sources_runtime_validation_pending"
    assert store.writes == 1


async def test_manage_denial_prevents_source_reads_and_writes() -> None:
    f, store, sources, service, request = fixture()
    f.denied = Action.EVALUATION_MANAGE
    with pytest.raises(AuthorizationDenied):
        await service.create(f.subject, request, "fixture-create")
    assert not sources.calls and store.writes == 0


async def test_get_and_list_reauthorize_every_source_and_hide_revoked_reads() -> None:
    f, store, sources, service, request = fixture()
    created = await service.create(f.subject, request, "fixture-create")
    sources.calls.clear()
    assert await service.get(f.subject, created.dataset.id) == created
    assert len(sources.calls) == 20 and not any(sources.calls)
    sources.denied = True
    with pytest.raises(AuthorizationDenied):
        await service.get(f.subject, created.dataset.id)
    assert await service.recent(f.subject, 20) == ((), False)
    assert store.writes == 1


async def test_run_verification_rereads_all_source_bytes_without_changing_registration() -> None:
    f, store, sources, service, request = fixture()
    value = await service.create(f.subject, request, "fixture-create")
    sources.calls.clear()
    assert await service.verify_for_run(f.subject, value.dataset.id, 1) == value
    assert sources.calls == [False] * 20 + [True] * 20
    assert store.writes == 1


@pytest.mark.parametrize("change", ["disabled", "permission", "bytes", "provenance"])
async def test_run_verification_refuses_disabled_revoked_or_changed_source(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    f, store, sources, service, request = fixture()
    value = await service.create(f.subject, request, "fixture-create")
    if change == "disabled":
        store.record = value.model_copy(
            update={"dataset": value.dataset.model_copy(update={"status": "disabled"})}
        )
    elif change == "permission":
        sources.denied = True
    else:
        original = sources.resolve

        async def changed(*args: Any, **kwargs: Any) -> VerifiedEvaluationFixture:
            record = await original(*args, **kwargs)
            if kwargs["verify_bytes"]:
                if change == "bytes":
                    raise InvalidMutation("Actual source bytes changed")
                return record.model_copy(update={"source_read_id": uuid4()})
            return record

        monkeypatch.setattr(sources, "resolve", changed)
    with pytest.raises((AuthorizationDenied, InvalidMutation)):
        await service.verify_for_run(f.subject, value.dataset.id, 1)
    assert store.writes == 1


async def test_changed_fixture_key_is_rejected_before_any_source_resolution() -> None:
    f, store, sources, service, request = fixture()
    changed = request.fixtures[0].model_copy(update={"fixture_key": "unapproved.fixture"})
    with pytest.raises(InvalidMutation):
        await service.create(
            f.subject,
            request.model_copy(update={"fixtures": (changed, *request.fixtures[1:])}),
            "fixture-create",
        )
    assert not sources.calls and store.writes == 0


def test_client_cannot_reduce_count_or_add_answers_passed_or_thresholds() -> None:
    _, _, _, _, request = fixture()
    for field in ("passed", "answers", "case_count", "threshold"):
        with pytest.raises(ValidationError):
            CreateEvaluationDataset.model_validate({**request.model_dump(mode="json"), field: True})


def test_evaluation_actions_require_explicit_grants_instead_of_automatic_admin() -> None:
    assert {
        Action.EVALUATION_READ.value,
        Action.EVALUATION_MANAGE.value,
        Action.EVALUATION_RUN.value,
    } <= M3_AUTHORING_ACTIONS
    from gridcrew_application.access_control import BASELINE_ROLE_ACTIONS

    assert not set(BASELINE_ROLE_ACTIONS["tenant_admin"]) & {
        Action.EVALUATION_READ.value,
        Action.EVALUATION_MANAGE.value,
        Action.EVALUATION_RUN.value,
    }
