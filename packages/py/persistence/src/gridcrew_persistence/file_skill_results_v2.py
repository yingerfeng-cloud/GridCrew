"""File Skill V2 publication using the original admission and atomic publication facilities."""

from gridcrew_application import (
    ArtifactService,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.file_inspection_v2 import verify_file_v2
from gridcrew_application.model_execution import NativeTaskAgentAttemptVerifier
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.file_inspection_v2 import (
    FILE_SKILL_BINDING_V2,
    FILE_TOOL_BINDING_V2,
    FileInspectionOutputV2,
    FileVerificationOutputV2,
)
from gridcrew_contracts.platform_skills import FileInspectionInput
from gridcrew_domain.assembly import AssetKind, payload_checksum
from gridcrew_domain.registry import DeploymentBinding
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_call_checks import SqlCapabilityCallChecks
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_publication import SqlCapabilityResultPublication
from gridcrew_persistence.file_content_v2 import RecordedFileToolV2
from gridcrew_persistence.platform_skill_results import _SqlPlatformSkillResults


class SqlFileSkillResultsV2(_SqlPlatformSkillResults):
    _profile = "file"

    def __init__(
        self,
        sessions: async_sessionmaker[AsyncSession],
        checks: SqlCapabilityCallChecks,
        attempts: SqlCapabilityAttempts,
        native: NativeTaskAgentAttemptVerifier,
        authorization: AuthorizationService,
        collector: AuthorizationSubject,
        artifacts: ArtifactService,
        outputs: SqlTaskCapabilityOutputs,
        binding: DeploymentBinding,
    ) -> None:
        if (
            binding.kind,
            binding.binding_id,
            binding.input_schema_checksum,
            binding.output_schema_checksum,
        ) != (
            AssetKind.SKILL,
            FILE_SKILL_BINDING_V2,
            payload_checksum(FileInspectionInput.model_json_schema()),
            payload_checksum(FileVerificationOutputV2.model_json_schema()),
        ):
            raise ValueError("File Skill V2 requires its exact deployed typed binding")
        self._input_type, self._output_type = FileInspectionInput, FileVerificationOutputV2
        self._tool_id, self._label = FILE_TOOL_BINDING_V2, "File Skill V2"
        SqlCapabilityResultPublication.__init__(
            self,
            sessions,
            authorization,
            collector,
            artifacts,
            publication_key="file-skill-result-v2",
            output_title="M3 file Skill V2 output",
            output_filename="file-skill-result-v2.json",
        )
        self._checks, self._attempts, self._native, self._outputs, self._binding = (
            checks,
            attempts,
            native,
            outputs,
            binding,
        )

    async def _compute(self, parameters: FrozenContract, value: FrozenContract) -> FrozenContract:
        if type(parameters) is not FileInspectionInput or type(value) is not FileInspectionOutputV2:
            raise InvalidMutation("File Skill V2 child has a different binding/schema version")
        tools = RecordedFileToolV2(parameters, value)
        result = await verify_file_v2(parameters, tools)
        if tools.calls != 1:
            raise InvalidMutation("File Skill V2 must consume its one exact published Tool result")
        return result
