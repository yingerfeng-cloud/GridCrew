"""Software-only funding/database ports; never real enrollment, allowance or model proof."""

from __future__ import annotations

import copy
import json
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import httpx2 as httpx
import pytest
from gridcrew_contracts.model_budget_enrollment import (
    FUNDING_AUTHORIZATION,
    FUNDING_PROFILE,
    ModelBudgetPoolEnrollment,
    funding_enrollment_object_id,
    funding_enrollment_request_digest,
)
from sqlalchemy.engine import make_url

from scripts import m3_funding_continuity as funding
from scripts import m3_funding_database as database
from scripts.m3_application_support import canonical, private_json
from scripts.m3_executor_preparation import ExecutorPreparation
from tests.test_m3_executor_preparation import SyntheticHttp, forbidden
from tests.test_m3_executor_preparation import executor as executor
from tests.test_m3_executor_preparation import prepared as prepared


@pytest.fixture
def pack(
    executor: ExecutorPreparation, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> funding.FundingPack:
    monkeypatch.setattr(
        funding, "CANONICAL_ANCHOR", tmp_path / "canonical" / "original.source.json"
    )
    directory = tmp_path / "funding"
    funding.prepare(executor.directory / "plan.json", directory)
    return funding.load(directory / "plan.json")


@dataclass
class FundingPort(SyntheticHttp):
    snapshot: dict[str, Any] = field(default_factory=dict)
    receipt: dict[str, Any] | None = None
    posts: int = 0
    effects: int = 0
    lose_response: bool = False
    persist_response: bool = True
    change_holds: bool = False

    def __post_init__(self) -> None:
        app = self.pack.application
        url = make_url(app.infrastructure.host["GRIDCREW_MIGRATION_DATABASE_URL"])
        self.snapshot = {
            "source": database.source_identity(
                app,
                {
                    "database_name": url.database,
                    "database_oid": 16384,
                    "database_user": url.username,
                },
            ),
            "rows": {key: [] for key in database.QUERIES},
        }

    def enroll(self) -> None:
        assert self.receipt is None
        tenant, actor = (
            self.pack.references["tenant_id"],
            self.pack.references["requester_principal_id"],
        )
        self.receipt = ModelBudgetPoolEnrollment(
            tenant_id=UUID(tenant),
            created_by=UUID(actor),
            created_at=datetime(2026, 10, 22, tzinfo=UTC),
        ).model_dump(mode="json")
        identity = str(funding_enrollment_object_id(UUID(tenant)))
        rows = self.snapshot["rows"]
        rows["pools"] = [{"profile_key": FUNDING_PROFILE, "tenant_id": tenant, "created_by": actor}]
        rows["outbox"] = [
            {
                "event_id": str(uuid4()),
                "tenant_id": tenant,
                "actor_id": actor,
                "actor_type": "human",
                "event_type": "gridcrew.model_policy.manage.v1",
                "schema_version": 1,
                "producer": "gridcrew-api",
                "idempotency_key": funding.SERVER_KEY,
                "aggregate_type": "model_budget_pool",
                "aggregate_id": identity,
                "aggregate_version": 1,
                "correlation_id": "synthetic-correlation",
                "trace_id": "synthetic-trace",
                "payload": {
                    "aggregate_id": identity,
                    "aggregate_version": 1,
                    "request_digest": funding_enrollment_request_digest(UUID(tenant)),
                    "result": self.receipt,
                },
            }
        ]
        rows["audit"] = [
            {
                "id": str(uuid4()),
                "tenant_id": tenant,
                "actor_id": actor,
                "actor_type": "human",
                "action": "model_policy:manage",
                "object_type": "model_budget_pool",
                "object_id": identity,
                "before_summary": None,
                "after_summary": self.receipt,
                "reason": FUNDING_AUTHORIZATION,
                "result": "success",
                "schema_version": 1,
                "policy_versions": [str(uuid4()) + ":1"],
                "correlation_id": "synthetic-correlation",
                "trace_id": "synthetic-trace",
            }
        ]
        self.effects += 1

    async def observe(self, *args: Any, **kwargs: Any) -> dict[str, Any]:
        return copy.deepcopy(self.snapshot)

    def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == "/auth/login":
            self.session_revoked = False
        if request.url.path == funding.READ_PATH:
            self.requests.append(request)
            assert request.method == "GET"
            return (
                httpx.Response(404, json={"error": {"code": "synthetic-funding-not-enrolled"}})
                if self.receipt is None
                else httpx.Response(200, json=self.receipt)
            )
        if request.url.path == funding.WRITE_PATH:
            self.requests.append(request)
            assert request.method == "POST" and request.content == b"{}"
            assert request.headers["idempotency-key"] == funding.SERVER_KEY
            assert request.headers["x-csrf-token"] == "test-csrf-token"
            assert (
                request.headers["origin"]
                == self.pack.application.infrastructure.host["GRIDCREW_WEB_BASE_URL"]
            )
            self.posts += 1
            if self.persist_response and self.receipt is None:
                self.enroll()
            if self.change_holds:
                self.snapshot["rows"]["accounts"] = [
                    {"id": str(uuid4()), "held_amount": "1.00000000"}
                ]
            if self.lose_response:
                raise httpx.ReadTimeout("synthetic secret in transport details", request=request)
            return httpx.Response(200, json=self.receipt)
        return super().handle(request)


@pytest.fixture
def port(pack: funding.FundingPack, monkeypatch: pytest.MonkeyPatch) -> FundingPort:
    value = FundingPort(pack.intent)
    monkeypatch.setattr(database, "observe", value.observe)
    return value


async def perform(pack: funding.FundingPack, port: FundingPort, mode: str) -> dict[str, Any]:
    if mode == "inspect":
        return await funding.operate(pack, mode=mode, transport=httpx.MockTransport(port.handle))
    with funding.source_lock():
        return await funding.operate(pack, mode=mode, transport=httpx.MockTransport(port.handle))


def test_default_review_never_contacts_services_or_creates_anchor(
    pack: funding.FundingPack, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(httpx.AsyncClient, "send", forbidden)
    monkeypatch.setattr(funding, "execute", forbidden)
    monkeypatch.setattr(sys, "argv", ["funding", "--plan", str(pack.directory / "plan.json")])
    funding.main()
    assert "reviewed offline" in capsys.readouterr().out
    assert [p.name for p in pack.directory.iterdir()] == ["plan.json"]
    assert not funding.CANONICAL_ANCHOR.parent.exists()
    assert pack.plan["limits_cny"] == {"total": "500", "daily": "100", "round": "30", "task": "1"}
    assert all(
        v not in (pack.directory / "plan.json").read_text() and v not in repr(pack)
        for v in pack.intent.application.infrastructure.private.values()
    )


@pytest.mark.parametrize(
    "key,value",
    [
        ("schema_version", True),
        ("enrollment_body", {"total": 500}),
        ("profile_key", "new-profile"),
        ("limits_cny", {"total": "1000"}),
        ("canonical_source_anchor", "/unreviewed/source.json"),
        ("models_enabled", True),
        ("funding_enrollment_default_enabled", True),
        ("reset_or_second_source_supported", True),
        ("source_sha256", "0" * 64),
        ("new_funds_authorized", True),
    ],
)
def test_funding_scope_changes_are_rejected_before_io(
    pack: funding.FundingPack, key: str, value: Any
) -> None:
    path = pack.directory / "plan.json"
    data = copy.deepcopy(pack.plan)
    data[key] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError):
        funding.load(path)


async def test_missing_funding_read_does_not_enroll_or_bind_source(
    pack: funding.FundingPack, port: FundingPort
) -> None:
    result = await perform(pack, port, "inspect")
    assert result["status"] == "not_enrolled" and result["canonical_source_bound"] is False
    assert result["browser_session_revoked"] is True and not result["enrollment_api_request_sent"]
    assert port.posts == port.effects == 0 and not funding.CANONICAL_ANCHOR.parent.exists()
    assert not list(pack.directory.glob("attempt-*.json"))


async def test_explicit_funding_software_registration_preserves_accounts_and_limits(
    pack: funding.FundingPack, port: FundingPort
) -> None:
    result = await perform(pack, port, "enroll")
    assert port.posts == port.effects == 1
    assert (
        result["canonical_source_bound"] is True and result["accounts_and_holds_preserved"] is True
    )
    assert result["status"] == "original_enrollment_verified" and result["model_run_ready"] is False
    assert result["before"]["row_counts"] == dict.fromkeys(database.QUERIES, 0)
    assert result["after"]["row_counts"] == {
        "pools": 1,
        "accounts": 0,
        "reservations": 0,
        "bindings": 0,
        "outbox": 1,
        "audit": 1,
    }
    assert private_json(funding.CANONICAL_ANCHOR)["source"] == port.snapshot["source"]
    assert funding.CANONICAL_ANCHOR.stat().st_mode & 0o777 == 0o600
    assert all(
        value not in json.dumps(result)
        for value in (
            *pack.intent.application.infrastructure.private.values(),
            "test-session-cookie",
            "test-csrf-token",
        )
    )
    assert not any(r.url.path.startswith("/admin/") for r in port.requests)


async def test_existing_history_is_read_without_post_or_reset(
    pack: funding.FundingPack, port: FundingPort
) -> None:
    port.enroll()
    port.snapshot["rows"]["accounts"] = [
        {
            "kind": "total",
            "limit_amount": "500.00000000",
            "held_amount": "2.00000000",
            "settled_amount": "3.00000000",
        }
    ]
    port.snapshot["rows"]["reservations"] = [
        {"id": str(uuid4()), "state": "pending", "amount": "1.00000000"}
    ]
    original = copy.deepcopy(port.snapshot)
    observed = await perform(pack, port, "inspect")
    assert not observed["canonical_source_bound"] and not funding.CANONICAL_ANCHOR.parent.exists()
    first = await perform(pack, port, "enroll")
    recovered = await perform(pack, port, "recover")
    assert first["original_receipt"] == recovered["original_receipt"] == port.receipt
    assert port.posts == 0 and canonical(port.snapshot) == canonical(original)


@pytest.mark.parametrize("persist", [True, False])
async def test_unknown_send_retains_anchor_and_recovers_same_server_operation(
    pack: funding.FundingPack, port: FundingPort, persist: bool
) -> None:
    port.lose_response = True
    port.persist_response = persist
    with pytest.raises(database.FundingStopped, match="outcome_unknown"):
        await perform(pack, port, "enroll")
    assert funding.CANONICAL_ANCHOR.exists()
    marker = next(pack.directory.glob("attempt-*.json")).read_bytes()
    port.lose_response, port.persist_response = False, True
    if not persist:
        with pytest.raises(database.FundingStopped, match="explicit_original_funding_recovery"):
            await perform(pack, port, "enroll")
    result = await perform(pack, port, "recover")
    assert result["status"] == "original_enrollment_verified" and port.effects == 1
    assert port.posts == (1 if persist else 2)
    assert marker in [p.read_bytes() for p in pack.directory.glob("attempt-*.json")]
    sent = [r for r in port.requests if r.url.path == funding.WRITE_PATH]
    assert all(
        r.content == b"{}" and r.headers["idempotency-key"] == funding.SERVER_KEY for r in sent
    )


@pytest.mark.parametrize(
    "mutation",
    [
        "source",
        "foreign_tenant",
        "orphan_account",
        "missing_outbox",
        "extra_audit",
        "wrong_digest",
        "wrong_actor",
        "wrong_limits",
    ],
)
async def test_source_or_history_conflict_never_mints_a_replacement(
    pack: funding.FundingPack, port: FundingPort, mutation: str
) -> None:
    if mutation == "source":
        await perform(pack, port, "enroll")
        port.snapshot["source"]["database"]["database_oid"] += 1
    elif mutation == "orphan_account":
        port.snapshot["rows"]["accounts"] = [{"kind": "total"}]
    else:
        port.enroll()
        if mutation == "foreign_tenant":
            port.snapshot["rows"]["pools"][0]["tenant_id"] = str(uuid4())
        elif mutation == "missing_outbox":
            port.snapshot["rows"]["outbox"] = []
        elif mutation == "extra_audit":
            port.snapshot["rows"]["audit"] *= 2
        elif mutation == "wrong_digest":
            port.snapshot["rows"]["outbox"][0]["payload"]["request_digest"] = "0" * 64
        elif mutation == "wrong_actor":
            port.snapshot["rows"]["audit"][0]["actor_id"] = str(uuid4())
        elif mutation == "wrong_limits":
            assert port.receipt is not None
            port.receipt["limits"]["total"] = 1000
    posts = port.posts
    with pytest.raises(ValueError):
        await perform(pack, port, "enroll")
    assert port.posts == posts


async def test_new_source_after_send_stops_without_resetting_real_facts(
    pack: funding.FundingPack, port: FundingPort
) -> None:
    port.change_holds = True
    with pytest.raises(database.FundingStopped, match="accounts_or_holds_changed"):
        await perform(pack, port, "enroll")
    assert port.posts == port.effects == 1 and port.snapshot["rows"]["accounts"]
    assert len(list(pack.directory.glob("attempt-*.json"))) == 1


def test_source_lock_and_symlink_protection(pack: funding.FundingPack, tmp_path: Path) -> None:
    with (
        funding.source_lock(),
        pytest.raises(database.FundingStopped, match="already_active"),
        funding.source_lock(),
    ):
        pass
    target = tmp_path / "unrelated.json"
    target.write_text("{}")
    target.chmod(0o600)
    funding.CANONICAL_ANCHOR.symlink_to(target)
    with pytest.raises(ValueError, match="symlink"):
        funding.source_anchor(pack, {"source": {}}, create=True)
    assert target.read_text() == "{}"


async def test_changed_source_code_stops_before_anchor_and_post(
    pack: funding.FundingPack, port: FundingPort, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(funding, "load", forbidden)
    with pytest.raises(AssertionError):
        await perform(pack, port, "enroll")
    assert port.posts == 0 and not funding.CANONICAL_ANCHOR.exists()


def test_wrapper_failure_preserves_safe_original_receipt(
    pack: funding.FundingPack, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **kwargs: Any) -> Any:
        raise RuntimeError("synthetic secret never archived")

    monkeypatch.setattr(funding, "observe_infrastructure", fail)
    with pytest.raises(RuntimeError):
        funding.execute(pack, mode="inspect")
    path = next(pack.directory.glob("execution-*.json"))
    assert "synthetic secret" not in path.read_text()
    value = private_json(path)
    assert value["status"] == "failed" and value["model_calls"] == 0
    assert not funding.CANONICAL_ANCHOR.parent.exists()


@pytest.mark.parametrize(
    "field,value",
    [
        ("database_name", "different"),
        ("database_user", "different"),
        ("database_oid", 0),
        ("database_oid", True),
    ],
)
def test_actual_database_identity_must_match_original(
    pack: funding.FundingPack, field: str, value: Any
) -> None:
    url = make_url(pack.intent.application.infrastructure.host["GRIDCREW_MIGRATION_DATABASE_URL"])
    data: dict[str, Any] = {
        "database_name": url.database,
        "database_user": url.username,
        "database_oid": 16384,
    }
    data[field] = value
    with pytest.raises(database.FundingStopped, match="database_identity_changed"):
        database.source_identity(pack.intent.application, data)


@dataclass
class ReadOnlyDatabasePort:
    app: Any
    read_only: str = "on"
    stale_schema: bool = False
    overflow: bool = False
    disposed: bool = False
    queries: list[str] = field(default_factory=list)
    options: dict[str, Any] = field(default_factory=dict)

    async def __aenter__(self) -> ReadOnlyDatabasePort:
        return self

    async def __aexit__(self, *args: Any) -> None:
        pass

    def connect(self) -> ReadOnlyDatabasePort:
        return self

    def begin(self) -> ReadOnlyDatabasePort:
        return self

    async def dispose(self) -> None:
        self.disposed = True

    async def scalar(self, query: Any) -> str:
        assert str(query) == "SHOW transaction_read_only"
        self.queries.append(str(query))
        return self.read_only

    async def execute(self, query: Any) -> ReadResult:
        sql = str(query)
        self.queries.append(sql)
        if sql == "SELECT version_num FROM alembic_version":
            return ReadResult(
                ["stale" if self.stale_schema else self.app.plan["application_migration_head"]]
            )
        if sql.startswith("SELECT current_database()"):
            url = make_url(self.app.infrastructure.host["GRIDCREW_MIGRATION_DATABASE_URL"])
            return ReadResult(
                [
                    {
                        "database_name": url.database,
                        "database_oid": 16384,
                        "database_user": url.username,
                    }
                ]
            )
        assert sql.endswith(" LIMIT " + str(database.MAX_ROWS + 1))
        assert any(sql.startswith(value) for value in database.QUERIES.values())
        return ReadResult([{}] * (database.MAX_ROWS + 1) if self.overflow else [])

    def create(self, *args: Any, **kwargs: Any) -> ReadOnlyDatabasePort:
        self.options = kwargs
        return self


@dataclass
class ReadResult:
    rows: list[Any]

    def scalars(self) -> ReadResult:
        return self

    def mappings(self) -> ReadResult:
        return self

    def all(self) -> list[Any]:
        return self.rows

    def one(self) -> Any:
        assert len(self.rows) == 1
        return self.rows[0]


@pytest.mark.parametrize("fault", ["none", "writable", "stale_schema", "overflow"])
async def test_database_adapter_enforces_transaction_schema_bound_and_cleanup(
    pack: funding.FundingPack, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    port = ReadOnlyDatabasePort(
        pack.intent.application,
        read_only="off" if fault == "writable" else "on",
        stale_schema=fault == "stale_schema",
        overflow=fault == "overflow",
    )
    monkeypatch.setattr(database, "create_async_engine", port.create)
    if fault == "none":
        snapshot = await database.observe(pack.intent.application)
        assert snapshot["rows"] == {name: [] for name in database.QUERIES}
        assert len(port.queries) == 9
    else:
        with pytest.raises(database.FundingStopped):
            await database.observe(pack.intent.application)
    assert port.options["isolation_level"] == "REPEATABLE READ"
    assert port.options["connect_args"] == {
        "server_settings": {"default_transaction_read_only": "on"}
    }
    assert all(query.startswith(("SELECT ", "SHOW ")) for query in port.queries)
    assert port.disposed


@pytest.mark.parametrize("count", [10060, 16432 + 720, database.MAX_ROWS])
async def test_funding_read_preserves_every_historical_binding_without_truncation(
    pack: funding.FundingPack, monkeypatch: pytest.MonkeyPatch, count: int
) -> None:
    class HistoryPort(ReadOnlyDatabasePort):
        async def execute(self, query: Any) -> ReadResult:
            result = await super().execute(query)
            if str(query).startswith(database.QUERIES["bindings"]):
                return ReadResult([{"preserved_binding_position": i} for i in range(count)])
            return result

    port = HistoryPort(pack.intent.application)
    monkeypatch.setattr(database, "create_async_engine", port.create)
    snapshot = await database.observe(pack.intent.application)
    assert snapshot["rows"]["bindings"] == [{"preserved_binding_position": i} for i in range(count)]
    assert port.disposed
