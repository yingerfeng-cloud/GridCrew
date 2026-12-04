"""Original M1/IAM algorithms with memory SQL/blob/native ports; no live sources."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application import evaluation_privacy_runtime_openings as m
from gridcrew_application.evaluation_privacy_sources import compile_run_privacy_plan
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_journal_closings import JournalArchiveReference
from gridcrew_contracts.evaluation_privacy_runtime import RuntimeArchiveReference
from gridcrew_contracts.evaluation_privacy_sources import PrivacySourceReference
from gridcrew_contracts.json_values import decode_json
from pydantic import ValidationError

from tests.test_m3_privacy_sealed_sources import prepare


async def setup(*, large: bool = True) -> Any:
    x = await prepare()
    plan = compile_run_privacy_plan(x.record.snapshot)
    roster = tuple(copy.deepcopy(x.originals[0][3]["processes"]))
    # An explicitly synthetic capacity graph, never claimed as native inventory.
    routes = ({"synthetic_inventory_original": "界" * (100000 if large else 10)},)
    owned = object()

    def verify(value: object, expected: Any) -> tuple[Any, Any]:
        assert value is owned and expected == plan
        return roster, routes

    token = await m.archive_native_opening(
        x.x.f.subject, plan, owned, x.archives, verify_owned_opening=verify
    )
    _, details = m.validate_opening_registration(token)
    refs = tuple(
        PrivacySourceReference.model_validate(details[key])
        for key in ("process_roster", "route_inventory")
    )
    service = m.ProtectedRuntimeOpenings(SimpleNamespace(), x.artifacts)
    return SimpleNamespace(x=x, plan=plan, refs=refs, service=service, roster=roster, routes=routes)


def native_ref(f: Any, source: Any) -> Any:
    return RuntimeArchiveReference(
        reference=JournalArchiveReference(
            artifact=source.artifact,
            upload_evidence_id=source.evidence_id,
            uploaded_by=source.captured_by,
            size_bytes=source.size_bytes,
        ),
        scope=source.scope,
        captured_at=source.captured_at,
        producer_instance_id=f.plan.window_id,
    )


async def read_doc(f: Any) -> tuple[Any, Any, Any]:
    ref = native_ref(f, f.refs[1])
    first = await f.service._archives.read(f.x.x.f.subject, ref)
    doc = await m._read_opening_document(
        f.x.x.f.subject, f.plan, "route_inventory", ref, first, f.service._archives
    )
    return ref, first, doc


async def test_small_document_retains_exact_original_wire_and_only_two_uploads() -> None:
    f = await setup(large=False)
    _, first, doc = await read_doc(f)
    assert doc.originals == f.routes
    assert first.content == assembly_bytes(doc.model_dump(mode="json"))
    assert json.loads(first.content)["profile"] == "gridcrew.evaluation.native-opening.v1"
    assert len(f.x.store.versions) == 2
    await f.service.verify(f.x.x.f.subject, f.plan, *f.refs)


async def test_large_graph_original_M1_upload_and_current_IAM_twice_reconstruct_all_bytes() -> None:
    f = await setup()
    _, first, doc = await read_doc(f)
    assert doc.originals == f.routes
    root = m.NativeOpeningPages.model_validate(decode_json(first.content, max_bytes=262144))
    expected = m._opening_bytes(doc.model_dump(mode="json"))
    assert len(expected) > 262144
    assert root.full_size_bytes == len(expected)
    assert root.full_checksum == hashlib.sha256(expected).hexdigest()
    assert len(root.pages) > 1
    assert all(version.size_bytes <= 262144 for version in f.x.store.versions.values())
    await f.service.verify(f.x.x.f.subject, f.plan, *f.refs)
    f.x.iam.denied.add("artifact:download")
    with pytest.raises(AuthorizationDenied):
        await f.service.verify(f.x.x.f.subject, f.plan, *f.refs)


@pytest.mark.parametrize("damage", ["part", "binding", "checksum", "shape", "raw"])
async def test_malformed_page_or_mixed_source_is_rejected(damage: str) -> None:
    f = await setup()
    ref = native_ref(f, f.refs[1])
    first = await f.service._archives.read(f.x.x.f.subject, ref)
    root = m.NativeOpeningPages.model_validate(decode_json(first.content, max_bytes=262144))
    page_ref = root.pages[0]
    original = await f.service._archives.read(
        f.x.x.f.subject, ref.model_copy(update={"reference": page_ref})
    )
    row = json.loads(original.content)
    if damage == "part":
        row["part"] = 1
    elif damage == "binding":
        row["binding"]["run_id"] = str(uuid4())
    elif damage == "checksum":
        row["full_checksum"] = "0" * 64
    elif damage == "shape":
        row["unexpected_assertion"] = True
    else:
        raw = bytearray(base64.b64decode(row["raw_base64"]))
        raw[-1] ^= 1
        row["raw_base64"] = base64.b64encode(raw).decode()
    corrupted = SimpleNamespace(content=m._opening_bytes(row))

    class Altered:
        async def read(self, subject: Any, reference: Any) -> Any:
            result = await f.service._archives.read(subject, reference)
            return corrupted if reference.reference == page_ref else result

    with pytest.raises((InvalidMutation, ValidationError, ValueError)):
        await m._read_opening_document(
            f.x.x.f.subject, f.plan, "route_inventory", ref, first, Altered()
        )


async def test_reordered_omitted_pages_and_foreign_manifest_are_rejected() -> None:
    f = await setup()
    ref = native_ref(f, f.refs[1])
    first = await f.service._archives.read(f.x.x.f.subject, ref)
    root = json.loads(first.content)
    for change in ("order", "omission", "binding"):
        altered = copy.deepcopy(root)
        if change == "order":
            altered["pages"] = list(reversed(altered["pages"]))
        elif change == "omission":
            altered["pages"].pop()
        else:
            altered["binding"]["scope"]["workspace_id"] = str(uuid4())
        with pytest.raises((InvalidMutation, ValidationError, ValueError)):
            await m._read_opening_document(
                f.x.x.f.subject,
                f.plan,
                "route_inventory",
                ref,
                SimpleNamespace(content=m._opening_bytes(altered)),
                f.service._archives,
            )


async def test_last_page_revocation_is_not_hidden_by_prior_page_downloads() -> None:
    f = await setup()
    ref = native_ref(f, f.refs[1])
    first = await f.service._archives.read(f.x.x.f.subject, ref)
    root = m.NativeOpeningPages.model_validate(decode_json(first.content, max_bytes=262144))

    class Revoke:
        count = 0

        async def read(self, subject: Any, reference: Any) -> Any:
            result = await f.service._archives.read(subject, reference)
            self.count += 1
            if self.count == len(root.pages):
                f.x.iam.denied.add("evidence:read")
            return result

    with pytest.raises(AuthorizationDenied):
        await m._read_opening_document(
            f.x.x.f.subject, f.plan, "route_inventory", ref, first, Revoke()
        )


async def test_oversized_or_invalid_second_document_is_rejected_before_any_upload() -> None:
    x = await prepare()
    plan = compile_run_privacy_plan(x.record.snapshot)
    for routes in (({"oversized": "x" * m._OPENING_MAX_BYTES},), ({"float": 0.5},)):
        with pytest.raises(ValueError):
            await m.archive_native_opening(
                x.x.f.subject,
                plan,
                object(),
                x.archives,
                verify_owned_opening=lambda value, current, routes=routes: (
                    tuple(x.originals[0][3]["processes"]),
                    routes,
                ),
            )
        assert not x.store.artifacts and not x.store.evidence and not x.blobs.data


async def test_opening_depth25_is_rejected_before_any_original_M1_write() -> None:
    x = await prepare()
    plan = compile_run_privacy_plan(x.record.snapshot)
    assert plan.witness_verifier_checksum is not None
    value: dict[str, Any] = {"leaf": 1}
    for _ in range(22):
        value = {"nested": value}
    doc = m.NativeOpeningDocument(
        plan=plan,
        kind="route_inventory",
        originals=(value,),
        producer_checksum=plan.witness_verifier_checksum,
    )
    # Document -> originals list -> original dict plus nested value is depth25.
    with pytest.raises(ValueError, match="depth_limit"):
        assembly_bytes(doc.model_dump(mode="json"))
    with pytest.raises(ValueError, match="depth_limit"):
        m._prepare_opening_document(doc)
    assert not x.store.artifacts and not x.store.evidence and not x.blobs.data
