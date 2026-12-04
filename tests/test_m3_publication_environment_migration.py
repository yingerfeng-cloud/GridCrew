"""Offline 0068 graph/contract checks; not PostgreSQL or publication execution proof."""

import io
import shutil
from importlib import import_module
from pathlib import Path
from typing import cast
from uuid import UUID

import pytest
from alembic import command
from alembic.config import Config
from gridcrew_contracts.connector_environments import (
    ProtectedConnectorTarget,
    ProtectedPublicationTarget,
    connector_profile_matches,
)
from gridcrew_contracts.document_publications import (
    PUBLICATION_CONNECTOR_BINDING,
    PUBLICATION_PROFILE,
)
from pydantic import ValidationError

ROOT = Path(__file__).resolve().parents[1]
MIGRATION = import_module("migrations.versions.0068_m3_publication_environment")
ORIGINAL = import_module("migrations.versions.0021_m3_environment_snapshot")


def test_original_body_is_taken_from_the_authoritative_upgrade_literal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[str] = []
    monkeypatch.setattr(ORIGINAL, "_execute", captured.append)
    ORIGINAL.upgrade()
    assert len(captured) == 1
    original = captured[0].split("CREATE FUNCTION " + MIGRATION.FUNCTION + "(", 1)[1]
    assert MIGRATION.original_body() == original.split("AS $$", 1)[1].split("$$;", 1)[0]
    assert MIGRATION.down_revision == "0067_m3_runtime_input_bindings"


def test_exact_pair_replacement_is_reversible_and_preserves_all_other_guards() -> None:
    before, after = MIGRATION.original_body(), MIGRATION.updated_body()
    assert before.count(MIGRATION.OLD_PAIR) == after.count(MIGRATION.NEW_PAIR) == 1
    assert (
        after.replace(MIGRATION.NEW_PAIR, MIGRATION.OLD_PAIR).replace(
            MIGRATION.NEW_TIMEOUT, MIGRATION.OLD_TIMEOUT
        )
    ) == before
    assert before.count(MIGRATION.OLD_TIMEOUT) == after.count(MIGRATION.NEW_TIMEOUT) == 1
    assert MIGRATION.OLD_PAIR not in after
    for guard in (
        "OR target->>'binding_id' IS DISTINCT FROM dep->>'binding_id'",
        "OR (require_active AND c.status IS DISTINCT FROM 'active')",
        "OR r.snapshot->'definition'->'dependencies' IS DISTINCT FROM jsonb_build_array(dep)",
        "OR target->'endpoint_allowlist' IS DISTINCT FROM r.endpoint_allowlist",
        "OR jsonb_array_length(r.endpoint_allowlist)<>1 OR port NOT BETWEEN 1024 AND 65535",
        "OR (r.credential_ref IS NOT NULL AND",
        "OR r.checksum IS DISTINCT FROM",
        "OR c.checksum IS DISTINCT FROM",
    ):
        assert before.count(guard) == after.count(guard) == 1
    assert "IF origin !~ '^http://127[.]0[.]0[.]1:[0-9]{4,5}$' THEN" in after
    assert after.count("'env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN'") == 3
    assert "target_org IS NULL OR target_org IS DISTINCT FROM parent_org" in after
    assert "jsonb_typeof(target->'request_timeout_seconds')" in MIGRATION.NEW_TIMEOUT
    assert "IS DISTINCT FROM 'number' THEN true" in MIGRATION.NEW_TIMEOUT
    assert "WHEN target->>'request_timeout_seconds' ~ '^[0-9]+$' THEN" in MIGRATION.NEW_TIMEOUT
    assert "::numeric NOT BETWEEN 1 AND 30" in MIGRATION.NEW_TIMEOUT
    assert "ELSE NOT (target->>'request_timeout_seconds')::integer BETWEEN 1 AND 60 END)" in (
        MIGRATION.NEW_TIMEOUT
    )
    assert MIGRATION.NEW_TIMEOUT.index("WHEN target->>'request_timeout_seconds' ~") < (
        MIGRATION.NEW_TIMEOUT.index("::numeric")
    )
    assert MIGRATION.NEW_TIMEOUT.count("::integer") == 1
    assert "ELSE false END)" in MIGRATION.NEW_PAIR


def test_unexpected_original_pair_fails_closed(monkeypatch: pytest.MonkeyPatch) -> None:
    source = MIGRATION._historical_ddl()
    monkeypatch.setattr(
        MIGRATION, "_historical_ddl", lambda: source.replace(MIGRATION.OLD_PAIR, "changed")
    )
    with pytest.raises(ValueError, match="Unexpected original environment protocol pair"):
        MIGRATION.updated_body()


@pytest.mark.parametrize(
    ("profile", "binding", "accepted"),
    [
        (MIGRATION.READ_PROFILE, MIGRATION.READ_BINDING, True),
        (MIGRATION.PUBLICATION_PROFILE, MIGRATION.PUBLICATION_BINDING, True),
        (MIGRATION.READ_PROFILE, MIGRATION.PUBLICATION_BINDING, False),
        (MIGRATION.PUBLICATION_PROFILE, MIGRATION.READ_BINDING, False),
        (MIGRATION.READ_PROFILE, None, False),
        (None, MIGRATION.READ_BINDING, False),
        (None, None, False),
    ],
)
def test_exact_protocol_pairs_agree_with_existing_contract_and_are_null_safe(
    profile: str | None, binding: str | None, accepted: bool
) -> None:
    assert MIGRATION.PUBLICATION_PROFILE == PUBLICATION_PROFILE
    assert MIGRATION.PUBLICATION_BINDING == PUBLICATION_CONNECTOR_BINDING
    assert connector_profile_matches(cast(str, profile), binding) is accepted
    assert MIGRATION.NEW_PAIR.count("IS NOT DISTINCT FROM") == 4
    for value in (
        MIGRATION.READ_PROFILE,
        MIGRATION.READ_BINDING,
        PUBLICATION_PROFILE,
        PUBLICATION_CONNECTOR_BINDING,
    ):
        assert value in MIGRATION.NEW_PAIR


def target(*, publication: bool, timeout: object = 30) -> dict[str, object]:
    return {
        "target_key": "publication.target.v1" if publication else "documents.target.v1",
        "scope": {
            "tenant_id": str(UUID(int=1)),
            "organization_id": str(UUID(int=2)),
            "workspace_id": str(UUID(int=3)),
        },
        "protocol_profile": MIGRATION.PUBLICATION_PROFILE
        if publication
        else MIGRATION.READ_PROFILE,
        "binding_id": MIGRATION.PUBLICATION_BINDING if publication else MIGRATION.READ_BINDING,
        "endpoint_allowlist": ["http://127.0.0.1:18329"],
        "credential_ref": "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        "request_timeout_seconds": timeout,
    }


@pytest.mark.parametrize("timeout", [1, 30])
def test_existing_publication_contract_accepts_the_bounded_integer_endpoints(timeout: int) -> None:
    assert (
        ProtectedPublicationTarget.model_validate(
            target(publication=True, timeout=timeout)
        ).request_timeout_seconds
        == timeout
    )


@pytest.mark.parametrize("timeout", [0, 31, 60, None, "1", "10", 1.0, 1.5, True])
def test_existing_publication_contract_rejects_outside_or_non_integer_timeouts(
    timeout: object,
) -> None:
    with pytest.raises(ValidationError):
        ProtectedPublicationTarget.model_validate(target(publication=True, timeout=timeout))


@pytest.mark.parametrize("field", ["organization", "credential"])
def test_publication_requires_concrete_organization_and_fixed_credential_but_read_keeps_none(
    field: str,
) -> None:
    publication = target(publication=True)
    read = target(publication=False, timeout=60)
    if field == "organization":
        publication["scope"] = {"tenant_id": str(UUID(int=1))}
        read["scope"] = publication["scope"]
    else:
        publication["credential_ref"] = read["credential_ref"] = None
    with pytest.raises(ValidationError):
        ProtectedPublicationTarget.model_validate(publication)
    ProtectedConnectorTarget.model_validate(read)


@pytest.mark.parametrize("downgrade", [False, True])
def test_whole_four_argument_function_replacement_and_guard_order(
    monkeypatch: pytest.MonkeyPatch, downgrade: bool
) -> None:
    commands: list[str] = []
    monkeypatch.setattr(MIGRATION, "_execute", commands.append)
    if downgrade:
        MIGRATION.downgrade()
        assert commands.pop(0) == MIGRATION.DOWNGRADE_GUARD
    else:
        MIGRATION.upgrade()
    before, after = MIGRATION.original_body(), MIGRATION.updated_body()
    if downgrade:
        before, after = after, before
    assert commands == [MIGRATION.replacement_sql(before, after)]
    sql = commands[0]
    assert "pg_get_functiondef(p.oid),p.prosrc" in sql
    assert "original IS DISTINCT FROM $before$" in sql
    assert "'public.gridcrew_check_environment_snapshot(uuid,uuid,integer,boolean)'" in sql
    assert "EXECUTE replace(definition," in sql
    for mutation in ("DROP FUNCTION", "ALTER FUNCTION", "CREATE TRIGGER", "DISABLE TRIGGER"):
        assert mutation not in sql


def test_downgrade_refuses_any_stored_publication_profile_or_binding_half() -> None:
    guard = MIGRATION.DOWNGRADE_GUARD
    assert "SELECT 1 FROM public.connector_environment_bindings history" in guard
    assert '$.**.protocol_profile ? (@ == "' + PUBLICATION_PROFILE + '")' in guard
    assert '$.**.binding_id ? (@ == "' + PUBLICATION_CONNECTOR_BINDING + '")' in guard
    assert "USING ERRCODE='23514'" in guard


def test_standalone_publication_connector_history_is_outside_this_downgrade_scope() -> None:
    # A standalone publication connector was already legal before 0068. Only
    # environment snapshots depend on this migration's additional protocol gate.
    assert "connector_versions" not in MIGRATION.DOWNGRADE_GUARD
    assert "UNION" not in MIGRATION.DOWNGRADE_GUARD
    assert MIGRATION.DOWNGRADE_GUARD.count("FROM public.") == 1


@pytest.mark.parametrize("downgrade", [False, True])
def test_real_alembic_offline_sql_has_only_expected_mutation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, downgrade: bool
) -> None:
    monkeypatch.setenv(
        "GRIDCREW_DATABASE_URL", "postgresql+asyncpg://unused:unused@127.0.0.1:1/unused"
    )
    workspace = tmp_path / "migrations"
    workspace.mkdir()
    shutil.copyfile(ROOT / "migrations/env.py", workspace / "env.py")
    shutil.copytree(ROOT / "migrations/versions", workspace / "versions")
    output = io.StringIO()
    config = Config(str(ROOT / "migrations/alembic.ini"))
    config.set_main_option("script_location", str(workspace))
    config.output_buffer = output
    version_range = (
        MIGRATION.revision + ":" + MIGRATION.down_revision
        if downgrade
        else MIGRATION.down_revision + ":" + MIGRATION.revision
    )
    (command.downgrade if downgrade else command.upgrade)(config, version_range, sql=True)
    sql = output.getvalue()
    (tmp_path / ("downgrade.sql" if downgrade else "upgrade.sql")).write_text(sql)
    assert sql.count("DO $migration$") == 1
    assert MIGRATION.SIGNATURE in sql
    assert "CREATE TABLE" not in sql and "DROP TABLE" not in sql
    assert "gridcrew_model" not in sql
    if downgrade:
        assert sql.index("publication environment snapshot history prevents downgrade") < (
            sql.index("DO $migration$")
        )
    else:
        assert MIGRATION.DOWNGRADE_GUARD not in sql
