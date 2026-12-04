"""V17 restores complete proposals; V15/V16 messages keep pre-edit captures."""

import hashlib

import pytest
from gridcrew_application.model_messages import (
    ACCEPTANCE_PROMPT_V17,
    acceptance_prompt_definition,
    acceptance_request_view_version,
)
from gridcrew_domain.assembly import payload_checksum

from tests.test_m3_evaluation_requests_history import compose
from tests.test_m3_prompt_v10 import fixed_identities
from tests.test_m3_prompt_v12_history_compatibility import bound_fixture, repair


def test_v17_requires_complete_decision_and_explicit_same_plan_skill_without_changing_limits() -> (
    None
):
    definition = acceptance_prompt_definition(version=17)
    assert definition.instructions == ACCEPTANCE_PROMPT_V17
    assert definition.instructions.isascii() and len(definition.instructions) < 1100
    assert acceptance_request_view_version(definition) == 5
    for guidance in (
        "complete AgentDecision",
        "never goal_summary/rationale alone",
        "identity,position_reference,disposition",
        "every required field",
        "Nonempty plan (also request_input/request_approval)",
        "selected_skill must copy a full capabilities.reference of a Skill in that plan",
        "never null/omitted",
        "sources.artifact/document/facts/metadata are usable",
        "do not report them missing",
        "One source per parameter",
        "keep every locator",
        "preview>human approval>write",
    ):
        assert guidance in definition.instructions
    fixture, _ = bound_fixture(version=17)
    assert fixture.m.request.max_output_tokens == 2000


@pytest.mark.parametrize(
    "version,instructions_checksum,definition_checksum,original,repaired",
    [
        (
            15,
            "bac2974f3a13149555bff3378b1e48806135666f69c82dec2596c001479721dd",
            "f08f33e787336f5830dcea585c8ebce0cb76c436248ff63362a0afcb387490e3",
            (13886, "7e9627ccc9fa46b20044bd6c08cf5d51247ca7cbc07fdfb61d2cbe2b6b2ff2ab"),
            (14198, "e5bc906dc7cec598b95c5faf80179f368813649240934b757d91eb88243c7a98"),
        ),
        (
            16,
            "da19d14c363cb20b4ce812cc4f0b5690b48afe81632d961cf7baee79ba55335b",
            "ebb852ab8819f344515cae93c2ff0271781c4705cad1dcc89478b85e32ef8574",
            (14131, "2b7c49f921058b3903aad8c360fd30737dbef4fe706db05174103bc0a9564484"),
            (14443, "c69728d18bb81031d366211de729e07d926cd9a0cfdbaac9606d6f10e6c72e96"),
        ),
    ],
)
def test_v15_v16_instruction_pins_and_complete_message_bytes_keep_pre_edit_goldens(
    monkeypatch: pytest.MonkeyPatch,
    version: int,
    instructions_checksum: str,
    definition_checksum: str,
    original: tuple[int, str],
    repaired: tuple[int, str],
) -> None:
    fixed_identities(monkeypatch)
    definition = acceptance_prompt_definition(version=version)
    assert hashlib.sha256(definition.instructions.encode()).hexdigest() == instructions_checksum
    assert payload_checksum(definition.model_dump(mode="json")) == definition_checksum
    fixture, approved = bound_fixture(version=version)
    raw = compose(fixture, approved)
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == original
    raw = repair(raw)
    assert (len(raw), hashlib.sha256(raw).hexdigest()) == repaired
