"""One protected sealed-source composition for read-only API and Evaluation Worker."""

from typing import Any

from gridcrew_application.evaluation_privacy_sealed_sources import (
    SealedPrivacySupplementReader,
    SealedRuntimeSourceReader,
)
from gridcrew_application.evaluation_privacy_witness import (
    EvaluationPrivacyWitnessService,
    ProtectedPrivacyArchiveReader,
    ProtectedPrivacyIndexReader,
)


def sealed_privacy_sources(
    *,
    artifacts: Any,
    index: Any,
    queries: Any,
    native: Any,
    contents: Any,
    host_decoder: Any,
    environment: str,
) -> tuple[EvaluationPrivacyWitnessService, SealedRuntimeSourceReader]:
    archive_reader = ProtectedPrivacyArchiveReader(artifacts)
    sealed = SealedRuntimeSourceReader(
        ProtectedPrivacyIndexReader(index, artifacts), archive_reader
    )
    sources = SealedPrivacySupplementReader(
        sealed, queries, native, contents, artifacts, host_decoder, environment=environment
    )
    return EvaluationPrivacyWitnessService(sources, archive_reader, environment=environment), sealed
