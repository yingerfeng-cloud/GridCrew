"""One protected sealed-source composition for read-only API and Evaluation Worker."""

from typing import Any

from gridcrew_application.evaluation_history_wire import EvaluationHistoryWire
from gridcrew_application.evaluation_privacy_sealed_sources import (
    SealedPrivacySupplementReader,
    SealedRuntimeSourceReader,
)
from gridcrew_application.evaluation_privacy_witness import (
    EvaluationPrivacyWitnessService,
    ProtectedPrivacyArchiveReader,
    ProtectedPrivacyIndexReader,
)


def sealed_runtime_reader(artifacts: Any, index: Any) -> SealedRuntimeSourceReader:
    return SealedRuntimeSourceReader(
        ProtectedPrivacyIndexReader(index, artifacts), ProtectedPrivacyArchiveReader(artifacts)
    )


def sealed_privacy_sources(
    *,
    artifacts: Any,
    index: Any,
    queries: Any,
    native: Any,
    contents: Any,
    deliveries: Any = None,
    host_decoder: Any,
    wire: EvaluationHistoryWire,
    environment: str,
) -> tuple[EvaluationPrivacyWitnessService, SealedRuntimeSourceReader]:
    sealed = sealed_runtime_reader(artifacts, index)
    sources = SealedPrivacySupplementReader(
        sealed,
        queries,
        native,
        contents,
        artifacts,
        host_decoder,
        wire=wire,
        environment=environment,
        deliveries=deliveries,
    )
    return EvaluationPrivacyWitnessService(
        sources, sealed._archives, environment=environment
    ), sealed
