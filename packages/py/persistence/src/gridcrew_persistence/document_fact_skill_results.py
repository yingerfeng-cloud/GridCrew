"""Actual document fact Skill publication over its one governed document Tool child."""

from typing import ClassVar, Literal

from gridcrew_persistence.platform_skill_results import _SqlPlatformSkillResults


class SqlDocumentFactSkillResults(_SqlPlatformSkillResults):
    _profile: ClassVar[Literal["file", "citation", "facts"]] = "facts"
