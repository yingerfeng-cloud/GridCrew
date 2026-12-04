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
    match_platform_position_template,
    platform_position_templates,
    require_blueprint_capabilities,
    supported_platform_position_templates,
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
from pydantic import ValidationError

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


@pytest.mark.parametrize(
    "damage", [None, "sha", "provenance", "source_version", "boundary", "grant", "coercion"]
)
@pytest.mark.parametrize("source_version", [1, 2, 3])
def test_v2_template_body_and_provenance_are_revalidated(
    damage: str | None, source_version: int
) -> None:
    source = platform_position_templates(version=source_version)[0]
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
    elif damage == "source_version":
        row.responsibilities["assembly"]["platform_source"]["version"] = 3 - source_version  # type: ignore[index]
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


@pytest.mark.parametrize(
    "source", supported_platform_position_templates(), ids=lambda v: f"{v.key}-v{v.version}"
)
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
                key=source.key, version=source.version, checksum=source.checksum
            ),
        )


@pytest.mark.parametrize("allowed", [True, False])
@pytest.mark.parametrize("source_version", [1, 2, 3])
async def test_import_requires_real_action_and_matches_controlled_source(
    allowed: bool, source_version: int
) -> None:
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
    source = platform_position_templates(version=source_version)[0]
    payload = ImportPlatformPositionTemplateRequest(
        source=PlatformPositionSource(
            key=source.key, version=source.version, checksum=source.checksum
        ),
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
    assert saved.platform_source == payload.source
    invalid = payload.model_copy(
        update={"source": payload.source.model_copy(update={"checksum": "0" * 64})}
    )
    with pytest.raises(InvalidMutation):
        await service.import_template(subject, invalid, idempotency_key="tamper")
    wrong_version = payload.model_copy(
        update={"source": payload.source.model_copy(update={"version": 3 - source_version})}
    )
    with pytest.raises(InvalidMutation):
        await service.import_template(subject, wrong_version, idempotency_key="mismatched-version")
    assert store.writes == 1


def test_planning_v2_preserves_core_boundaries_and_adds_no_required_capability() -> None:
    from gridcrew_contracts.document_facts import DOCUMENT_FACT_SKILL_BINDING

    old, current = platform_position_templates(), platform_position_templates(version=2)
    assert supported_platform_position_templates() == (
        *old,
        *current,
        *platform_position_templates(version=3),
        *platform_position_templates(version=4),
        *platform_position_templates(version=5),
        *platform_position_templates(version=6),
    )
    for previous, source in zip(old, current, strict=True):
        assert source.key == previous.key and source.name == previous.name
        assert source.responsibilities[:2] == previous.responsibilities[:2]
        assert source.escalation_rules == previous.escalation_rules
        assert len(source.responsibilities) == len(previous.responsibilities)
        assert "已核验文档" in source.responsibilities[2]
        assert "request_approval" in source.responsibilities[2]
        assert "批准后才写入" in source.responsibilities[2]
        changes = [
            (before, after)
            for before, after in zip(
                previous.prohibited_goals, source.prohibited_goals, strict=True
            )
            if before != after
        ]
        assert len(changes) == 1 and "实际执行" in changes[0][1]
        assert "不授权写入" in changes[0][1] and "合规待审提案" in changes[0][1]
        assert tuple(r for r in source.capability_requirements if r.required) == tuple(
            r for r in previous.capability_requirements if r.required
        )
        additions = set(source.capability_requirements) - set(previous.capability_requirements)
        assert len(additions) == 1
        fact = additions.pop()
        assert (fact.kind, fact.binding_id, fact.purpose, fact.required) == (
            "skill",
            DOCUMENT_FACT_SKILL_BINDING,
            "normal",
            False,
        )
        blueprint = template_blueprint(source)
        assert blueprint.maximum_normal_autonomy == 2
        assert blueprint.isolated_write_requires_approval is True
        assert blueprint.grants_permissions is False


@pytest.mark.parametrize("source", supported_platform_position_templates())
def test_role_match_requires_one_exact_versioned_body(source: PlatformPositionTemplate) -> None:
    assert (
        match_platform_position_template(
            source.responsibilities, source.prohibited_goals, source.escalation_rules
        )
        == source
    )
    assert (
        match_platform_position_template(
            source.responsibilities,
            (*source.prohibited_goals, "unauthorized boundary"),
            source.escalation_rules,
        )
        is None
    )
    other = next(
        item
        for item in platform_position_templates(version=2 if source.version == 1 else 1)
        if item.key == source.key
    )
    assert (
        match_platform_position_template(
            source.responsibilities, other.prohibited_goals, source.escalation_rules
        )
        is None
    )


@pytest.mark.parametrize("version", [True, False, 1.0, "1", 0, 7])
def test_uncompiled_or_coerced_platform_versions_are_rejected(version: object) -> None:
    source = platform_position_templates()[0]
    with pytest.raises(ValidationError):
        PlatformPositionSource.model_validate(
            {"key": source.key, "version": version, "checksum": source.checksum}
        )
    with pytest.raises(ValidationError):
        PlatformPositionTemplate.model_validate(
            {**source.model_dump(mode="json"), "version": version}
        )
    with pytest.raises(ValueError):
        platform_position_templates(version=cast(int, version))


def test_v3_templates_require_exact_new_file_binding_and_preserve_historical_v2_pins() -> None:
    from gridcrew_contracts.file_inspection_v2 import FILE_SKILL_BINDING_V2

    old = platform_position_templates(version=2)
    current = platform_position_templates(version=3)
    for previous, source in zip(old, current, strict=True):
        assert source.responsibilities[:-1] == previous.responsibilities
        assert source.prohibited_goals == previous.prohibited_goals
        assert source.escalation_rules == previous.escalation_rules
        assert "真实文件结构" in source.responsibilities[-1]
        assert source.checksum != previous.checksum
        blueprint = template_blueprint(source)
        required = {(r.kind, r.binding_id) for r in source.capability_requirements if r.required}
        assert ("skill", FILE_SKILL_BINDING_V2) in required
        require_blueprint_capabilities(blueprint, required)
        legacy = (required - {("skill", FILE_SKILL_BINDING_V2)}) | {
            ("skill", "gridcrew.m3.file.verify.skill.v1")
        }
        with pytest.raises(InvalidMutation):
            require_blueprint_capabilities(blueprint, legacy)
        assert blueprint.grants_permissions is False
        assert blueprint.maximum_normal_autonomy == 2
        assert blueprint.isolated_write_requires_approval is True
