"""Bind each scored round to its source material and retain the current reader's own proof."""

from collections.abc import Sequence
from uuid import UUID

from gridcrew_contracts.evaluation_adjudications import EvaluationCaseJudgment
from gridcrew_contracts.evaluation_privacy_witness import PrivacyCurrentSourceRead
from gridcrew_contracts.evaluation_results import ResultRoundChecksums
from gridcrew_domain.assembly import payload_checksum

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_privacy_witness import VerifiedPrivacyCase


class EvaluationResultSources:
    """One authenticated observation. Only the verified privacy reader can supply its originals."""

    def __init__(self) -> None:
        self._objects: dict[int, dict[tuple[UUID, int, UUID], PrivacyCurrentSourceRead]] = {}
        self._witnesses: dict[UUID, str] = {}
        self._rounds: dict[int, str] = {}

    def observe(self, case: EvaluationCaseJudgment, verified: VerifiedPrivacyCase | None) -> None:
        ref = case.privacy_reference
        if ref is None:
            return
        if (
            not isinstance(verified, VerifiedPrivacyCase)
            or ref.binding != verified.witness.binding
            or ref.witness_checksum != verified.witness.source_checksum
            or ref.current_read_count != len(verified.witness.current_reads)
        ):
            raise InvalidMutation("Round proof requires its complete verified privacy witness")
        if self._witnesses.setdefault(case.task_id, ref.witness_checksum) != ref.witness_checksum:
            raise InvalidMutation("Privacy witness changed within one authenticated observation")
        objects = self._objects.setdefault(case.round_number, {})
        for read in verified.witness.current_reads:
            key = (read.artifact_id, read.artifact_version, read.evidence_id)
            prior = objects.setdefault(key, read)
            if prior is not read and prior != read:
                raise InvalidMutation("Protected metadata or read authorization changed in a round")

    def finish_round(self, number: int, cases: Sequence[EvaluationCaseJudgment]) -> str | None:
        objects = self._objects.get(number)
        if not objects:
            return None
        if len(cases) != 60 or any(
            case.round_number != number
            or case.privacy_reference is None
            or self._witnesses.get(case.task_id) != case.privacy_reference.witness_checksum
            for case in cases
        ):
            return None
        # Each case's archives_checksum binds the complete ordered membership. Each distinct
        # member below binds the original bytes and *both* metadata records. Only the two
        # digests containing the reader's own live IAM checks differ between authorized readers.
        material = {
            "cases": [
                case.model_dump(
                    mode="json",
                    exclude={"privacy_reference": {"witness_checksum", "current_reads_checksum"}},
                )
                for case in cases
            ],
            "objects": [
                objects[key].model_dump(mode="json", exclude={"authorization_checksum"})
                for key in sorted(objects)
            ],
        }
        digest = payload_checksum(material)
        if self._rounds.setdefault(number, digest) != digest:
            raise InvalidMutation("Round source material changed within its authorized observation")
        return digest

    @property
    def checksums(self) -> ResultRoundChecksums | None:
        if len(self._rounds) != 3:
            return None
        return self._rounds[1], self._rounds[2], self._rounds[3]

    @property
    def reader_proof_checksum(self) -> str | None:
        if self.checksums is None:
            return None
        return payload_checksum(
            [(str(task), self._witnesses[task]) for task in sorted(self._witnesses)]
        )
