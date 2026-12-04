"""Finite archive decoding is separate from every current execution/catalog check."""

import json
from collections.abc import Callable
from dataclasses import replace
from importlib.resources import files
from importlib.resources.abc import Traversable
from typing import Any, Protocol, cast

import pytest
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.agent_decisions import AgentDecisionChecker, HistoricalAgentDecisionCheck
from gridcrew_application.artifacts import ArtifactService
from gridcrew_application.assembly import asset_reference_from_contract
from gridcrew_application.historical_descriptors import (
    archived_bindings,
    archived_contracts,
    historical_contract,
)
from gridcrew_application.historical_model_messages import historical_composer
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.registry import RegistryService
from gridcrew_application.registry_resolution import DependencyResolutionError
from gridcrew_application.runtime_policies import RuntimePolicyService
from gridcrew_contracts.assembly import DependencyContract
from gridcrew_domain.assembly import DependencyDescriptor
from gridcrew_domain.registry import RegistryVersion
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.deployment_catalog import packaged_deployment_catalog
from gridcrew_tool_gateway.platform_tools import platform_bindings

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_historical_descriptors import archived_fixture

SAVED = {
    "reference": {
        "kind": "tool",
        "object_id": "bd1efb4d-177e-4a49-af3f-858a824c3609",
        "version": 2,
        "checksum": "d1f2b0a5ef537d389b002bb4228c9b68a41ad15545fc5b034d0ef4af62cb0a37",
        "scope": {
            "tenant_id": "ad104a6e-62b5-5382-b8d9-68acd5bf958c",
            "organization_id": "3cda1f79-2a22-5f46-902c-74ce970cab06",
            "workspace_id": None,
        },
    },
    "binding_id": "gridcrew.m3.artifact.inspect.tool.v1",
    "implementation_digest": "ba5dd559bc45bff60afdcf92b6829487b86e7bbce5ea2b2fc41c86e7a200320d",
    "input_schema_checksum": "6e8d5d312771f8e4e39c99b81f79824ee322e93cb62c3a1863383faea9d57f42",
    "output_schema_checksum": "66e363976b25ca141233293784bc4461a83f54b6333cc6d176928852040035c2",
}


def saved() -> DependencyContract:
    return DependencyContract.model_validate(SAVED)


def test_exact_saved_descriptor_decodes_but_current_deployment_rejects_it() -> None:
    d = saved()
    catalog = packaged_deployment_catalog(files("gridcrew_temporal_workflows"))
    current = {(c.binding.kind, c.binding.binding_id): c for c in deployed_agent_contracts()}
    value = historical_contract(d, current)
    assert value is not None and value.binding.implementation_digest == d.implementation_digest
    assert (value.effect, value.tool_operations) == ("read", 1)
    with pytest.raises(DependencyResolutionError, match="drifted"):
        catalog.verify(
            DependencyDescriptor(
                asset_reference_from_contract(d.reference),
                d.binding_id,
                d.implementation_digest,
                d.input_schema_checksum,
                d.output_schema_checksum,
            )
        )
    for binding in platform_bindings():
        assert (
            binding.implementation_digest
            != next(
                b for b in archived_bindings() if b.binding_id == binding.binding_id
            ).implementation_digest
        )


@pytest.mark.parametrize(
    "field",
    ["binding_id", "implementation_digest", "input_schema_checksum", "output_schema_checksum"],
)
def test_unknown_or_forged_tuple_never_enters_historical_or_current_catalog(field: str) -> None:
    d = saved().model_copy(update={field: "unknown.binding" if field == "binding_id" else "a" * 64})
    current = {(c.binding.kind, c.binding.binding_id): c for c in deployed_agent_contracts()}
    assert historical_contract(d, current) is None
    with pytest.raises(DependencyResolutionError):
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")).verify(
            DependencyDescriptor(
                asset_reference_from_contract(d.reference),
                d.binding_id,
                d.implementation_digest,
                d.input_schema_checksum,
                d.output_schema_checksum,
            )
        )


def test_archived_metadata_cannot_acquire_a_current_write_effect_or_different_count() -> None:
    current = deployed_agent_contracts()
    changed = tuple(
        replace(c, effect="write") if c.binding.binding_id == saved().binding_id else c
        for c in current
    )
    with pytest.raises(InvalidMutation, match="read-only"):
        archived_contracts(changed)


def checker(f: DecisionFixture) -> AgentDecisionChecker:
    return AgentDecisionChecker(
        cast(RegistryService, f.registry),
        cast(RuntimePolicyService, f.policies),
        cast(ArtifactService, f.artifacts),
        f,
        deployed_agent_contracts(),
        packaged_deployment_catalog(files("gridcrew_temporal_workflows")),
    )


async def test_old_decision_is_only_historical_and_current_execution_still_fails() -> None:
    f = archived_fixture(DecisionFixture())
    c = checker(f)
    value = await c.recheck_for_evaluation(
        subject=f.subject,
        request=f.m.request,
        release=f.m.release,
        response=json.dumps(f.decision).encode(),
    )
    assert type(value) is HistoricalAgentDecisionCheck and f.native_calls == 0
    assert value.steps[0].contract.binding.implementation_digest == next(
        b.implementation_digest
        for b in archived_bindings()
        if b.binding_id == "gridcrew.m3.file.verify.skill.v1"
    )
    with pytest.raises(DependencyResolutionError, match="drifted"):
        await c.check(
            subject=f.subject,
            binding=f.binding,
            request=f.m.request,
            release=f.m.release,
            response=json.dumps(f.decision).encode(),
        )


async def test_historical_source_reads_still_enforce_current_read_denial() -> None:
    f = archived_fixture(DecisionFixture())

    async def denied(*args: object, **kwargs: object) -> None:
        raise AuthorizationDenied("software current reader revoked")

    f.registry.get_version.side_effect = denied
    with pytest.raises(AuthorizationDenied):
        await checker(f).recheck_for_evaluation(
            subject=f.subject,
            request=f.m.request,
            release=f.m.release,
            response=json.dumps(f.decision).encode(),
        )


def test_current_composer_rejects_old_pin_and_historical_composer_only_rebuilds_it() -> None:
    f = archived_fixture(DecisionFixture())
    current = ModelMessageComposer(
        (CompiledModelOutput(f.m.validator.contract, f.m.validator.schema_bytes),),
        agent_capabilities=deployed_agent_contracts(),
    )
    with pytest.raises(InvalidMutation, match="pinned deployment"):
        current.compose(f.m.request, f.m.release, f.m.prompt, f.m.sources)
    rebuilt = historical_composer(current, f.m.release).compose(
        f.m.request, f.m.release, f.m.prompt, f.m.sources
    )
    assert rebuilt == f.m.composer.compose(f.m.request, f.m.release, f.m.prompt, f.m.sources)
    assert len(current._agent_contracts) == len(deployed_agent_contracts())


def test_archive_and_decoder_sources_participate_in_input_and_case_verifier_pins(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from gridcrew_application import historical_descriptors as archive
    from gridcrew_application.evaluation_case_judgments import case_judgment_verifier_checksum
    from gridcrew_application.evaluation_input_rechecks import input_recheck_verifier_checksum

    before = (input_recheck_verifier_checksum(), case_judgment_verifier_checksum())
    original = cast(Callable[[str], Traversable], vars(archive)["files"])

    class ReadableResource(Protocol):
        def read_bytes(self) -> bytes: ...

    class Resource:
        def __init__(self, package: str) -> None:
            self.package = package

        def joinpath(self, name: str) -> ReadableResource:
            path = original(self.package).joinpath(name)
            if name != "historical_model_messages.py":
                return path

            class Changed:
                def read_bytes(self) -> bytes:
                    return path.read_bytes() + b"\n# source mutation test"

            return Changed()

    monkeypatch.setattr(archive, "files", Resource)
    assert input_recheck_verifier_checksum() != before[0]
    assert case_judgment_verifier_checksum() != before[1]
    monkeypatch.setattr(archive, "_ARCHIVE_SHA256", "0" * 64)
    with pytest.raises(InvalidMutation, match="compiled original"):
        input_recheck_verifier_checksum()


async def test_archived_decision_cannot_keep_first_read_permission_after_current_revocation() -> (
    None
):
    f = archived_fixture(DecisionFixture())
    calls = 0
    original = f.get_version

    async def read(*args: Any, **kwargs: Any) -> RegistryVersion:
        nonlocal calls
        calls += 1
        if calls == 3:
            raise AuthorizationDenied("software second source read revoked")
        return await original(*args, **kwargs)

    f.registry.get_version.side_effect = read
    with pytest.raises(AuthorizationDenied):
        await checker(f).recheck_for_evaluation(
            subject=f.subject,
            request=f.m.request,
            release=f.m.release,
            response=json.dumps(f.decision).encode(),
        )
    assert calls == 3
