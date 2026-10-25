"""Real output graph reader/typed recomposition with explicit persisted SQL/storage doubles."""

import hashlib
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation, policy_checksum
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.platform_skills import (
    DocumentCitationInput,
    FileInspectionInput,
    FileVerificationOutput,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_attempt_models import SkillAttempt, ToolCallAttempt
from gridcrew_persistence.capability_models import SkillRun, ToolCall
from gridcrew_persistence.capability_result_models import SkillRunResult
from gridcrew_persistence.models import ArtifactEvidenceLink
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_capability_calls import ACTIONS
from tests.fixtures.m3_capability_outputs import OutputFixture, output_fixture
from tests.fixtures.m3_delivery import delivery_fixture


async def test_local_output_reader_preserves_policies_catalog_and_publication_ports(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    d = await delivery_fixture(monkeypatch)
    outputs = d.f.outputs
    reader = outputs._delivery
    assert reader is not None
    async with AsyncSession() as session, session.begin():
        local_reader = reader.with_session(session)
        local = outputs.with_delivery(local_reader)
        assert local is not outputs and local._delivery is local_reader
        for name in (
            "_sessions",
            "_registrations",
            "_registry",
            "_policies",
            "_artifacts",
            "_environments",
            "_publications",
        ):
            assert getattr(local, name) is getattr(outputs, name)
        assert local._contracts == outputs._contracts and local._contracts is not outputs._contracts
    assert outputs._delivery is reader and reader._decisions._bound_session is None


@pytest.mark.parametrize("document", [False, True])
async def test_complete_stored_graph_and_bytes_supply_typed_predecessor_output(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    f = await output_fixture(monkeypatch, document=document)
    result = await f.reader.read(f.f.f.request)
    assert result == {"first": f.expected}
    checked = await f.f.checks.check(f.f.f.request)
    assert isinstance(
        checked.parameters, DocumentCitationInput if document else FileInspectionInput
    )
    assert checked.parameters == f.parameters


def reseal_output(f: OutputFixture, row: Any, raw: bytes) -> None:
    """Explicit corrupt-history double: update every digest so semantic checks must decide."""
    sha = hashlib.sha256(raw).hexdigest()
    artifact, version, downloaded = f.outputs[row.output_artifact_id]
    f.outputs[artifact.id] = (
        artifact,
        replace(version, checksum=sha, size_bytes=len(raw)),
        replace(downloaded, content=raw, checksum=sha, size_bytes=len(raw)),
    )
    doc = CapabilityResultDocument.model_validate(row.body)
    doc = doc.model_copy(update={"output": doc.output.model_copy(update={"checksum": sha})})
    row.body = doc.model_dump(mode="json")
    row.checksum = payload_checksum(row.body)
    row.output_checksum = sha
    f.evidence[row.evidence_id] = replace(
        f.evidence[row.evidence_id], checksum=row.checksum, verification_details=row.body
    )
    if row is f.result:
        receipt = f.f.f.request.dependencies[0].model_copy(
            update={"output": doc.output, "evidence_checksum": row.checksum}
        )
        f.f.f.request = f.f.f.request.model_copy(update={"dependencies": (receipt,)})


@pytest.mark.parametrize(
    "change",
    [
        "missing_result",
        "missing_registration",
        "missing_attempt",
        "tenant",
        "task",
        "release",
        "actor",
        "root_digest",
        "result_digest",
        "evidence_source",
        "evidence_digest",
        "evidence_status",
        "link",
        "parent_slot",
        "parent_attempt",
        "native_column",
        "schema",
    ],
)
async def test_missing_or_changed_actual_provenance_cannot_supply_an_output(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await output_fixture(monkeypatch)
    store = f.f.f
    if change == "missing_result":
        store.rows[SkillRunResult] = []
    elif change == "missing_registration":
        store.rows[SkillRun] = []
    elif change == "missing_attempt":
        store.rows[SkillAttempt] = []
    elif change == "tenant":
        f.result.tenant_id = uuid4()
    elif change == "task":
        f.result.task_id = uuid4()
    elif change == "release":
        store.rows[SkillRun][0].release_id = uuid4()
    elif change == "actor":
        store.rows[SkillRun][0].created_by = uuid4()
    elif change == "root_digest":
        store.rows[SkillRun][0].request_hash = "f" * 64
    elif change == "result_digest":
        f.result.checksum = "f" * 64
    elif change == "evidence_source":
        f.evidence[f.result.evidence_id] = replace(
            f.evidence[f.result.evidence_id], source_kind="manual"
        )
    elif change == "evidence_digest":
        f.evidence[f.result.evidence_id] = replace(
            f.evidence[f.result.evidence_id], checksum="f" * 64
        )
    elif change == "evidence_status":
        f.evidence[f.result.evidence_id] = replace(
            f.evidence[f.result.evidence_id], verification_status="unverified"
        )
    elif change == "link":
        next(
            r for r in store.rows[ArtifactEvidenceLink] if r.id == f.result.link_id
        ).status = "revoked"
    elif change == "parent_slot":
        store.rows[ToolCall][0].tool_slot = "wrong-slot"
    elif change == "parent_attempt":
        store.rows[ToolCallAttempt][0].parent_skill_attempt_id = uuid4()
    elif change == "native_column":
        store.rows[SkillAttempt][0].native_activity_id = "another-activity"
    else:
        f.result.body = {**f.result.body, "output_schema_checksum": "f" * 64}
    before = {model: len(rows) for model, rows in store.rows.items()}
    with pytest.raises(InvalidMutation):
        await f.reader.read(store.request)
    assert {model: len(rows) for model, rows in store.rows.items()} == before


@pytest.mark.parametrize("field", ["execution_id", "evidence_id", "evidence_checksum", "output"])
async def test_a_receipt_reference_is_not_a_persisted_result(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = await output_fixture(monkeypatch)
    receipt = f.f.f.request.dependencies[0]
    value: Any = uuid4() if field in {"execution_id", "evidence_id"} else "f" * 64
    if field == "output":
        value = receipt.output.model_copy(update={"artifact_id": uuid4()})
    f.f.f.request = f.f.f.request.model_copy(
        update={"dependencies": (receipt.model_copy(update={field: value}),)}
    )
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.f.f.request)


@pytest.mark.parametrize("document", [False, True])
async def test_skill_claims_are_recomputed_from_actual_child_tool_outputs(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    f = await output_fixture(monkeypatch, document=document)
    changes: dict[str, object]
    if document:
        changes = {"excerpt": "unsupported excerpt"}
    else:
        assert isinstance(f.expected, FileVerificationOutput)
        changes = {"line_count": f.expected.line_count + 1}
    changed = f.expected.model_copy(update=changes)
    reseal_output(f, f.result, assembly_bytes(changed.model_dump(mode="json")))
    with pytest.raises(InvalidMutation, match="Skill output differs"):
        await f.reader.read(f.f.f.request)


@pytest.mark.parametrize("raw", [b'{"authorization_allowed":true}', b'{"x":1,"x":2}', b"not-json"])
async def test_valid_hashes_do_not_allow_invalid_output_contract_bytes(
    monkeypatch: pytest.MonkeyPatch, raw: bytes
) -> None:
    f = await output_fixture(monkeypatch)
    reseal_output(f, f.result, raw)
    with pytest.raises(InvalidMutation, match="typed contract"):
        await f.reader.read(f.f.f.request)


@pytest.mark.parametrize("change", ["bytes", "scope", "media", "scan", "size"])
async def test_actual_output_storage_metadata_and_bytes_are_required(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await output_fixture(monkeypatch)
    artifact, version, data = f.outputs[f.result.output_artifact_id]
    if change == "bytes":
        data = replace(data, content=b"corrupted")
    elif change == "scope":
        artifact = replace(artifact, workspace_id=uuid4())
    elif change == "media":
        version = replace(version, media_type="text/plain")
    elif change == "scan":
        version = replace(version, scan_status="blocked")
    else:
        version = replace(version, size_bytes=version.size_bytes + 1)
    f.outputs[artifact.id] = artifact, version, data
    with pytest.raises(InvalidMutation):
        await f.reader.read(f.f.f.request)


@pytest.mark.parametrize("change", ["role", "link", "artifact", "scan", "policy"])
async def test_revocation_during_output_download_is_checked_after_the_read(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await output_fixture(monkeypatch)
    original = f.download

    async def download(
        subject: object, identity: Any, version_number: int, *, max_bytes: int
    ) -> Any:
        value = await original(subject, identity, version_number)
        if identity == f.result.output_artifact_id:
            if change == "role":
                f.f.f.f.original_grants = tuple(
                    replace(
                        g,
                        actions=tuple(a for a in g.actions if a != "artifact:download"),
                        checksum=policy_checksum(
                            effect=g.effect,
                            actions=tuple(a for a in g.actions if a != "artifact:download"),
                            conditions=dict(g.conditions),
                        ),
                    )
                    for g in f.f.f.f.original_grants
                )
            elif change == "link":
                next(
                    r for r in f.f.f.rows[ArtifactEvidenceLink] if r.id == f.result.link_id
                ).status = "revoked"
            elif change == "policy":
                parent = f.f.f.f.d.policies.get_object.return_value
                f.f.f.f.d.policies.get_object.return_value = replace(parent, status="disabled")
            else:
                artifact, version, data = f.outputs[identity]
                if change == "artifact":
                    artifact = replace(artifact, status="disabled")
                else:
                    version = replace(version, scan_status="blocked")
                f.outputs[identity] = artifact, version, data
        return value

    f.f.f.f.d.artifacts.download_bounded.side_effect = download
    with pytest.raises((InvalidMutation, AuthorizationDenied)):
        await f.reader.read(f.f.f.request)


@pytest.mark.parametrize("action", ["execution:read", "evidence:read", "artifact:download"])
async def test_output_reads_must_be_allowed_by_the_frozen_selected_policy(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    actions = tuple(a for a in (*ACTIONS, "evidence:read", "execution:read") if a != action)
    f = await output_fixture(monkeypatch, selected_actions=actions)
    with pytest.raises(AuthorizationDenied):
        await f.reader.read(f.f.f.request)
    assert not f.f.f.f.d.artifacts.download_bounded.call_args_list


@pytest.mark.parametrize(
    "action", ["execution:operate", "execution:read", "artifact:download", "tool:read"]
)
async def test_selected_policy_never_grants_a_revoked_current_role_action(
    monkeypatch: pytest.MonkeyPatch, action: str
) -> None:
    f = await output_fixture(monkeypatch)
    f.f.f.f.original_grants = tuple(
        replace(
            g,
            actions=tuple(a for a in g.actions if a != action),
            checksum=policy_checksum(
                effect=g.effect,
                actions=tuple(a for a in g.actions if a != action),
                conditions=dict(g.conditions),
            ),
        )
        for g in f.f.f.f.original_grants
    )
    with pytest.raises(AuthorizationDenied):
        await f.reader.read(f.f.f.request)


@pytest.mark.parametrize(
    "change",
    [
        "wrong_kind",
        "tool_child",
        "missing_child",
        "nil_child",
        "boolean_count",
        "boolean_schema",
        "permission_flag",
    ],
)
async def test_result_contract_does_not_accept_unbound_children_or_permission_flags(
    monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    f = await output_fixture(monkeypatch)
    body = dict(f.child.body if change == "tool_child" else f.result.body)
    if change == "wrong_kind":
        body["kind"] = "tool_call"
    elif change == "tool_child":
        body["child_result_ids"] = [str(f.result.id)]
    elif change == "missing_child":
        body["child_result_ids"] = []
    elif change == "nil_child":
        body["child_result_ids"] = ["00000000-0000-0000-0000-000000000000"]
    elif change == "boolean_count":
        body["tool_operations"] = True
    elif change == "boolean_schema":
        body["schema_version"] = True
    else:
        body["authorization_allowed"] = True
    with pytest.raises(ValueError):
        CapabilityResultDocument.model_validate(body)


@pytest.mark.parametrize("document", [False, True])
async def test_inconsistent_tool_receipts_are_controlled_refusals(
    monkeypatch: pytest.MonkeyPatch, document: bool
) -> None:
    f = await output_fixture(monkeypatch, document=document)
    changed = f.tool_value.model_copy(
        update={"content_base64": "AA=="}
        if document
        else {"media_type": "text/plain", "json_valid": None}
    )
    reseal_output(f, f.child, assembly_bytes(changed.model_dump(mode="json")))
    with pytest.raises(InvalidMutation, match="HTTP proof" if document else "children violate"):
        await f.reader.read(f.f.f.request)
