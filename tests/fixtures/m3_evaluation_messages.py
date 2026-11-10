"""Actual sender/capture/reconstruction; SQL, IAM, blob, native and HTTP provider are ports."""

import json
from collections.abc import Callable
from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid5

import pytest
from gridcrew_application import (
    AuthorizationRequest,
    AuthorizationSnapshot,
    ResourceAttributes,
    ResourceScope,
    policy_checksum,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactRecord,
    ArtifactService,
    ArtifactStore,
    ArtifactVersionRecord,
)
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_messages import CompiledModelOutput, ModelMessageComposer
from gridcrew_application.policy import Action
from gridcrew_application.runtime_policies import RuntimePolicyService, RuntimePolicyVersionRecord
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_persistence.evaluation_message_sources import SqlEvaluationMessageSources
from gridcrew_persistence.models import InputRequest, InputRevision, InputRevisionArtifact, Task
from gridcrew_persistence.registry_models import PromptTemplateVersion
from gridcrew_persistence.selected_permissions import require_current_actions
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_decisions import EvaluationDecisionFixture
from tests.fixtures.m3_model_messages import MessageFixture


class EvaluationMessageFixture(EvaluationDecisionFixture):
    original_sources: dict[UUID, ArtifactRecord]
    versions: dict[tuple[UUID, int], ArtifactVersionRecord]
    source_reads: int
    source_hook: Callable[[int], None] | None
    prompt: RuntimePolicyVersionRecord
    prompt_reads: int
    prompt_hook: Callable[[int], None] | None
    messages: SqlEvaluationMessageSources

    @classmethod
    async def create_messages(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        *,
        repair: bool = True,
        fallback: bool = False,
        damage: str | None = None,
        estimated_inputs: bool = False,
    ) -> "EvaluationMessageFixture":
        original = MessageFixture.rebind
        manifests = {}

        def rebind(m: MessageFixture) -> None:
            original(m)
            old = m.request
            manifest = TaskAgentInputManifest(
                purpose="evaluation",
                employee_id=m.release.employee.employee_id,
                execution_principal_id=old.context.actor_principal_id,
                evaluation_context_id=uuid5(old.context.owner_id, "software-message-source"),
                goal_input=m.references[0],
                sources=m.references[1:],
            )
            semantic = ModelCallInputs.model_validate(
                {
                    **{
                        k: v
                        for k, v in old.model_dump().items()
                        if k in ModelCallInputs.model_fields
                    },
                    "context": old.context.model_copy(
                        update={
                            "input_digest": payload_checksum(manifest.model_dump(mode="json")),
                            "purpose": "evaluation",
                        }
                    ),
                }
            )
            m.request = ModelCallRequest(
                **semantic.model_dump(),
                call_key=model_call_key(semantic),
                request_hash=model_request_hash(semantic),
                budget_reservation_id=old.budget_reservation_id,
            )
            manifests[old.context.owner_id] = manifest

        monkeypatch.setattr(MessageFixture, "rebind", rebind)
        compose = ModelMessageComposer.compose

        def corrupted(self: ModelMessageComposer, *args: Any, **kwargs: Any) -> bytes:
            frames = json.loads(compose(self, *args, **kwargs))
            system, user = json.loads(frames[0]["content"]), json.loads(frames[1]["content"])
            if damage == "schema":
                system["output_json_schema"] = "synthetic-private-schema"
            elif damage == "identity":
                system["decision_identity"]["input_digest"] = "f" * 64
            elif damage == "revision":
                user["input_revisions"] = {"extra": "synthetic-private-revision"}
            elif damage == "extra":
                system["customer_text"] = "synthetic-private-system"
            frames[0]["content"] = json.dumps(system, ensure_ascii=False, separators=(",", ":"))
            frames[1]["content"] = json.dumps(user, ensure_ascii=False, separators=(",", ":"))
            return json.dumps(frames, ensure_ascii=False, separators=(",", ":")).encode()

        with pytest.MonkeyPatch.context() as injection:
            if damage:
                injection.setattr(ModelMessageComposer, "compose", corrupted)
            f = cast(
                EvaluationMessageFixture,
                await cls.collected(
                    monkeypatch, repair=repair, fallback=fallback, estimated_inputs=estimated_inputs
                ),
            )
        m = f.producer_fixture.d.m
        f.task.input_manifest = manifests[m.request.context.owner_id].model_dump(mode="json")
        f.task.input_digest = payload_checksum(f.task.input_manifest)
        f.raw_task = replace(
            f.raw_task, input_manifest=f.task.input_manifest, input_digest=f.task.input_digest
        )
        f.original_sources = {}
        f.versions = {}
        for ref, value in zip(m.request.input_references, m.sources, strict=True):
            f.original_sources[ref.artifact_id] = ArtifactRecord(
                ref.artifact_id,
                f.task.tenant_id,
                f.task.organization_id,
                f.task.workspace_id,
                "synthetic-input",
                "Synthetic",
                "active",
                ref.artifact_version,
                1,
            )
            key = (
                f"test/tenants/{f.task.tenant_id}/historical-source/"
                f"{ref.artifact_id}/{ref.artifact_version}.bin"
            )
            f.blobs.put_bytes(
                key, value.content, media_type=value.media_type, checksum=value.checksum
            )
            f.versions[ref.artifact_id, ref.artifact_version] = ArtifactVersionRecord(
                ref.artifact_id,
                ref.artifact_version,
                key,
                value.checksum,
                value.size_bytes,
                value.media_type,
                "available",
                "clean",
                f.collector.principal_id,
            )
        f.source_reads = 0
        f.source_hook = None

        async def artifact(tenant: UUID, identity: UUID) -> ArtifactRecord | None:
            f.source_reads += 1
            if f.source_hook is not None:
                f.source_hook(f.source_reads)
            return f.original_sources.get(identity) if tenant == f.task.tenant_id else None

        async def version(
            tenant: UUID, identity: UUID, number: int
        ) -> ArtifactVersionRecord | None:
            return f.versions.get((identity, number)) if tenant == f.task.tenant_id else None

        f.artifacts = ArtifactService(
            f.reader_authorization,
            cast(
                ArtifactStore,
                SimpleNamespace(
                    get_artifact=artifact,
                    get_version=version,
                    get_evidence=f.evidence_record,
                ),
            ),
            cast(ArtifactObjectStore, f.blobs),
            environment="test",
            max_upload_bytes=10485760,
        )
        f.prompt = m.prompt
        f.prompt_reads = 0
        f.prompt_hook = None

        async def prompt(subject, kind, identity, number):  # type: ignore[no-untyped-def]
            if kind == AssetKind.AUTONOMY_POLICY:
                policy = m.autonomy_policy
                assert policy is not None
                assert (identity, number) == (policy.snapshot.object_id, policy.snapshot.version)
                p = policy.snapshot
                await require_current_actions(
                    f.reader_authorization,
                    subject,
                    (
                        (
                            AuthorizationRequest(
                                Action.AUTONOMY_POLICY_READ.value,
                                "autonomy_policy",
                                p.object_id,
                                ResourceScope(
                                    p.scope.tenant_id, p.scope.organization_id, p.scope.workspace_id
                                ),
                            ),
                            ResourceAttributes(),
                        ),
                    ),
                )
                return policy
            assert kind == AssetKind.PROMPT and (identity, number) == (
                f.prompt.snapshot.object_id,
                f.prompt.snapshot.version,
            )
            f.prompt_reads += 1
            if f.prompt_hook is not None:
                f.prompt_hook(f.prompt_reads)
            p = f.prompt.snapshot
            await require_current_actions(
                f.reader_authorization,
                subject,
                (
                    (
                        AuthorizationRequest(
                            Action.PROMPT_TEMPLATE_READ.value,
                            "prompt",
                            p.object_id,
                            ResourceScope(
                                p.scope.tenant_id, p.scope.organization_id, p.scope.workspace_id
                            ),
                        ),
                        ResourceAttributes(),
                    ),
                ),
            )
            return f.prompt

        outputs = (
            f.producer_fixture.d.checker.validator,
            f.producer_fixture.d.checker.semantic_validator,
            f.producer_fixture.d.checker.native_argument_validator,
        )
        f.messages = SqlEvaluationMessageSources(
            cast(async_sessionmaker[AsyncSession], f),
            f.reader_authorization,
            f.artifacts,
            cast(RuntimePolicyService, SimpleNamespace(get_version=prompt)),
            f.blobs,
            ModelMessageComposer(
                tuple(CompiledModelOutput(v.contract, v.schema_bytes) for v in outputs),
                agent_capabilities=tuple(f.producer_fixture.d.checker._contracts.values()),
            ),
            environment="test",
            estimated_inputs_enabled=estimated_inputs,
            reference_composer=ModelMessageComposer(
                tuple(CompiledModelOutput(v.contract, v.schema_bytes) for v in outputs),
                agent_capabilities=tuple(f.producer_fixture.d.checker._contracts.values()),
                compact_schema_annotations=True,
            )
            if estimated_inputs
            else None,
        )
        f.decision_reader._message_sources = f.messages
        return f

    async def load(self, **kwargs: object) -> AuthorizationSnapshot:
        original = await super().load(**kwargs)
        actions = tuple(
            a
            for a in (
                "task:read",
                "execution:read",
                "evidence:read",
                "employee_release:read",
                "artifact:read",
                "artifact:download",
                "prompt_template:read",
                "autonomy_policy:read",
                "approval:read",
            )
            if a not in self.denied
        )
        self.reads.extend(actions)
        return replace(
            original,
            grants=tuple(
                replace(
                    g,
                    actions=actions,
                    checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
                )
                for g in original.grants
            ),
        )

    async def scalar(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") is Task:
            return self.task
        if query.column_descriptions[0].get("entity") is PromptTemplateVersion:
            pinned = self.prompt.snapshot
            return PromptTemplateVersion(
                tenant_id=pinned.scope.tenant_id,
                object_id=pinned.object_id,
                version=pinned.version,
                checksum=self.prompt.checksum,
                snapshot=pinned.model_dump(mode="json"),
            )
        return await super().scalar(query)

    async def scalars(self, query: Any) -> object:
        if query.column_descriptions[0].get("entity") in {
            InputRequest,
            InputRevision,
            InputRevisionArtifact,
        }:
            return ()
        return await super().scalars(query)
