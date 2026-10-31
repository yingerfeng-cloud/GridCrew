"""Structural acceptance input context, never a registered release or actual token count."""

import copy
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.gateways import StructuredOutputValidator
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_input_exports import approved_model_payloads
from gridcrew_application.model_messages import (
    CompiledModelOutput,
    ModelMessageComposer,
    acceptance_prompt_definition,
)
from gridcrew_application.position_blueprints import CITE, FILE, platform_position_templates
from gridcrew_application.runtime_policies import RuntimePolicyVersionRecord
from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.runtime_policies import RuntimePolicySnapshot
from gridcrew_domain.assembly import payload_checksum
from pydantic import Field

from tests.fixtures.m3_assembly_snapshot import snapshot
from tests.fixtures.m3_model_call_inputs import inputs


class SoftwareAnswer(FrozenContract):
    answer: str = Field(max_length=1000)


class MessageFixture:
    autonomy_policy: RuntimePolicyVersionRecord | None = None

    def __init__(self, role: str = "file_verify", *, automatic_seconds: int = 60) -> None:
        self.automatic_seconds = automatic_seconds
        self.role = next(item for item in platform_position_templates() if item.key == role)
        self.body = snapshot()
        self.body["content"].update(
            responsibilities=list(self.role.responsibilities),
            prohibited_goals=list(self.role.prohibited_goals),
            escalation_rules=list(self.role.escalation_rules),
        )
        for node in self.body["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "skill":
                node["descriptor"]["binding_id"] = FILE
        if role != "file_verify":
            dep = copy.deepcopy(self.body["content"]["skills"][0])
            dep["reference"]["object_id"] = str(uuid4())
            dep["binding_id"] = CITE
            self.body["content"]["skills"].append(dep)
            self.body["dependency_manifest"]["nodes"].append(
                {"descriptor": dep, "dependencies": []}
            )
        self.prompt = self._prompt()
        self.validator = StructuredOutputValidator(SoftwareAnswer, schema_key="software.answer.v1")
        self.composer = ModelMessageComposer(
            (CompiledModelOutput(self.validator.contract, self.validator.schema_bytes),)
        )
        payloads = approved_model_payloads()
        selected = (next(p for p in payloads if p.kind == "case_input"), payloads[0])
        self.sources = tuple(
            ArtifactDownload(
                "private-filename.txt", p.media_type, p.checksum, len(p.content), p.content
            )
            for p in selected
        )
        self.references = tuple(
            PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=s.checksum)
            for s in self.sources
        )
        self.rebind()

    def _prompt(self) -> RuntimePolicyVersionRecord:
        ref = self.body["content"]["prompt"]
        value = RuntimePolicySnapshot.model_validate(
            {
                "kind": "prompt",
                "object_id": ref["object_id"],
                "version": ref["version"],
                "scope": ref["scope"],
                "definition": acceptance_prompt_definition().model_dump(),
            }
        )
        return RuntimePolicyVersionRecord(value, payload_checksum(value.model_dump(mode="json")))

    def rebind(self) -> None:
        self.body["content"]["prompt"]["checksum"] = self.prompt.checksum
        self.body["dependency_checksum"] = payload_checksum(self.body["dependency_manifest"])
        self.release = AssembledReleaseSnapshot.model_validate(self.body)
        data = inputs().model_dump()
        scope = self.release.scope.model_dump()
        data["context"].update(
            scope={**scope, "workspace_id": uuid4()},
            release={
                "kind": "employee_release",
                "scope": scope,
                "object_id": uuid4(),
                "version": self.release.release_version,
                "checksum": payload_checksum(self.release.model_dump(mode="json")),
            },
        )
        data.update(
            policy=self.release.content.model_policy,
            input_references=self.references,
            output_contract=self.validator.contract,
            deadline=datetime.now(UTC) + timedelta(seconds=self.automatic_seconds),
        )
        semantic = ModelCallInputs.model_validate(data)
        self.request = ModelCallRequest(
            **semantic.model_dump(),
            call_key=model_call_key(semantic),
            request_hash=model_request_hash(semantic),
            budget_reservation_id=uuid4(),
        )

    def compose(self) -> bytes:
        return self.composer.compose(
            self.request,
            self.release,
            self.prompt,
            self.sources,
            autonomy_policy=self.autonomy_policy,
        )
