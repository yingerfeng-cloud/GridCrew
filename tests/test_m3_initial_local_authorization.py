"""Initializer checks with explicit SQL/settings ports; no PostgreSQL proof."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

import pytest
from gridcrew_application.access_control import BASELINE_ROLE_ACTIONS, NON_DELEGABLE_ACTIONS
from gridcrew_application.authorization import ScopeType
from gridcrew_application.policy import M3_AUTHORING_ACTIONS, PolicyGrant, policy_checksum
from gridcrew_config import Environment
from pydantic import SecretStr

from scripts import bootstrap_local_identity as boot
from scripts.m3_database_support import migration_head, source_fingerprint

SOURCE = source_fingerprint()
HEAD = migration_head()


def consent(**changes: Any) -> boot.M3AcceptanceBootstrap:
    values: dict[str, Any] = dict(
        source_sha256=SOURCE,
        initialization_plan_sha256="b" * 64,
        request_id=uuid4(),
        reason="Synthetic local acceptance initialization",
    )
    values.update(changes)
    return boot.M3AcceptanceBootstrap(**values)


def human(subject: str = boot.LOCAL_ADMIN_SUBJECT) -> boot.HumanSeed:
    return boot.HumanSeed(subject, "Synthetic local operator", "operator@example.invalid")


class SqlPort:
    """Only ordering, returned head/freshness and compiled event values are observed."""

    def __init__(self) -> None:
        self.head: str | list[str] | None = HEAD
        self.occupied: object = False
        self.queries: list[str] = []
        self.writes: list[tuple[str, dict[str, Any]]] = []
        self.fail_outbox = False

    async def scalar(self, query: object) -> object:
        sql = str(query)
        self.queries.append(sql)
        if "FROM alembic_version" in sql:
            return self.head
        assert "EXISTS" in sql and "FROM tenants" in sql and "FROM principals" in sql
        assert "FROM audit_events" in sql and "FROM outbox_events" in sql
        return self.occupied

    async def execute(self, query: Any, params: dict[str, Any] | None = None) -> Any:
        sql = str(query)
        self.queries.append(sql)
        if "FROM alembic_version" in sql:
            values = (
                []
                if self.head is None
                else self.head
                if isinstance(self.head, list)
                else [self.head]
            )
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: values))
        if sql.startswith("INSERT"):
            table = getattr(getattr(query, "table", None), "name", "baseline_fixture")
            if table == "outbox_events" and self.fail_outbox:
                raise RuntimeError("explicit synthetic outbox failure")
            stored_values = params if params is not None else query.compile().params
            self.writes.append((table, stored_values))


class EnginePort:
    def __init__(self) -> None:
        self.connection = SqlPort()
        self.committed = False
        self.disposed = False
        self.entered = 0

    @asynccontextmanager
    async def begin(self) -> AsyncIterator[SqlPort]:
        self.entered += 1
        previous = list(self.connection.writes)
        try:
            yield self.connection
        except BaseException:
            self.connection.writes = previous
            raise
        else:
            self.committed = True

    async def dispose(self) -> None:
        self.disposed = True


@pytest.fixture
def fixture(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    engine = EnginePort()
    state = SimpleNamespace(
        engine=engine,
        settings=SimpleNamespace(
            env=Environment.TEST,
            oidc_enable_test_provider=True,
            oidc_provider_mode="test-start-dev",
            database_url=SecretStr(
                "postgresql+asyncpg://gridcrew_migrator:test-secret-local@127.0.0.1:25432/gridcrew"
            ),
        ),
        engine_calls=0,
        seeds=[],
        profiles=[],
    )

    def create(settings: object) -> EnginePort:
        assert settings is state.settings
        state.engine_calls += 1
        return engine

    async def seed_human(connection: SqlPort, issuer: str, value: boot.HumanSeed) -> UUID:
        assert connection is state.engine.connection
        identity = uuid5(NAMESPACE_URL, "synthetic-human:" + value.subject)
        state.seeds.append(("human", value.subject, identity))
        return identity

    async def seed_service(connection: SqlPort, issuer: str, subject: str) -> UUID:
        assert connection is state.engine.connection
        state.seeds.append(("service", subject))
        return uuid5(NAMESPACE_URL, "synthetic-service:" + subject)

    async def seed_platform(connection: SqlPort) -> None:
        assert connection is state.engine.connection
        state.seeds.append(("platform",))

    async def seed_baseline(connection: SqlPort, **values: Any) -> None:
        assert connection is state.engine.connection
        state.seeds.append(("baseline", values))

    async def seed_role(connection: SqlPort, role_key: str, actions: tuple[str, ...]) -> UUID:
        assert connection is state.engine.connection
        state.profiles.append((role_key, actions))
        return uuid5(NAMESPACE_URL, "gridcrew:local:role:" + role_key)

    async def seed_assignment(
        connection: SqlPort, principal_id: UUID, role_id: UUID, role_key: str
    ) -> None:
        assert connection is state.engine.connection
        state.profiles.append((principal_id, role_id, role_key))

    state.settings.oidc_issuer = "http://127.0.0.1:28181/realms/gridcrew-local"
    monkeypatch.setattr(boot, "load_settings", lambda: state.settings)
    monkeypatch.setattr(boot, "create_database_engine", create)
    monkeypatch.setattr(boot, "_seed_human", seed_human)
    monkeypatch.setattr(boot, "_seed_service", seed_service)
    monkeypatch.setattr(boot, "_seed_platform_fixture", seed_platform)
    monkeypatch.setattr(boot, "_seed_authorization_baseline", seed_baseline)
    monkeypatch.setattr(boot, "_seed_role_policy", seed_role)
    monkeypatch.setattr(boot, "_seed_role_assignment", seed_assignment)
    return state


@pytest.mark.parametrize(
    "changes",
    [
        {"source_sha256": ""},
        {"source_sha256": "unbound"},
        {"initialization_plan_sha256": "A" * 64},
        {"initialization_plan_sha256": None},
        {"request_id": UUID(int=0)},
        {"request_id": "not-a-UUID"},
        {"reason": ""},
        {"reason": " "},
        {"reason": "x" * 513},
    ],
)
def test_profile_requires_explicit_bounded_nonsecret_references(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        consent(**changes)


async def test_default_initializer_does_not_add_m3_permissions(fixture: SimpleNamespace) -> None:
    await boot.bootstrap([human()], "synthetic-service")
    assert fixture.engine.committed and fixture.engine.disposed
    assert fixture.profiles == []
    assert not any(
        "alembic_version" in query or "EXISTS" in query
        for query in fixture.engine.connection.queries
    )
    assert not any(
        table in {"audit_events", "outbox_events"} for table, _ in fixture.engine.connection.writes
    )
    assert "model_policy:manage" not in BASELINE_ROLE_ACTIONS["tenant_admin"]


@pytest.mark.parametrize("value", [None, "0046_m3_evaluation_workflow"])
async def test_old_or_unknown_migrations_reject_before_fixture_writes(
    fixture: SimpleNamespace, value: str | None
) -> None:
    fixture.engine.connection.head = value
    with pytest.raises(RuntimeError, match="current migrated database"):
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert fixture.engine.connection.writes == [] and fixture.seeds == []
    assert fixture.engine.disposed and not fixture.engine.committed


@pytest.mark.parametrize("occupied", [True, None, 0, "false"])
async def test_nonempty_or_unverified_database_cannot_elevate_an_existing_subject(
    fixture: SimpleNamespace, occupied: object
) -> None:
    fixture.engine.connection.occupied = occupied
    with pytest.raises(RuntimeError, match="empty local database"):
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert fixture.seeds == [] and fixture.profiles == []
    assert fixture.engine.connection.writes == []
    assert fixture.engine.disposed and not fixture.engine.committed


@pytest.mark.parametrize(
    "env,enabled", [(Environment.PRODUCTION, True), (Environment.TEST, False), ("staging", True)]
)
async def test_profile_cannot_be_installed_outside_enabled_local_test_mode(
    fixture: SimpleNamespace, env: object, enabled: bool
) -> None:
    fixture.settings.env, fixture.settings.oidc_enable_test_provider = env, enabled
    with pytest.raises(SystemExit):
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert fixture.engine_calls == 0 and fixture.profiles == []


@pytest.mark.parametrize("humans", [[], [human("other")], [human(), human()]])
async def test_initial_owner_must_be_present_once_before_settings_or_sql(
    fixture: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, humans: list[boot.HumanSeed]
) -> None:
    def forbidden() -> None:
        raise AssertionError("invalid profile must be rejected before settings")

    monkeypatch.setattr(boot, "load_settings", forbidden)
    with pytest.raises(ValueError, match="present once"):
        await boot.bootstrap(humans, "synthetic-service", initial_m3_profile=consent())
    assert fixture.engine_calls == 0


async def test_changed_source_binding_rejects_before_settings_or_sql(
    fixture: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    def forbidden() -> None:
        raise AssertionError("changed source must not reach settings")

    monkeypatch.setattr(boot, "load_settings", forbidden)
    with pytest.raises(ValueError, match="source changed"):
        await boot.bootstrap(
            [human()], "synthetic-service", initial_m3_profile=consent(source_sha256="0" * 64)
        )
    assert fixture.engine_calls == 0


async def test_initial_operator_profile_has_exact_owner_and_unified_atomic_audit(
    fixture: SimpleNamespace,
) -> None:
    profile = consent()
    await boot.bootstrap(
        [human(), human("synthetic-reviewer")], "synthetic-service", initial_m3_profile=profile
    )
    assert fixture.engine.committed and fixture.engine.disposed
    assert len(fixture.profiles) == 2
    assert fixture.profiles[0] == (boot.M3_INITIAL_ROLE_KEY, boot.M3_INITIAL_ACTIONS)
    expected_owner = next(
        value[2] for value in fixture.seeds if value[:2] == ("human", boot.LOCAL_ADMIN_SUBJECT)
    )
    assert fixture.profiles[1][0] == expected_owner
    assert fixture.engine.connection.queries[0].startswith("SELECT pg_advisory_xact_lock")
    tables = [name for name, _ in fixture.engine.connection.writes]
    assert tables[-2:] == ["audit_events", "outbox_events"]
    audit, outbox = [
        values
        for name, values in fixture.engine.connection.writes
        if name in {"audit_events", "outbox_events"}
    ]
    assert audit["actor_id"] == outbox["actor_id"] == boot.SYSTEM_ID
    assert audit["actor_type"] == outbox["actor_type"] == "system"
    assert audit["object_id"] == outbox["aggregate_id"]
    assert audit["after_summary"] == outbox["payload"]["result"]
    assert audit["policy_versions"] == []
    assert outbox["producer"] == "gridcrew-local-bootstrap"
    result = audit["after_summary"]
    assert result["principal_id"] == str(expected_owner)
    assert result["explicit_actions"] == list(boot.M3_INITIAL_ACTIONS)
    assert result["source_sha256"] == SOURCE
    assert result["initialization_plan_sha256"] == profile.initialization_plan_sha256
    assert result["model_runtime_started"] is False
    assert result["evaluation_or_publication_qualification_issued"] is False
    assert all(
        table not in {"employee_releases", "tasks", "model_budget_pools", "model_calibration_runs"}
        for table in tables
    )


async def test_outbox_failure_does_not_commit_the_initial_profile(fixture: SimpleNamespace) -> None:
    fixture.engine.connection.fail_outbox = True
    with pytest.raises(RuntimeError, match="outbox failure"):
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert fixture.engine.disposed and not fixture.engine.committed
    assert fixture.engine.connection.writes == []


def test_profile_is_explicit_and_does_not_open_automatic_baseline_or_management_delegation() -> (
    None
):
    assert len(boot.M3_INITIAL_ACTIONS) == 39
    assert set(boot.M3_INITIAL_ACTIONS) <= M3_AUTHORING_ACTIONS
    assert not set(boot.M3_INITIAL_ACTIONS) & (NON_DELEGABLE_ACTIONS | {"*"})
    assert not set(boot.M3_INITIAL_ACTIONS) & set(BASELINE_ROLE_ACTIONS["tenant_admin"])
    grant = PolicyGrant(
        policy_id=uuid4(),
        version=1,
        effect="allow",
        actions=boot.M3_INITIAL_ACTIONS,
        conditions={},
        schema_version=1,
        checksum=policy_checksum(effect="allow", actions=boot.M3_INITIAL_ACTIONS, conditions={}),
        scope_type=ScopeType.TENANT,
    )
    assert grant.allows_action("model_policy:manage")
    assert not replace(grant, automatic_baseline=True).allows_action("model_policy:manage")


@pytest.mark.parametrize(
    "value",
    [
        pytest.param(
            "postgresql+asyncpg://gridcrew:test-secret-local@remote.invalid:25432/gridcrew",
            id="remote",
        ),
        pytest.param(
            "postgresql+asyncpg://postgres:test-secret-local@127.0.0.1:25432/gridcrew",
            id="admin-role",
        ),
        pytest.param(
            "postgresql+asyncpg://gridcrew:test-secret-local@127.0.0.1:25432/customer",
            id="other-database",
        ),
        pytest.param(
            "postgresql+asyncpg://gridcrew:test-secret-local@127.0.0.1:25432/gridcrew?host=remote.invalid",
            id="query-host",
        ),
        pytest.param(
            "postgresql://gridcrew:test-secret-local@127.0.0.1:25432/gridcrew", id="other-driver"
        ),
        pytest.param(
            "postgresql+asyncpg://gridcrew@127.0.0.1:25432/gridcrew", id="missing-local-password"
        ),
        pytest.param(
            "postgresql+asyncpg://gridcrew:test-secret-local@127.0.0.1:1/gridcrew",
            id="privileged-port",
        ),
        pytest.param("not-a-url", id="malformed"),
    ],
)
async def test_nonlocal_or_ambiguous_database_is_refused_without_engine(
    fixture: SimpleNamespace, value: str
) -> None:
    fixture.settings.database_url = SecretStr(value)
    with pytest.raises(SystemExit, match="explicit local fixture endpoints") as caught:
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert value not in str(caught.value)
    assert fixture.engine_calls == 0


@pytest.mark.parametrize(
    "issuer",
    [
        "https://remote.invalid/realms/gridcrew-local",
        "http://operator:test-secret-local@127.0.0.1:28181/realms/gridcrew-local",
        "http://127.0.0.1:28181/realms/customer",
        "http://127.0.0.1:28181/realms/gridcrew-local?token=test-secret-local",
        "http://127.0.0.1:28181/realms/gridcrew-local#other",
        "http://127.0.0.1:80/realms/gridcrew-local",
        "http://127.0.0.1:bad/realms/gridcrew-local",
    ],
)
async def test_external_or_credential_bearing_issuer_is_refused_without_engine(
    fixture: SimpleNamespace, issuer: str
) -> None:
    fixture.settings.oidc_issuer = issuer
    with pytest.raises(SystemExit, match="explicit local fixture endpoints") as caught:
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert issuer not in str(caught.value)
    assert fixture.engine_calls == 0


@pytest.mark.parametrize("mode", [None, "production", "other"])
async def test_test_provider_boolean_alone_cannot_enable_the_initializer(
    fixture: SimpleNamespace, mode: str | None
) -> None:
    fixture.settings.oidc_provider_mode = mode
    with pytest.raises(SystemExit, match="local development/test provider"):
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert fixture.engine_calls == 0


@pytest.mark.parametrize("database", ["gridcrew", "gridcrew_test", "gridcrew_m3_gate_abc123"])
async def test_only_fresh_local_acceptance_database_names_are_eligible(
    fixture: SimpleNamespace, database: str
) -> None:
    fixture.settings.database_url = SecretStr(
        "postgresql+asyncpg://gridcrew_migrator:test-secret-local@127.0.0.1:25432/" + database
    )
    await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert fixture.engine.committed


@pytest.mark.parametrize("extra", [[], ["--initialization-source-sha256", SOURCE]])
def test_cli_cannot_request_implicit_or_incomplete_initial_authority(
    monkeypatch: pytest.MonkeyPatch, extra: list[str]
) -> None:
    import sys

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bootstrap",
            "--human",
            boot.LOCAL_ADMIN_SUBJECT + "=Synthetic=operator@example.invalid",
            "--service-subject",
            "synthetic-service",
            "--initialize-m3-acceptance-operator",
            *extra,
        ],
    )
    with pytest.raises(SystemExit) as caught:
        boot.main()
    assert caught.value.code == 2


def test_cli_rejects_unused_initialization_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "bootstrap",
            "--human",
            boot.LOCAL_ADMIN_SUBJECT + "=Synthetic=operator@example.invalid",
            "--service-subject",
            "synthetic-service",
            "--initialization-source-sha256",
            SOURCE,
        ],
    )
    with pytest.raises(SystemExit) as caught:
        boot.main()
    assert caught.value.code == 2


@pytest.mark.parametrize("explicit_profile", [False, True])
def test_cli_carries_explicit_profile_only_when_fully_selected(
    monkeypatch: pytest.MonkeyPatch, explicit_profile: bool
) -> None:
    import sys

    observed: list[boot.M3AcceptanceBootstrap | None] = []

    async def record(
        humans: list[boot.HumanSeed],
        service_subject: str,
        *,
        initial_m3_profile: boot.M3AcceptanceBootstrap | None = None,
    ) -> None:
        observed.append(initial_m3_profile)

    args = [
        "bootstrap",
        "--human",
        boot.LOCAL_ADMIN_SUBJECT + "=Synthetic=operator@example.invalid",
        "--service-subject",
        "synthetic-service",
    ]
    if explicit_profile:
        args += [
            "--initialize-m3-acceptance-operator",
            "--initialization-source-sha256",
            SOURCE,
            "--initialization-plan-sha256",
            "b" * 64,
            "--initialization-request-id",
            str(uuid4()),
            "--initialization-reason",
            "Synthetic initial fixture",
        ]
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(boot, "bootstrap", record)
    assert boot.main() == 0
    assert len(observed) == 1
    assert (observed[0] is not None) is explicit_profile


@pytest.mark.parametrize("heads", [[], [HEAD, "synthetic_other_branch"]])
async def test_empty_or_ambiguous_applied_heads_cannot_create_initial_authority(
    fixture: SimpleNamespace, heads: list[str]
) -> None:
    fixture.engine.connection.head = heads
    with pytest.raises(RuntimeError, match="current migrated database"):
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert fixture.engine.connection.writes == [] and fixture.seeds == []
    assert fixture.engine.disposed and not fixture.engine.committed


async def test_source_change_before_commit_rolls_back_the_initial_role_and_events(
    fixture: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import m3_database_support

    checks = 0

    def fingerprint() -> str:
        nonlocal checks
        checks += 1
        return SOURCE if checks == 1 else "0" * 64

    monkeypatch.setattr(m3_database_support, "source_fingerprint", fingerprint)
    with pytest.raises(ValueError, match="source changed"):
        await boot.bootstrap([human()], "synthetic-service", initial_m3_profile=consent())
    assert checks == 2 and fixture.engine.disposed
    assert not fixture.engine.committed and fixture.engine.connection.writes == []
