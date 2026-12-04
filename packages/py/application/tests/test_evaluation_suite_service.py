"""Suite configuration with explicit port doubles, not native runs or provider evidence."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_observers import packaged_observer_code
from gridcrew_application.evaluation_rules import evaluation_rules
from gridcrew_application.evaluation_sources import EvaluationSourceProofStore
from gridcrew_application.evaluation_suites import EvaluationSuiteService, EvaluationSuiteStore
from gridcrew_application.policy import Action
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.evaluation_suites import (
    AppendEvaluationSuite,
    CreateEvaluationSuite,
    DatasetVersionReference,
    EvaluationSuiteDefinition,
    EvaluationSuiteSnapshot,
    EvaluationSuiteVersionView,
    EvaluationSuiteView,
)
from gridcrew_contracts.runtime_policies import AutonomyPolicyDefinition, ModelPolicyDefinition
from gridcrew_domain.assembly import payload_checksum
from pydantic import ValidationError

from packages.py.application.tests.test_evaluation_dataset_service import Sources
from packages.py.application.tests.test_evaluation_dataset_service import fixture as dataset_fixture
from packages.py.application.tests.test_source_registrations import Fixture
from tests.fixtures.m3_evaluation_observers import changed_pin


@pytest.mark.parametrize(
    "policy_mode,rules_mode", [(False, False), (True, True), (False, True), (True, False)]
)
async def test_new_suite_requires_its_model_policy_and_scoring_to_use_the_same_input_profile(
    policy_mode: bool, rules_mode: bool
) -> None:
    f, _, _, store, service, request = await fixture()
    old_reader = service._policies.get_version

    async def read_policy(*args: Any, **kw: Any) -> Any:
        value = await old_reader(*args, **kw)
        if value.snapshot.kind == "model_policy":
            definition = ModelPolicyDefinition(
                name="Model",
                input_verification="observed_usage_reference_v2" if policy_mode else None,
            )
            value.snapshot.definition = definition
        return value

    service._policies = cast(
        RuntimePolicyService,
        SimpleNamespace(
            get_object=service._policies.get_object,
            get_version=read_policy,
        ),
    )
    service._current_rules = lambda: evaluation_rules(usage_based=rules_mode)
    if policy_mode != rules_mode:
        with pytest.raises(InvalidMutation, match="profiles differ"):
            await service.create(f.subject, request, "profile-mismatch")
        assert store.writes == 0
    else:
        result = await service.create(f.subject, request, "profile-match")
        assert result.snapshot.rules.uses_observed_usage is rules_mode
        assert result.snapshot.model_settings.uses_observed_usage is policy_mode
        assert store.writes == 1


class Store:
    record: EvaluationSuiteVersionView | None = None
    writes = 0

    async def get(self, *_: object) -> EvaluationSuiteView | None:
        return self.record.suite if self.record else None

    async def get_version(self, *_: object) -> EvaluationSuiteVersionView | None:
        return self.record

    async def recent(
        self, tenant: UUID, limit: int, workspace_id: UUID | None = None
    ) -> tuple[EvaluationSuiteView, ...]:
        if not self.record:
            return ()
        suite = self.record.suite
        return (
            (suite,)
            if suite.tenant_id == tenant and workspace_id in (None, suite.workspace_id)
            else ()
        )

    async def save(
        self,
        context: object,
        snapshot: EvaluationSuiteSnapshot,
        metadata: object,
        creation: CreateEvaluationSuite | None,
        expected: int,
    ) -> EvaluationSuiteVersionView:
        self.writes += 1
        assert creation is not None
        self.record = EvaluationSuiteVersionView(
            suite=EvaluationSuiteView(
                id=snapshot.suite_id,
                tenant_id=snapshot.tenant_id,
                organization_id=snapshot.organization_id,
                workspace_id=snapshot.workspace_id,
                owner_principal_id=uuid4(),
                business_key=creation.business_key,
                name=creation.name,
                current_version=1,
                status="active",
            ),
            snapshot=snapshot,
            checksum=payload_checksum(snapshot.model_dump(mode="json")),
            created_by=uuid4(),
            created_at=datetime.now(UTC),
        )
        return self.record


async def fixture() -> tuple[
    Fixture, Sources, SimpleNamespace, Store, EvaluationSuiteService, CreateEvaluationSuite
]:
    f, _, sources, datasets, request = dataset_fixture()
    dataset = await datasets.create(f.subject, request, "fixture.dataset")
    model = f.source.environment.model_copy(update={"kind": "model_policy", "object_id": uuid4()})
    autonomy = model.model_copy(update={"kind": "autonomy_policy", "object_id": uuid4()})
    definitions = {
        model.object_id: ModelPolicyDefinition(name="Model"),
        autonomy.object_id: AutonomyPolicyDefinition(name="Autonomy"),
    }
    state = SimpleNamespace(
        denied=False, missing_environment=False, active=True, environment_writing=[]
    )

    async def policy_object(*_: object) -> object:
        return SimpleNamespace(status="active" if state.active else "disabled")

    async def policy_version(subject: object, kind: object, identity: UUID, version: int) -> object:
        if state.denied:
            raise AuthorizationDenied("Current policy read denied")
        ref = model if identity == model.object_id else autonomy
        return SimpleNamespace(
            checksum=ref.checksum,
            snapshot=SimpleNamespace(
                kind=ref.kind,
                object_id=identity,
                version=version,
                scope=ref.scope,
                definition=definitions[identity],
            ),
        )

    async def environment(*_: object, **options: object) -> object:
        state.environment_writing.append(options.get("writing"))
        return SimpleNamespace(
            object=SimpleNamespace(
                tenant_id=f.artifact.tenant_id,
                organization_id=f.artifact.organization_id,
                workspace_id=f.artifact.workspace_id,
            )
        )

    async def proof(*_: object) -> object:
        source = f.source
        if state.missing_environment:
            source = source.model_copy(
                update={"environment": source.environment.model_copy(update={"version": 2})}
            )
        return (None, source)

    store = Store()
    service = EvaluationSuiteService(
        datasets._authorization,
        datasets._platform,
        datasets,
        cast(
            RuntimePolicyService,
            SimpleNamespace(get_object=policy_object, get_version=policy_version),
        ),
        cast(ConnectorEnvironmentService, SimpleNamespace(get_version=environment)),
        cast(EvaluationSourceProofStore, SimpleNamespace(get=proof)),
        cast(EvaluationSuiteStore, store),
        current_rules=evaluation_rules,
    )
    payload = CreateEvaluationSuite(
        workspace_id=request.workspace_id,
        business_key="fixture.suite",
        name="Fixture suite",
        definition=EvaluationSuiteDefinition(
            dataset=DatasetVersionReference(
                dataset_id=dataset.dataset.id, version=1, checksum=dataset.checksum
            ),
            candidate_position_key="source_cite",
            model_policy=model,
            autonomy_policy=autonomy,
            environments=(f.source.environment,),
        ),
    )
    return f, sources, state, store, service, payload


async def test_registration_pins_sixty_cases_three_rounds_policies_and_pending_qualification() -> (
    None
):
    f, _, _, store, service, request = await fixture()
    value = await service.create(f.subject, request, "suite-create")
    assert store.writes == 1
    assert value.snapshot.rules.case_count == 60 and value.snapshot.rules.complete_rounds == 3
    assert value.snapshot.rules.minimum_correct_routing == 9
    assert value.snapshot.qualification == "configuration_registered_runtime_validation_pending"
    assert value.snapshot.model_settings.budgets.task == 1000000
    assert value.snapshot.model_settings.primary_target == "bailian.cn.flash.20260715"


async def test_manage_denial_prevents_any_suite_write() -> None:
    f, _, _, store, service, request = await fixture()
    f.denied = Action.EVALUATION_MANAGE
    with pytest.raises(AuthorizationDenied):
        await service.create(f.subject, request, "suite-create")
    assert store.writes == 0


@pytest.mark.parametrize("change", ["dataset_sha", "model_sha", "missing_environment", "disabled"])
async def test_stale_or_incomplete_dependencies_are_rejected(change: str) -> None:
    f, _, state, store, service, request = await fixture()
    definition = request.definition
    if change == "dataset_sha":
        definition = definition.model_copy(
            update={"dataset": definition.dataset.model_copy(update={"checksum": "f" * 64})}
        )
    elif change == "model_sha":
        definition = definition.model_copy(
            update={
                "model_policy": definition.model_policy.model_copy(update={"checksum": "f" * 64})
            }
        )
    elif change == "missing_environment":
        state.missing_environment = True
    else:
        state.active = False
    with pytest.raises(InvalidMutation):
        await service.create(
            f.subject, request.model_copy(update={"definition": definition}), "suite"
        )
    assert store.writes == 0


async def test_history_and_list_recheck_current_source_and_policy_permissions() -> None:
    f, sources, state, store, service, request = await fixture()
    value = await service.create(f.subject, request, "suite-create")
    assert await service.recent(f.subject, 1, value.suite.workspace_id) == ((value.suite,), False)
    assert await service.recent(f.subject, 1, uuid4()) == ((), False)
    assert await service.get_version(f.subject, value.suite.id, 1) == value
    state.denied = True
    with pytest.raises(AuthorizationDenied):
        await service.get(f.subject, value.suite.id)
    assert await service.recent(f.subject, 20) == ((), False)
    assert await service.recent(f.subject, 20, value.suite.workspace_id) == ((), False)
    state.denied, sources.denied = False, True
    with pytest.raises(AuthorizationDenied):
        await service.get(f.subject, value.suite.id)
    assert store.writes == 1


async def test_run_verification_rechecks_current_active_policy_and_environment() -> None:
    f, _, state, store, service, request = await fixture()
    value = await service.create(f.subject, request, "suite-create")
    state.environment_writing.clear()
    assert await service.verify_for_run(f.subject, value.suite.id, 1) == value
    assert state.environment_writing == [False, True]
    assert store.writes == 1


@pytest.mark.parametrize("change", ["suite_disabled", "policy_disabled", "rules", "permission"])
async def test_run_verification_refuses_historical_but_unavailable_configuration(
    change: str,
) -> None:
    f, _, state, store, service, request = await fixture()
    value = await service.create(f.subject, request, "suite-create")
    if change == "suite_disabled":
        store.record = value.model_copy(
            update={"suite": value.suite.model_copy(update={"status": "disabled"})}
        )
    elif change == "policy_disabled":
        state.active = False
    elif change == "rules":
        rules = value.snapshot.rules.model_copy(update={"minimum_correct_routing": 8})
        store.record = value.model_copy(
            update={"snapshot": value.snapshot.model_copy(update={"rules": rules})}
        )
    else:
        state.denied = True
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await service.verify_for_run(f.subject, value.suite.id, 1)
    assert store.writes == 1


async def test_client_cannot_replace_rules_results_or_runtime_readiness() -> None:
    _, _, _, _, _, request = await fixture()
    for field in ("passed", "rules", "qualification", "model_settings"):
        with pytest.raises(ValidationError):
            CreateEvaluationSuite.model_validate({**request.model_dump(mode="json"), field: True})
    with pytest.raises(ValidationError):
        AppendEvaluationSuite.model_validate(
            {"expected_version": True, "definition": request.definition.model_dump()}
        )
    with pytest.raises(ValidationError):
        EvaluationSuiteDefinition.model_validate(
            {**request.definition.model_dump(), "environments": request.definition.environments * 2}
        )


def test_packaged_rules_match_frozen_migration_and_candidate_mapping() -> None:
    from pathlib import Path

    from gridcrew_application.evaluation_rules import evaluation_rules

    rules = evaluation_rules()
    migration = Path("migrations/versions/0030_m3_evaluation_suites.py").read_text()
    assert rules.scoring_code_checksum in migration
    assert rules.candidate_expectations_checksum in migration
    assert rules.hard_gate_failure_limit == 0 and rules.invalid_output_execution_limit == 0


async def test_suite_freezes_current_code_and_old_versions_stay_readable_after_code_change() -> (
    None
):
    f, _, _, store, service, request = await fixture()
    original = evaluation_rules(packaged_observer_code())
    service._current_rules = lambda: original
    created = await service.create(f.subject, request, "pinned-suite")
    assert created.snapshot.rules == original
    assert await service.verify_for_run(f.subject, created.suite.id, 1) == created
    assert original.observer_code is not None
    current = evaluation_rules(changed_pin(original.observer_code))
    service._current_rules = lambda: current
    assert await service.get_version(f.subject, created.suite.id, 1) == created
    with pytest.raises(InvalidMutation):
        await service.verify_for_run(f.subject, created.suite.id, 1)
    assert store.writes == 1


async def test_suite_drift_during_dependency_io_creates_no_version() -> None:
    f, _, _, store, service, request = await fixture()
    pin = packaged_observer_code()
    rules = evaluation_rules(pin)
    current = [rules]
    service._current_rules = lambda: current[0]
    original = service._environments.get_version

    async def change(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        current[0] = evaluation_rules(changed_pin(pin))
        return result

    service._environments.get_version = change  # type: ignore[method-assign]
    with pytest.raises(InvalidMutation, match="implementation changed"):
        await service.create(f.subject, request, "changed-during-suite")
    assert store.writes == 0
