"""Actual producer witnesses, followed by independent historical authorization attacks.

Only SQL/native/blob/HTTP infrastructure uses the explicit software ports. A single
complete production composition supplies immutable baselines for the pure replays.
"""

import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.authorization_capture import AuthorizationCapture
from gridcrew_application.historical_publication_authorization import (
    PublicationDispatch,
    PublicationRequest,
    original_publication_authorization_verifier_checksum,
    original_publication_authorization_violations,
)
from gridcrew_contracts.document_publications import DocumentPublicationIntent
from gridcrew_contracts.model_authorizations import (
    CapturedAuthorizationCheck,
    ModelAuthorizationEnvelope,
)
from gridcrew_contracts.publication_authorizations import (
    PublicationAuthorizationDocument,
    PublicationAuthorizationEnvelope,
    PublicationAuthorizationInputs,
    PublicationAuthorizationPhase,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import task_publication_dispatches, task_publication_previews
from gridcrew_persistence.publication_authorizations import (
    publication_authorization_capture_envelope,
)

from tests.fixtures.m3_publication_authorizations import (
    PublicationAuthorizationFixture,
    publication_authorization_fixture,
)


@dataclass(frozen=True)
class Witness:
    envelope: PublicationAuthorizationEnvelope
    document: PublicationAuthorizationDocument
    dispatch: PublicationDispatch
    request: PublicationRequest
    intent: DocumentPublicationIntent

    def replay(
        self, envelope: PublicationAuthorizationEnvelope | None = None
    ) -> tuple[str, ...] | None:
        return original_publication_authorization_violations(
            envelope or self.envelope, self.dispatch, self.request, intent=self.intent
        )


@pytest.fixture(scope="module")
def witnesses(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Witness]:
    async def produce() -> dict[str, Witness]:
        with pytest.MonkeyPatch.context() as monkeypatch:
            captures: list[PublicationAuthorizationInputs] = []

            def retain(capture: AuthorizationCapture) -> PublicationAuthorizationInputs:
                result = publication_authorization_capture_envelope(capture)
                captures.append(result)
                return result

            for module in (task_publication_dispatches, task_publication_previews):
                monkeypatch.setattr(module, "publication_authorization_capture_envelope", retain)
            actual = await publication_authorization_fixture(
                monkeypatch, tmp_path_factory.mktemp("publication-replay"), phase="write"
            )
            result: dict[str, Witness] = {}
            expected: list[PublicationAuthorizationInputs] = []
            phases: tuple[PublicationAuthorizationPhase, ...] = ("preview", "lookup", "write")
            for phase in phases:
                source = PublicationAuthorizationFixture(actual.f, actual.transport, phase)
                result[phase] = Witness(
                    source.envelope, source.document, source.dispatch, source.request, source.intent
                )
                expected.extend((source.envelope.iam, source.envelope.iam))
            assert actual.transport.phases == list(phases)
            assert captures == expected
            return result

    return asyncio.run(produce())


def filtered(
    envelope: PublicationAuthorizationEnvelope,
    keep: Callable[[CapturedAuthorizationCheck], bool],
) -> PublicationAuthorizationEnvelope:
    checks = tuple(check for check in envelope.iam.checks if keep(check))
    referenced = {check.snapshot_checksum for check in checks}
    iam = envelope.iam.model_copy(
        update={
            "checks": checks,
            "snapshots": {k: v for k, v in envelope.iam.snapshots.items() if k in referenced},
        }
    )
    return envelope.model_copy(update={"iam": iam})


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
def test_actual_physical_phase_replays_every_captured_check(
    witnesses: dict[str, Witness], phase: str
) -> None:
    witness = witnesses[phase]
    assert witness.replay() == ()
    assert witness.document.check_count == len(witness.envelope.iam.checks)
    assert witness.document.physical_phase == phase
    assert witness.document.authority_phase == ("preview" if phase == "preview" else "write")
    if phase != "preview":
        assert 2048 < witness.document.check_count <= 4096
        assert 1048576 < len(witness.envelope.iam.model_dump_json().encode()) <= 2097152
        # The larger publication profile must not silently expand the old contracts.
        with pytest.raises(ValueError):
            ModelAuthorizationEnvelope.model_validate(witness.envelope.iam.model_dump())


@pytest.mark.parametrize(
    ("action", "kind"),
    [
        ("workspace:read", "workspace"),
        ("model_input:export", "model_input"),
        ("execution:operate", "task"),
        ("employee_release:read", "employee_release"),
        ("tool:read", "tool"),
        ("connector:read", "connector"),
        ("connector:read", "connector_environment"),
        ("artifact:read", "artifact"),
        ("artifact:download", "artifact"),
    ],
)
@pytest.mark.parametrize("origin", ["iam", "selected_policy", "final_action"])
def test_each_actual_primary_target_requires_all_three_authorization_layers(
    witnesses: dict[str, Witness], action: str, kind: str, origin: str
) -> None:
    witness = witnesses["preview"]
    envelope = filtered(
        witness.envelope,
        lambda check: (check.action, check.resource_type, check.origin) != (action, kind, origin),
    )
    assert "required_action_missing" in (witness.replay(envelope) or ())


@pytest.mark.parametrize("action", ["policy:read", "data_scope_policy:read", "approval:decide"])
def test_original_source_and_assigned_human_reads_are_required(
    witnesses: dict[str, Witness], action: str
) -> None:
    witness = witnesses["write"]
    envelope = filtered(witness.envelope, lambda check: check.action != action)
    assert "required_action_missing" in (witness.replay(envelope) or ())


def test_one_selected_policy_evaluation_cannot_fill_both_intersections(
    witnesses: dict[str, Witness],
) -> None:
    witness = witnesses["preview"]
    seen = False

    def keep(check: CapturedAuthorizationCheck) -> bool:
        nonlocal seen
        if check.action != "model_input:export" or check.origin != "selected_policy":
            return True
        first = not seen
        seen = True
        return first

    assert "required_action_missing" in (witness.replay(filtered(witness.envelope, keep)) or ())


@pytest.mark.parametrize("slot", ["raw", "target", "parameters"])
@pytest.mark.parametrize("action", ["artifact:read", "artifact:download"])
def test_preview_sources_require_the_actual_executor_final_action(
    witnesses: dict[str, Witness], slot: str, action: str
) -> None:
    witness = witnesses["write"]
    preview = witness.envelope.preview_evidence
    assert preview is not None
    pin = getattr(preview, slot)
    envelope = filtered(
        witness.envelope,
        lambda check: (
            not (
                check.resource_id == pin.artifact_id
                and check.action == action
                and check.origin == "final_action"
            )
        ),
    )
    assert "required_action_missing" in (witness.replay(envelope) or ())


@pytest.mark.parametrize("change", ["snapshot", "origin"])
def test_preview_source_checks_cannot_mix_snapshots_or_forge_origins(
    witnesses: dict[str, Witness], change: str
) -> None:
    witness = witnesses["write"]
    envelope, iam = witness.envelope, witness.envelope.iam
    preview = envelope.preview_evidence
    assert preview is not None
    snapshots = dict(iam.snapshots)
    checks = []
    for check in iam.checks:
        if (
            check.origin == "final_action"
            and check.action == "artifact:download"
            and check.resource_id == preview.raw.artifact_id
        ):
            if change == "origin":
                check = check.model_copy(update={"origin": "iam"})
            else:
                stored = snapshots[check.snapshot_checksum]
                altered = stored.model_copy(
                    update={"actor": stored.actor.model_copy(update={"membership_id": uuid4()})}
                )
                checksum = payload_checksum(altered.model_dump(mode="json"))
                snapshots[checksum] = altered
                check = check.model_copy(update={"snapshot_checksum": checksum})
        checks.append(check)
    used = {check.snapshot_checksum for check in checks}
    changed = envelope.model_copy(
        update={
            "iam": iam.model_copy(
                update={
                    "checks": tuple(checks),
                    "snapshots": {key: value for key, value in snapshots.items() if key in used},
                }
            )
        }
    )
    assert "required_action_missing" in (witness.replay(changed) or ())


def test_assigned_human_cannot_be_replaced_by_a_service_snapshot(
    witnesses: dict[str, Witness],
) -> None:
    witness = witnesses["write"]
    envelope, iam = witness.envelope, witness.envelope.iam
    human = envelope.task_input_manifest.approver_principal_id
    snapshots = {}
    replacements = {}
    for checksum, snapshot in iam.snapshots.items():
        if snapshot.actor.principal_id == human:
            snapshot = snapshot.model_copy(
                update={"actor": snapshot.actor.model_copy(update={"actor_type": "service"})}
            )
        replacement = payload_checksum(snapshot.model_dump(mode="json"))
        snapshots[replacement] = snapshot
        replacements[checksum] = replacement
    changed = envelope.model_copy(
        update={
            "iam": iam.model_copy(
                update={
                    "snapshots": snapshots,
                    "checks": tuple(
                        check.model_copy(
                            update={"snapshot_checksum": replacements[check.snapshot_checksum]}
                        )
                        for check in iam.checks
                    ),
                }
            )
        }
    )
    assert "original_source_differs" in (witness.replay(changed) or ())


@pytest.mark.parametrize(
    "change", ["artifact", "version", "release", "resource", "manifest", "phase", "approval"]
)
def test_bound_source_cannot_be_replaced_by_a_self_consistent_allow_list(
    witnesses: dict[str, Witness], change: str
) -> None:
    witness = witnesses["write"]
    envelope = witness.envelope
    updates: dict[str, object]
    if change == "artifact":
        updates = {"artifact": envelope.artifact.model_copy(update={"workspace_id": uuid4()})}
    elif change == "version":
        updates = {"version": envelope.version.model_copy(update={"checksum": "0" * 64})}
    elif change == "release":
        updates = {"release_status": "revoked"}
    elif change == "resource":
        updates = {"resources": envelope.resources[:-1]}
    elif change == "manifest":
        manifest = envelope.task_input_manifest.model_copy(
            update={"approver_principal_id": uuid4()}
        )
        updates = {
            "task_input_manifest": manifest,
            "task_input_digest": payload_checksum(manifest.model_dump(mode="json")),
        }
    elif change == "phase":
        updates = {"authority_phase": "lookup"}
    else:
        updates = {"approval_document": None}
    assert "original_source_differs" in (witness.replay(envelope.model_copy(update=updates)) or ())


@pytest.mark.parametrize("phase", ["preview", "lookup", "write"])
def test_original_denial_survives_an_unavailable_evaluator(
    witnesses: dict[str, Witness], phase: str
) -> None:
    witness = witnesses[phase]
    iam = witness.envelope.iam
    unavailable = witness.envelope.model_copy(
        update={"iam": iam.model_copy(update={"evaluator_checksum": "0" * 64})}
    )
    assert witness.replay(unavailable) is None
    checks = (iam.checks[0].model_copy(update={"allowed": False}), *iam.checks[1:])
    denied = unavailable.model_copy(
        update={"iam": unavailable.iam.model_copy(update={"checks": checks})}
    )
    assert witness.replay(denied) == ("original_action_denied",)
    with pytest.raises(InvalidMutation, match="unbound original source"):
        witness.replay(denied.model_copy(update={"release_status": "revoked"}))


def test_old_dispatch_serialization_is_preserved_but_not_given_new_authorization(
    witnesses: dict[str, Witness],
) -> None:
    for witness in witnesses.values():
        body = witness.dispatch.model_dump(mode="json")
        del body["send_authorization_protocol"]
        legacy = type(witness.dispatch).model_validate(body)
        assert legacy.model_dump(mode="json") == body
        assert "original_source_differs" in (
            original_publication_authorization_violations(
                witness.envelope, legacy, witness.request, intent=witness.intent
            )
            or ()
        )


def test_publication_count_and_private_bounds_do_not_truncate(
    witnesses: dict[str, Witness],
) -> None:
    witness = witnesses["write"]
    iam = witness.envelope.iam
    narrowest = min(iam.checks, key=lambda check: len(check.model_dump_json().encode()))
    valid = iam.model_copy(
        update={
            "checks": (narrowest,) * 4096,
            "snapshots": {narrowest.snapshot_checksum: iam.snapshots[narrowest.snapshot_checksum]},
        }
    )
    assert len(PublicationAuthorizationInputs.model_validate(valid.model_dump()).checks) == 4096
    with pytest.raises(ValueError):
        PublicationAuthorizationInputs.model_validate(
            valid.model_copy(update={"checks": (narrowest,) * 4097}).model_dump()
        )
    widest = max(iam.checks, key=lambda check: len(check.model_dump_json().encode()))
    oversized = iam.model_copy(
        update={
            "checks": (widest,) * 4096,
            "snapshots": {widest.snapshot_checksum: iam.snapshots[widest.snapshot_checksum]},
        }
    )
    assert len(oversized.model_dump_json().encode()) > 2097152
    with pytest.raises(ValueError, match="original IAM exceeds"):
        PublicationAuthorizationEnvelope.model_validate(
            witness.envelope.model_copy(update={"iam": oversized}).model_dump()
        )
    document = witness.document.model_dump()
    document["body_bytes"] = 4194304
    assert PublicationAuthorizationDocument.model_validate(document).body_bytes == 4194304
    document["body_bytes"] += 1
    with pytest.raises(ValueError):
        PublicationAuthorizationDocument.model_validate(document)


def test_publication_verifier_pin_tracks_the_final_gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    before = original_publication_authorization_verifier_checksum()
    assert original_publication_authorization_verifier_checksum() == before
    original = Path.read_bytes

    def changed(path: Path) -> bytes:
        return original(path) + (
            b"\n# changed final publication\n"
            if "tool_gateway" in str(path) and path.name == "document_publications.py"
            else b""
        )

    monkeypatch.setattr(Path, "read_bytes", changed)
    assert original_publication_authorization_verifier_checksum() != before
