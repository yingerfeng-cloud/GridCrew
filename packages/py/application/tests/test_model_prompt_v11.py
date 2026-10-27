"""Pin the new prompt as a versioned asset; old request formats retain their own meaning."""

import hashlib

import pytest
from gridcrew_application.model_messages import (
    ACCEPTANCE_PROMPT_V1,
    ACCEPTANCE_PROMPT_V10,
    ACCEPTANCE_PROMPT_V11,
    APPROVED_ACCEPTANCE_PROMPTS,
    TYPED_ACCEPTANCE_PROMPTS,
    acceptance_prompt_definition,
)
from gridcrew_domain.assembly import payload_checksum


def test_v11_is_the_reviewed_bounded_ascii_prompt_asset() -> None:
    definition = acceptance_prompt_definition(version=11)
    assert definition.instructions == ACCEPTANCE_PROMPT_V11
    assert definition.name == "平台合成验收提示词 V11"
    assert definition.instructions.isascii()
    assert len(definition.instructions.encode("ascii")) == 499
    assert hashlib.sha256(definition.instructions.encode()).hexdigest() == (
        "99a400c70277b7268291c22e5038721c3583f1cc3e07a849c4607abeb483dd8c"
    )
    assert payload_checksum(definition.model_dump(mode="json")) == (
        "92a8448298489ef1771a6aef3f220c4e89f774040aedb2246a3e818beac0e4f9"
    )


def test_v11_is_appended_without_replacing_default_or_historical_version10() -> None:
    assert acceptance_prompt_definition().instructions == ACCEPTANCE_PROMPT_V1
    assert APPROVED_ACCEPTANCE_PROMPTS[9] == ACCEPTANCE_PROMPT_V10
    assert APPROVED_ACCEPTANCE_PROMPTS[10] == ACCEPTANCE_PROMPT_V11
    assert ACCEPTANCE_PROMPT_V11 in TYPED_ACCEPTANCE_PROMPTS
    assert acceptance_prompt_definition(version=10).instructions == ACCEPTANCE_PROMPT_V10


@pytest.mark.parametrize("version", [True, False, 0, 14, "11", 11.0])
def test_new_prompt_does_not_widen_explicit_version_selection(version: object) -> None:
    with pytest.raises(ValueError, match="version"):
        acceptance_prompt_definition(version=version)  # type: ignore[arg-type]
