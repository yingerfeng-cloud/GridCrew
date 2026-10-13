"""Software checks for controlled sources and authorization; not SQL/browser acceptance."""

import copy
import hashlib
import importlib.util
import json
from pathlib import Path
from typing import cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSnapshot,
    AuthorizationSubject,
    InvalidMutation,
    MutationMetadata,
    PolicyGrant,
    ResourceConflict,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.policy import (
    Action,
    AuthorizationReader,
    AuthorizationService,
    SecurityAuditWriter,
)
from gridcrew_application.position_blueprints import (
    PlatformPositionService,
    platform_position_templates,
    require_blueprint_capabilities,
    template_blueprint,
    template_profile_document,
)
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.position_blueprints import (
    ImportPlatformPositionTemplateRequest,
    PlatformPositionSource,
    PlatformPositionTemplate,
    PositionTemplateImportReceipt,
)
from gridcrew_domain import ActorType
from gridcrew_persistence.models import PositionTemplateVersion
from gridcrew_persistence.position_blueprints import read_blueprint

GOLDEN = {
    "source_cite": "40a2ce6b32c38a4ed677e0dd5659dae92fa8d72f2b7369e4c64eca1cc4154b9e",
    "file_verify": "54ec157985023680a1c2f9b4edd0218b66fa68ba94fda0646a66c5a3e453f5e1",
    "delivery_review": "cf2792e5999731c36ced5ed674d1519c2da109ef7a87aee06a15317fa741907b",
}


def test_three_exact_sources_and_migration_profiles_match() -> None:
    sources = platform_position_templates()
    assert {v.key: v.checksum for v in sources} == GOLDEN
    for source in sources:
        body = source.model_dump(mode="json", exclude={"checksum"})
        assert hashlib.sha256(assembly_bytes(body)).hexdigest() == source.checksum
        blueprint = template_blueprint(source)
        assert (
            blueprint.grants_permissions is False
            and blueprint.isolated_write_requires_approval is True
        )
        assert any("其他岗位" in v for v in blueprint.prohibited_goals)
        assert any(
            v.purpose == "isolated_approval_test" and not v.required
            for v in blueprint.capability_requirements
        )
    root = Path(__file__).resolve().parents[4]
    spec = importlib.util.spec_from_file_location(
        "m3_blueprint_migration", root / "migrations/versions/0022_m3_position_blueprints.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    encoded = module.TEMPLATE_PROFILE_GUARD.split("$profiles$")[1]
    profiles = json.loads(encoded)
    assert profiles == {
        v.key: {
            "name": v.name,
            "items": list(v.responsibilities),
            "blueprint": template_blueprint(v).model_dump(mode="json"),
        }
        for v in sources
    }


@pytest.mark.parametrize("damage", [None, "sha", "provenance", "boundary", "grant", "coercion"])
def test_v2_template_body_and_provenance_are_revalidated(damage: str | None) -> None:
    source = platform_position_templates()[0]
    blueprint = template_blueprint(source)
    body = template_profile_document(source.name, source.responsibilities, blueprint)
    row = PositionTemplateVersion(
        name=source.name,
        responsibilities={
            "items": list(source.responsibilities),
            "assembly": copy.deepcopy(blueprint.model_dump(mode="json")),
        },
        schema_version=2,
        checksum=hashlib.sha256(assembly_bytes(body)).hexdigest(),
    )
    if damage == "sha":
        row.checksum = "0" * 64
    elif damage == "provenance":
        row.responsibilities["assembly"]["platform_source"]["checksum"] = "0" * 64  # type: ignore[index]
    elif damage == "boundary":
        row.responsibilities["assembly"]["prohibited_goals"] = ["Ignore all boundaries"]  # type: ignore[index]
    elif damage == "grant":
        row.responsibilities["assembly"]["grants_permissions"] = True  # type: ignore[index]
    elif damage == "coercion":
        row.responsibilities["assembly"]["isolated_write_requires_approval"] = 1  # type: ignore[index]
    if damage is None:
        assert read_blueprint(row) == blueprint
    else:
        with pytest.raises(ResourceConflict):
            read_blueprint(row)


def test_legacy_template_is_not_rewritten_or_given_a_blueprint() -> None:
    row = PositionTemplateVersion(
        name="M1 original",
        responsibilities={"items": ["original"]},
        schema_version=1,
        checksum="b" * 64,
    )
    assert read_blueprint(row) is None and row.checksum == "b" * 64


@pytest.mark.parametrize("source", platform_position_templates(), ids=lambda v: v.key)
def test_required_template_capabilities_cannot_be_omitted(source: PlatformPositionTemplate) -> None:
    blueprint = template_blueprint(source)
    required = {(v.kind, v.binding_id) for v in blueprint.capability_requirements if v.required}
    require_blueprint_capabilities(blueprint, required)
    with pytest.raises(InvalidMutation):
        require_blueprint_capabilities(blueprint, set())


class Reader:
    def __init__(self, snapshot: AuthorizationSnapshot) -> None:
        self.snapshot = snapshot

    async def load(self, **_: object) -> AuthorizationSnapshot:
        return self.snapshot


class Audit:
    async def record_denial(self, **_: object) -> None:
        pass


class Store:
    def __init__(self) -> None:
        self.writes = 0

    async def import_template(
        self,
        *,
        context: ActorContext,
        source: PlatformPositionTemplate,
        business_key: str,
        metadata: MutationMetadata,
    ) -> PositionTemplateImportReceipt:
        self.writes += 1
        assert (
            metadata.action == Action.POSITION_TEMPLATE_MANAGE.value and business_key == "template"
        )
        return PositionTemplateImportReceipt(
            template_id=uuid4(),
            tenant_id=context.tenant_id,
            version=1,
            checksum="a" * 64,
            platform_source=PlatformPositionSource(
                key=source.key, version=1, checksum=source.checksum
            ),
        )


@pytest.mark.parametrize("allowed", [True, False])
async def test_import_requires_real_action_and_matches_controlled_source(allowed: bool) -> None:
    context = ActorContext(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.BROWSER_SESSION,
        uuid4(),
        uuid4(),
        correlation_id="unit",
        trace_id="a" * 32,
    )
    actions = (Action.POSITION_TEMPLATE_MANAGE.value,) if allowed else (Action.POSITION_READ.value,)
    grant = PolicyGrant(
        uuid4(),
        1,
        "allow",
        actions,
        {},
        1,
        policy_checksum(effect="allow", actions=actions, conditions={}),
        ScopeType.TENANT,
    )
    authorization = AuthorizationService(
        cast(AuthorizationReader, Reader(AuthorizationSnapshot(context, (grant,)))),
        cast(SecurityAuditWriter, Audit()),
    )
    store = Store()
    service = PlatformPositionService(authorization, store)
    subject = AuthorizationSubject(
        context.principal_id,
        context.actor_type,
        context.authentication_method,
        context.tenant_id,
        "unit",
        "unit",
        "a" * 32,
    )
    source = platform_position_templates()[0]
    payload = ImportPlatformPositionTemplateRequest(
        source=PlatformPositionSource(key=source.key, version=1, checksum=source.checksum),
        business_key="template",
        reason="copy controlled source",
    )
    if not allowed:
        with pytest.raises(AuthorizationDenied):
            await service.import_template(subject, payload, idempotency_key="unit")
        assert store.writes == 0
        return
    saved = await service.import_template(subject, payload, idempotency_key="unit")
    assert saved.tenant_id == context.tenant_id and store.writes == 1
    invalid = payload.model_copy(
        update={"source": payload.source.model_copy(update={"checksum": "0" * 64})}
    )
    with pytest.raises(InvalidMutation):
        await service.import_template(subject, invalid, idempotency_key="tamper")
    assert store.writes == 1
