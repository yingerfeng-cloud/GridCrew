"""Historical evaluation composition, independent of live model credentials and permits."""

from gridcrew_application import ArtifactService, AuthorizationService, TaskService
from gridcrew_application.evaluation_model_sources import EvaluationCaseModelSourceService
from gridcrew_application.evaluation_native_sources import EvaluationCaseNativeSourceService
from gridcrew_application.evaluation_run_queries import EvaluationRunQueryService
from gridcrew_config import Settings
from gridcrew_model_gateway.http_transport import encode_chat_payload
from gridcrew_model_gateway.transport_receipt import normalize_transport_receipt
from gridcrew_object_store import S3ObjectStore
from gridcrew_persistence import (
    SqlArtifactStore,
    SqlAuthorizationReader,
    SqlSecurityAuditWriter,
    SqlTaskStore,
)
from gridcrew_persistence.evaluation_model_sources import SqlEvaluationModelSources
from gridcrew_persistence.evaluation_run_queries import SqlEvaluationRunQueries
from gridcrew_temporal_workflows.evaluation_history import TemporalEvaluationHistoryReader
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker
from temporalio.client import Client


def evaluation_model_sources(
    settings: Settings, engine: AsyncEngine, client: Client
) -> EvaluationCaseModelSourceService:
    sessions: async_sessionmaker[AsyncSession] = async_sessionmaker(engine, expire_on_commit=False)
    authorization = AuthorizationService(
        SqlAuthorizationReader.from_engine(engine), SqlSecurityAuditWriter.from_engine(engine)
    )
    tasks = TaskService(
        authorization, SqlTaskStore.from_engine(engine), environment=settings.env.value
    )
    blobs = S3ObjectStore(settings)
    artifacts = ArtifactService(
        authorization,
        SqlArtifactStore.from_engine(engine),
        blobs,
        environment=settings.env.value,
        max_upload_bytes=settings.artifact_max_upload_bytes,
    )
    native = EvaluationCaseNativeSourceService(
        EvaluationRunQueryService(authorization, tasks, SqlEvaluationRunQueries(sessions)),
        tasks,
        TemporalEvaluationHistoryReader(client),
    )
    return EvaluationCaseModelSourceService(
        native,
        SqlEvaluationModelSources(
            sessions,
            authorization,
            tasks,
            artifacts,
            blobs,
            normalize_transport_receipt,
            encode_chat_payload,
            environment=settings.env.value,
        ),
    )
