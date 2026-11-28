"""Actual immutable request reader over complete typed Run graphs and a pure SQL session double."""

from __future__ import annotations

import hashlib
import json
from copy import copy
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_application.evaluation_runtime_bindings import runtime_binding_pin
from gridcrew_application.model_input_exports import case_input_payload
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetSnapshot
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.evaluation_dataset_models import DatasetVersion, EvaluationDataset
from gridcrew_persistence.evaluation_run_models import (
    EvaluationCaseInput,
    EvaluationCaseTask,
    EvaluationRun,
)
from gridcrew_persistence.evaluation_suite_models import EvaluationSuite, SuiteVersion
from gridcrew_persistence.models import Artifact, ArtifactVersion, EmployeeRelease, Task
from sqlalchemy import Select
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture


class RequestFixture(EvaluationRunSqlFixture):
    """Real Run writer setup; this adapter only serves its persisted rows without SQL I/O."""

    def __init__(self) -> None:
        super().__init__()
        self.assignment_queries: list[Any] = []
        self.rows[EvaluationDataset][0].current_version = 1
        self.rows[EvaluationSuite][0].current_version = 1
        definition = self.suite.snapshot.definition
        suite = self.rows[SuiteVersion][0]
        suite.dataset_id = definition.dataset.dataset_id
        suite.dataset_version = definition.dataset.version
        suite.model_policy_id = definition.model_policy.object_id
        suite.model_policy_version = definition.model_policy.version
        suite.autonomy_policy_id = definition.autonomy_policy.object_id
        suite.autonomy_policy_version = definition.autonomy_policy.version

    async def execute(self, *arguments: object) -> Any:
        query: Any = arguments[0]
        if not isinstance(query, Select):
            return await super().execute(*arguments)
        entities = tuple(column["entity"] for column in query.column_descriptions)
        bindings = {
            (clause.left.table.name, clause.left.key): clause.right.value
            for clause in query._where_criteria
        }

        def bound(entity: Any, field: str) -> Any:
            return bindings[(entity.__tablename__, field)]

        if entities == (SuiteVersion, EvaluationSuite, EvaluationDataset):
            suite_id = bound(SuiteVersion, "suite_id")
            version = await self.get(
                SuiteVersion,
                (bound(SuiteVersion, "tenant_id"), suite_id, bound(SuiteVersion, "version")),
            )
            parent = await self.get(EvaluationSuite, suite_id)
            dataset = await self.get(EvaluationDataset, bound(EvaluationDataset, "id"))
            row = (version, parent, dataset)
        elif entities == (
            EmployeeRelease,
            EmployeeEvaluationContext,
            EmployeeReleaseEvaluationBinding,
        ):
            release = await self.get(EmployeeRelease, bound(EmployeeRelease, "id"))
            context = await self.get(
                EmployeeEvaluationContext, bound(EmployeeEvaluationContext, "id")
            )
            binding = await self.get(
                EmployeeReleaseEvaluationBinding,
                (
                    bound(EmployeeReleaseEvaluationBinding, "tenant_id"),
                    bound(EmployeeReleaseEvaluationBinding, "release_id"),
                ),
            )
            row = (release, context, binding)
        else:
            assert entities == (EvaluationCaseInput, Artifact, ArtifactVersion)
            tenant = bound(EvaluationCaseInput, "tenant_id")
            registered = await self.get(
                EvaluationCaseInput,
                tuple(
                    bound(EvaluationCaseInput, field)
                    for field in (
                        "tenant_id",
                        "dataset_id",
                        "dataset_version",
                        "case_id",
                    )
                ),
            )
            artifact = await self.get(Artifact, registered.artifact_id) if registered else None
            version = (
                await self.get(
                    ArtifactVersion, (tenant, registered.artifact_id, registered.artifact_version)
                )
                if registered
                else None
            )
            row = (registered, artifact, version)
        return SimpleNamespace(
            one_or_none=lambda: None if any(row_part is None for row_part in row) else row
        )

    async def scalars(self, query: Any) -> Any:
        cls = query.column_descriptions[0]["entity"]
        params = query.compile().params
        if cls is EvaluationCaseTask and "task_id_1" in params:
            self.assignment_queries.append(query)
            assert query._limit_clause is not None and query._limit_clause.value == 2
            values = [
                row
                for row in self.rows.get(cls, [])
                if row.task_id == params["task_id_1"] and row.tenant_id == params["tenant_id_1"]
            ]
            return SimpleNamespace(all=lambda: values[:2])
        return await super().scalars(query)

    def promote_requests(self) -> None:
        snapshot = EvaluationDatasetSnapshot.model_validate(
            {
                **self.dataset.snapshot.model_dump(mode="json"),
                "schema_version": 2,
                "version": 2,
                "request_manifest": synthetic_request_manifest().model_dump(mode="json"),
            }
        )
        checksum = payload_checksum(snapshot.model_dump(mode="json"))
        self.dataset = self.dataset.model_copy(
            update={
                "snapshot": snapshot,
                "checksum": checksum,
                "dataset": self.dataset.dataset.model_copy(update={"current_version": 2}),
            }
        )
        row = self.rows[DatasetVersion][0]
        row.version, row.snapshot, row.checksum = 2, snapshot.model_dump(mode="json"), checksum
        self.rows[EvaluationDataset][0].current_version = 2
        definition = self.suite.snapshot.definition.model_copy(
            update={
                "dataset": self.suite.snapshot.definition.dataset.model_copy(
                    update={"version": 2, "checksum": checksum}
                )
            }
        )
        suite = self.suite.snapshot.model_copy(update={"definition": definition})
        suite_checksum = payload_checksum(suite.model_dump(mode="json"))
        self.suite = self.suite.model_copy(update={"snapshot": suite, "checksum": suite_checksum})
        self.rows[SuiteVersion][0].snapshot = suite.model_dump(mode="json")
        self.rows[SuiteVersion][0].checksum = suite_checksum
        self.rows[SuiteVersion][0].dataset_version = 2
        self.request_run = self.request_run.model_copy(update={"suite_checksum": suite_checksum})
        self.rows[EvaluationCaseInput] = []
        for case in evaluation_preset().cases:
            approved = case_input_for_dataset(snapshot, checksum, case)
            reference = PayloadReference(
                artifact_id=uuid4(), artifact_version=1, checksum=approved.checksum
            )
            self.goals[case.case_id] = reference
            self.blobs[reference.artifact_id] = ArtifactDownload(
                "synthetic",
                approved.media_type,
                approved.checksum,
                len(approved.content),
                approved.content,
            )
            self.rows[Artifact].append(
                Artifact(
                    id=reference.artifact_id,
                    tenant_id=snapshot.tenant_id,
                    workspace_id=snapshot.workspace_id,
                    status="active",
                )
            )
            self.rows[ArtifactVersion].append(
                ArtifactVersion(
                    tenant_id=snapshot.tenant_id,
                    artifact_id=reference.artifact_id,
                    version=1,
                    checksum=approved.checksum,
                    size_bytes=len(approved.content),
                    media_type=approved.media_type,
                    storage_status="available",
                    scan_status="clean",
                )
            )
            self.rows[EvaluationCaseInput].append(
                EvaluationCaseInput(
                    tenant_id=snapshot.tenant_id,
                    dataset_id=snapshot.dataset_id,
                    dataset_version=2,
                    case_id=case.case_id,
                    artifact_id=reference.artifact_id,
                    artifact_version=1,
                    checksum=approved.checksum,
                    preset_checksum=snapshot.preset_checksum,
                    created_by=self.subject.principal_id,
                    created_at=datetime.now(UTC),
                )
            )

    @property
    def selected_assignment(self) -> EvaluationCaseTask:
        return cast(
            EvaluationCaseTask,
            next(
                row
                for row in self.rows[EvaluationCaseTask]
                if row.case_id == "file_verify-S09" and row.round_number == 1
            ),
        )

    @property
    def selected_task(self) -> Task:
        return cast(
            Task,
            next(row for row in self.rows[Task] if row.id == self.selected_assignment.task_id),
        )

    @property
    def selected_ref(self) -> PayloadReference:
        return self.goals[self.selected_assignment.case_id]

    def goal_row(self, cls: type[Any]) -> Any:
        return next(
            row
            for row in self.rows[cls]
            if getattr(row, "artifact_id", getattr(row, "id", None))
            == self.selected_ref.artifact_id
        )


async def fixture(*, schema: int = 2, runtime: bool = False) -> RequestFixture:
    f = RequestFixture()
    if schema == 2:
        f.promote_requests()
    if runtime:
        f.request_run = f.request_run.model_copy(update={"runtime_bindings": runtime_binding_pin()})
    await f.writer.create(f.subject, f.request_run, "request-reader-graph")
    assert len(f.rows[Task]) == len(f.rows[EvaluationCaseTask]) == 180
    return f


async def approved(
    f: RequestFixture, *, reference: PayloadReference | None = None, historical: bool = False
) -> Any:
    from gridcrew_persistence.evaluation_request_inputs import approved_evaluation_request

    return await approved_evaluation_request(
        cast(AsyncSession, f),
        f.subject.tenant_id,
        f.selected_task.id,
        reference or f.selected_ref,
        historical=historical,
    )


async def test_exact_v2_request_requires_complete_real_writer_graph() -> None:
    f = await fixture()
    actual = await approved(f)
    case = next(case for case in evaluation_preset().cases if case.case_id == "file_verify-S09")
    expected = case_input_for_dataset(f.dataset.snapshot, f.dataset.checksum, case)
    assert actual == expected
    assert actual.request_binding is not None
    assert actual.request_binding.dataset_id == f.dataset.snapshot.dataset_id
    assert actual.request_binding.dataset_version == 2
    assert actual.request_binding.dataset_checksum == f.dataset.checksum
    assert actual.checksum == f.selected_ref.checksum
    assert actual.content == f.blobs[f.selected_ref.artifact_id].content
    assert len(f.assignment_queries) == 1


async def test_legacy_dataset_keeps_old_input_path() -> None:
    f = await fixture(schema=1)
    assert await approved(f) is None


@pytest.mark.parametrize("missing", ["task", "assignment"])
async def test_missing_task_or_evaluation_binding_does_not_claim_v2_input(missing: str) -> None:
    from gridcrew_persistence.evaluation_request_inputs import approved_evaluation_request

    f = await fixture()
    task_id, reference = f.selected_task.id, f.selected_ref
    f.rows[Task if missing == "task" else EvaluationCaseTask] = []
    assert (
        await approved_evaluation_request(
            cast(AsyncSession, f), f.subject.tenant_id, task_id, reference
        )
        is None
    )


async def test_duplicate_assignment_is_rejected_instead_of_selecting_first() -> None:
    f = await fixture()
    duplicate = copy(f.selected_assignment)
    duplicate.run_id = uuid4()
    f.rows[EvaluationCaseTask].append(duplicate)
    with pytest.raises(InvalidMutation):
        await approved(f)


@pytest.mark.parametrize(
    "cls",
    [
        EvaluationRun,
        DatasetVersion,
        SuiteVersion,
        EvaluationDataset,
        EvaluationSuite,
        EmployeeRelease,
        EmployeeEvaluationContext,
        EmployeeReleaseEvaluationBinding,
        EvaluationCaseInput,
        Artifact,
        ArtifactVersion,
    ],
)
async def test_bound_v2_missing_any_immutable_layer_is_rejected(cls: type[Any]) -> None:
    f = await fixture()
    f.rows[cls] = []
    with pytest.raises(InvalidMutation):
        await approved(f)


@pytest.mark.parametrize("cls", [EvaluationRun, DatasetVersion, SuiteVersion])
async def test_snapshot_checksum_at_each_versioned_layer_is_verified(cls: type[Any]) -> None:
    f = await fixture()
    f.rows[cls][0].checksum = "a" * 64
    with pytest.raises(InvalidMutation):
        await approved(f)


@pytest.mark.parametrize(
    "cls,field",
    [
        (cls, field)
        for cls in (
            EvaluationRun,
            EvaluationDataset,
            EvaluationSuite,
            EmployeeEvaluationContext,
            Artifact,
        )
        for field in ("tenant_id", "organization_id", "workspace_id")
        if cls is not Artifact or field != "organization_id"
    ],
)
async def test_each_scoped_layer_cannot_cross_task_scope(cls: type[Any], field: str) -> None:
    f = await fixture()
    row = f.goal_row(cls) if cls is Artifact else f.rows[cls][0]
    setattr(row, field, uuid4())
    with pytest.raises(InvalidMutation):
        await approved(f)


@pytest.mark.parametrize("field", ["artifact_id", "artifact_version", "checksum"])
async def test_requested_goal_reference_must_match_registered_case(field: str) -> None:
    f = await fixture()
    value: UUID | int | str = (
        uuid4() if field == "artifact_id" else 2 if field == "artifact_version" else "a" * 64
    )
    changed = f.selected_ref.model_copy(update={field: value})
    with pytest.raises(InvalidMutation):
        await approved(f, reference=changed)


@pytest.mark.parametrize(
    "field", ["employee_id", "execution_principal_id", "evaluation_context_id"]
)
async def test_self_consistent_task_manifest_cannot_replace_frozen_run_execution_target(
    field: str,
) -> None:
    f = await fixture()
    f.selected_task.input_manifest = {**f.selected_task.input_manifest, field: str(uuid4())}
    digest = payload_checksum(f.selected_task.input_manifest)
    f.selected_task.input_digest = f.selected_assignment.input_digest = digest
    with pytest.raises(InvalidMutation):
        await approved(f)


@pytest.mark.parametrize("change", ["goal", "Task_digest", "assignment_digest", "release_id"])
async def test_task_goal_digest_assignment_and_release_are_exact(change: str) -> None:
    f = await fixture()
    if change == "goal":
        f.selected_task.goal = "Different synthetic task goal"
    elif change == "Task_digest":
        f.selected_task.input_digest = "a" * 64
    elif change == "assignment_digest":
        f.selected_assignment.input_digest = "a" * 64
    else:
        f.selected_task.employee_release_id = uuid4()
    with pytest.raises(InvalidMutation):
        await approved(f)


@pytest.mark.parametrize("cls", [EvaluationDataset, EvaluationSuite])
async def test_current_parent_may_advance_while_fixed_versions_remain_exact(cls: type[Any]) -> None:
    f = await fixture()
    f.rows[cls][0].current_version += 1
    assert await approved(f) is not None


async def test_dataset_parent_cannot_claim_older_current_version() -> None:
    f = await fixture()
    f.rows[EvaluationDataset][0].current_version = 1
    with pytest.raises(InvalidMutation):
        await approved(f)


@pytest.mark.parametrize("cls", [EvaluationDataset, EvaluationSuite])
async def test_disabled_parent_is_only_accepted_for_full_pinned_historical_read(
    cls: type[Any],
) -> None:
    f = await fixture()
    f.rows[cls][0].status = "disabled"
    with pytest.raises(InvalidMutation):
        await approved(f)
    assert await approved(f, historical=True) is not None
    f.rows[DatasetVersion][0].checksum = "a" * 64
    with pytest.raises(InvalidMutation):
        await approved(f, historical=True)


async def test_revoked_release_historical_read_still_requires_exact_snapshot() -> None:
    f = await fixture()
    f.release_row.status = "revoked"
    with pytest.raises(InvalidMutation):
        await approved(f)
    assert await approved(f, historical=True) is not None
    f.release_row.checksum = "a" * 64
    with pytest.raises(InvalidMutation):
        await approved(f, historical=True)


@pytest.mark.parametrize(
    "field,value",
    [
        ("checksum", "a" * 64),
        ("size_bytes", 1),
        ("media_type", "text/plain"),
        ("storage_status", "failed"),
        ("scan_status", "infected"),
    ],
)
async def test_goal_artifact_version_must_match_actual_compiled_payload(
    field: str, value: object
) -> None:
    f = await fixture()
    setattr(f.goal_row(ArtifactVersion), field, value)
    with pytest.raises(InvalidMutation):
        await approved(f)


class NoDatabaseReads:
    async def get(self, *_: object, **__: object) -> Any:
        raise AssertionError("Legacy or malformed input must not open the new evaluation reader")

    async def scalars(self, *_: object, **__: object) -> Any:
        raise AssertionError("Legacy or malformed input must not query evaluation assignments")


def download(raw: bytes, media_type: str = "application/json") -> ArtifactDownload:
    return ArtifactDownload("synthetic", media_type, hashlib.sha256(raw).hexdigest(), len(raw), raw)


async def test_classifier_preserves_legacy_case_bytes_without_new_database_reads() -> None:
    from gridcrew_persistence.evaluation_request_inputs import classify_task_model_input

    expected = case_input_payload(evaluation_preset().cases[0])
    reference = PayloadReference(
        artifact_id=uuid4(), artifact_version=1, checksum=expected.checksum
    )
    actual = await classify_task_model_input(
        cast(AsyncSession, NoDatabaseReads()),
        uuid4(),
        uuid4(),
        reference,
        download(expected.content),
    )
    assert actual == expected and actual.request_binding is None


@pytest.mark.parametrize("fixture_index", range(20))
async def test_classifier_preserves_original_fixture_bytes_without_new_database_reads(
    fixture_index: int,
) -> None:
    from gridcrew_persistence.evaluation_request_inputs import classify_task_model_input

    source = evaluation_preset().fixtures[fixture_index]
    original = download(source.content_utf8.encode(), source.media_type)
    reference = PayloadReference(
        artifact_id=uuid4(), artifact_version=1, checksum=original.checksum
    )
    actual = await classify_task_model_input(
        cast(AsyncSession, NoDatabaseReads()),
        uuid4(),
        uuid4(),
        reference,
        original,
    )
    assert actual.kind == "source_fixture" and actual.fixture is not None
    # Distinct fixture metadata may share exact bytes; preserve the old byte classifier.
    assert actual.content == original.content and actual.checksum == source.checksum
    assert actual.media_type == source.media_type


@pytest.mark.parametrize(
    "raw",
    [
        b"not json",
        b"{}",
        b'{"profile":"unapproved"}',
        b'{"profile":"gridcrew.m3.synthetic.case-input.v1","goal":"changed"}',
    ],
)
async def test_classifier_keeps_original_bad_input_failure_without_new_database_reads(
    raw: bytes,
) -> None:
    from gridcrew_persistence.evaluation_request_inputs import classify_task_model_input

    source = download(raw)
    reference = PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=source.checksum)
    with pytest.raises(InvalidMutation):
        await classify_task_model_input(
            cast(AsyncSession, NoDatabaseReads()),
            uuid4(),
            uuid4(),
            reference,
            source,
        )


async def test_classifier_new_v2_bytes_require_complete_bound_chain() -> None:
    from gridcrew_persistence.evaluation_request_inputs import classify_task_model_input

    f = await fixture()
    expected = await approved(f)
    actual = await classify_task_model_input(
        cast(AsyncSession, f),
        f.subject.tenant_id,
        f.selected_task.id,
        f.selected_ref,
        download(expected.content),
    )
    assert actual == expected
    f.rows[EvaluationCaseInput] = []
    with pytest.raises(InvalidMutation):
        await classify_task_model_input(
            cast(AsyncSession, f),
            f.subject.tenant_id,
            f.selected_task.id,
            f.selected_ref,
            download(expected.content),
        )


async def test_classifier_never_accepts_self_declared_v2_profile_with_changed_body() -> None:
    from gridcrew_persistence.evaluation_request_inputs import classify_task_model_input

    f = await fixture()
    expected = await approved(f)
    value = json.loads(expected.content)
    value["goal"] = "Different synthetic request"
    forged = download(json.dumps(value, sort_keys=True, separators=(",", ":")).encode())
    with pytest.raises(InvalidMutation):
        await classify_task_model_input(
            cast(AsyncSession, f), f.subject.tenant_id, f.selected_task.id, f.selected_ref, forged
        )


async def test_classifier_oversized_self_declared_v2_never_queries_database() -> None:
    from gridcrew_persistence.evaluation_request_inputs import classify_task_model_input

    source = download(
        json.dumps(
            {"profile": "gridcrew.m3.synthetic.case-input.v2", "padding": "x" * 65536}
        ).encode()
    )
    reference = PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=source.checksum)
    with pytest.raises(InvalidMutation):
        await classify_task_model_input(
            cast(AsyncSession, NoDatabaseReads()), uuid4(), uuid4(), reference, source
        )


async def test_goal_version_without_scan_is_not_misclassified_as_infected() -> None:
    f = await fixture()
    f.goal_row(ArtifactVersion).scan_status = "not_scanned"
    assert await approved(f) is not None


async def test_actual_runtime_S09_binding_keeps_the_added_file_identity_in_order() -> None:
    f = await fixture(runtime=True)
    actual = await approved(f)
    expected = next(
        fixture
        for fixture in f.dataset.snapshot.fixtures
        if (fixture.fixture_key, fixture.source_version) == ("file.records", 1)
    )
    assert len(actual.source_bindings) == 1
    binding = actual.source_bindings[0]
    assert (binding.source.fixture_key, binding.source.version, binding.source.checksum) == (
        "file.records",
        1,
        expected.checksum,
    )
    assert binding.artifact == expected.artifact
    stored_sources = cast(list[dict[str, object]], f.selected_task.input_manifest["sources"])
    assert tuple(
        value.artifact.model_dump(mode="json") for value in actual.source_bindings
    ) == tuple(stored_sources)


async def test_identical_source_bytes_do_not_collapse_distinct_logical_or_artifact_identities() -> (
    None
):
    from gridcrew_persistence.evaluation_request_inputs import approved_evaluation_request

    f = await fixture()
    assignment = next(
        row
        for row in f.rows[EvaluationCaseTask]
        if row.case_id == "delivery_review-N01" and row.round_number == 1
    )
    task = next(row for row in f.rows[Task] if row.id == assignment.task_id)
    result = await approved_evaluation_request(
        cast(AsyncSession, f), task.tenant_id, task.id, f.goals[assignment.case_id]
    )
    assert result is not None and len(result.source_bindings) == 2
    left, right = result.source_bindings
    assert (left.source.fixture_key, right.source.fixture_key) == (
        "delivery.receipt",
        "delivery.claim",
    )
    assert left.source.checksum == right.source.checksum
    assert left.artifact.artifact_id != right.artifact.artifact_id
    assert tuple(
        binding.artifact.model_dump(mode="json") for binding in result.source_bindings
    ) == tuple(task.input_manifest["sources"])


@pytest.mark.parametrize(
    "damage", ["swap_same_bytes", "other_artifact_same_sha", "other_version_same_sha"]
)
async def test_even_self_consistent_Run_Task_source_tampering_must_match_the_Dataset(
    damage: str,
) -> None:
    from gridcrew_persistence.evaluation_request_inputs import approved_evaluation_request

    f = await fixture()
    assignment = next(
        row
        for row in f.rows[EvaluationCaseTask]
        if row.case_id == "delivery_review-N01" and row.round_number == 1
    )
    task = next(row for row in f.rows[Task] if row.id == assignment.task_id)
    run = f.rows[EvaluationRun][0]
    case = next(value for value in run.snapshot["cases"] if value["case_id"] == assignment.case_id)
    assert case["sources"][0]["checksum"] == case["sources"][1]["checksum"]
    if damage == "swap_same_bytes":
        case["sources"].reverse()
    elif damage == "other_artifact_same_sha":
        case["sources"][0]["artifact_id"] = str(uuid4())
    else:
        case["sources"][0]["artifact_version"] += 1
    task.input_manifest["sources"] = case["sources"]
    task.input_digest = assignment.input_digest = payload_checksum(task.input_manifest)
    run.checksum = payload_checksum(run.snapshot)
    with pytest.raises(InvalidMutation, match="Run sources differ"):
        await approved_evaluation_request(
            cast(AsyncSession, f), task.tenant_id, task.id, f.goals[assignment.case_id]
        )


@pytest.mark.parametrize("damage", ["remove_runtime_source", "remove_runtime_pin"])
async def test_runtime_source_is_authorized_only_by_the_fixed_profile_and_exact_Dataset(
    damage: str,
) -> None:
    f = await fixture(runtime=True)
    run = f.rows[EvaluationRun][0]
    case = next(
        value
        for value in run.snapshot["cases"]
        if value["case_id"] == f.selected_assignment.case_id
    )
    if damage == "remove_runtime_source":
        case["sources"] = []
        f.selected_task.input_manifest["sources"] = []
        f.selected_task.input_digest = f.selected_assignment.input_digest = payload_checksum(
            f.selected_task.input_manifest
        )
    else:
        run.snapshot.pop("runtime_bindings")
    run.checksum = payload_checksum(run.snapshot)
    with pytest.raises(InvalidMutation, match="Run sources differ"):
        await approved(f)
