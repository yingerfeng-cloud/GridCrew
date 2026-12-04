"""Publish the fixed File Skill using shared original-attempt and result checks."""

from typing import ClassVar, Literal

from gridcrew_persistence.platform_skill_results import _SqlPlatformSkillResults


class SqlFileSkillResults(_SqlPlatformSkillResults):
    _profile: ClassVar[Literal["file", "citation", "facts"]] = "file"
