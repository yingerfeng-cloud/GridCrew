"""Compose the existing scoped Dataset/Artifact readers for captured diagnostic facts."""

from gridcrew_application import ArtifactService, AuthorizationService, PlatformService
from gridcrew_application.connector_environments import ConnectorEnvironmentService
from gridcrew_application.evaluation_datasets import EvaluationDatasetService
from gridcrew_application.evaluation_sources import EvaluationSourceReader
from gridcrew_application.prior_fault_observations import (
    PriorFaultObservationService,
    PriorFaultSource,
)
from sqlalchemy.ext.asyncio import AsyncEngine

from gridcrew_persistence.evaluation_datasets import SqlEvaluationDatasetStore
from gridcrew_persistence.evaluation_sources import SqlEvaluationSourceProofStore
from gridcrew_persistence.prior_fault_observations import SqlPriorFaultStore


def prior_fault_reader_from_engine(
    engine: AsyncEngine,
    source: PriorFaultSource,
    authorization: AuthorizationService,
    artifacts: ArtifactService,
    platform: PlatformService,
    environments: ConnectorEnvironmentService,
) -> PriorFaultObservationService:
    datasets = EvaluationDatasetService(
        authorization,
        platform,
        EvaluationSourceReader(
            SqlEvaluationSourceProofStore.from_engine(engine), artifacts, environments
        ),
        SqlEvaluationDatasetStore.from_engine(engine),
    )
    return PriorFaultObservationService(
        source, SqlPriorFaultStore.from_engine(engine), artifacts, datasets
    )
