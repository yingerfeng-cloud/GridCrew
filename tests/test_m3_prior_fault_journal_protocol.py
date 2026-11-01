"""Application/Gateway fingerprints stay equal without an application adapter import."""

from gridcrew_application.evaluation_prior_fault_inputs import (
    prior_fault_journal_authority_checksum,
)
from gridcrew_tool_gateway.service_journals import journal_verifier_checksum


def test_prior_input_protocol_fingerprint_matches_the_deployed_journal_gateway() -> None:
    assert prior_fault_journal_authority_checksum() == journal_verifier_checksum()
