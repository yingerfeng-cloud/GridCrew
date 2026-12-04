"""Publish source-exact citations from actual document Tool result proofs."""

from typing import ClassVar, Literal

from gridcrew_persistence.platform_skill_results import _SqlPlatformSkillResults


class SqlCitationSkillResults(_SqlPlatformSkillResults):
    _profile: ClassVar[Literal["file", "citation", "facts"]] = "citation"
