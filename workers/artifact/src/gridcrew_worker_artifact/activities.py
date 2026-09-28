"""Artifact Worker activities for the M0 platform smoke path."""

from __future__ import annotations

import asyncio
import hashlib
import json
from typing import Any

from gridcrew_application import InvalidMutation, ResourceConflict, ResourceNotFound
from gridcrew_contracts import (
    ArtifactProbeInput,
    ArtifactProbeResult,
    CommitApprovedTaskInput,
    InspectTaskArtifactResult,
    StageTaskArtifactResult,
    TaskWorkflowInput,
)
from gridcrew_object_store import S3ObjectStore, build_object_key
from gridcrew_observability import bind_context, clear_context, get_logger
from gridcrew_persistence import SqlTaskActivityStore
from gridcrew_temporal_workflows import (
    ARTIFACT_ACTIVITY_NAME,
    TASK_COMMIT_APPROVED_ACTIVITY_NAME,
    TASK_INSPECT_ARTIFACT_ACTIVITY_NAME,
    TASK_STAGE_ARTIFACT_ACTIVITY_NAME,
)
from temporalio import activity
from temporalio.exceptions import ApplicationError

logger = get_logger(__name__)


class ArtifactActivities:
    def __init__(
        self,
        object_store: S3ObjectStore,
        service_name: str,
        task_store: SqlTaskActivityStore | None = None,
        *,
        environment: str = "development",
    ) -> None:
        self._object_store = object_store
        self._service_name = service_name
        self._task_store = task_store
        self._environment = environment

    @activity.defn(name=ARTIFACT_ACTIVITY_NAME)
    async def round_trip_object(self, request: ArtifactProbeInput) -> ArtifactProbeResult:
        bind_context(correlation_id=request.correlation_id, trace_id=request.trace_id)
        key = build_object_key(f"system/smoke/{request.request_id}/payload.json")
        payload = json.dumps(
            {
                "environment": request.environment,
                "request_id": request.request_id,
                "correlation_id": request.correlation_id,
                "trace_id": request.trace_id,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
        expected_checksum = hashlib.sha256(payload).hexdigest()
        uploaded = False
        try:
            activity.heartbeat({"phase": "s3-write", "key": key})
            await asyncio.to_thread(self._object_store.put_json, key, payload)
            uploaded = True
            activity.heartbeat({"phase": "s3-read", "key": key})
            stored_payload = await asyncio.to_thread(self._object_store.get_bytes, key)
            actual_checksum = hashlib.sha256(stored_payload).hexdigest()
            if actual_checksum != expected_checksum:
                raise ApplicationError(
                    "Object round-trip checksum mismatch",
                    type="GridCrewChecksumMismatch",
                    non_retryable=True,
                )
            logger.info("smoke_artifact_round_trip_completed", object_key=key)
            return ArtifactProbeResult(
                object_store_status="ok",
                checksum_verified=True,
                checksum_sha256=expected_checksum,
                object_key=key,
                worker_service_name=self._service_name,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
        except ApplicationError:
            raise
        except Exception as error:
            raise ApplicationError(
                "S3-compatible object round-trip failed",
                type="GridCrewObjectStoreUnavailable",
                non_retryable=False,
            ) from error
        finally:
            if uploaded:
                await asyncio.to_thread(self._object_store.delete, key)
            clear_context()

    @activity.defn(name=TASK_INSPECT_ARTIFACT_ACTIVITY_NAME)
    async def inspect_task_artifact(self, request: TaskWorkflowInput) -> InspectTaskArtifactResult:
        if self._task_store is None:
            raise ApplicationError(
                "Task Activity persistence is unavailable",
                type="GridCrewTaskArtifactUnavailable",
                non_retryable=False,
            )
        info = activity.info()
        if info.workflow_id is None or info.workflow_run_id is None:
            raise ApplicationError(
                "Activity has no Workflow identity",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        bind_context(correlation_id=request.correlation_id, trace_id=request.trace_id)
        try:
            activity.heartbeat({"phase": "load-input", "task_id": str(request.task_id)})
            source = await self._task_store.load_inspection(
                request,
                namespace=info.workflow_namespace or info.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
            )
            if source.approval_required:
                raise ApplicationError(
                    "Approval-gated task cannot use immediate delivery",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            if source.existing_result is not None:
                return source.existing_result
            activity.heartbeat({"phase": "read-source", "operation_id": str(source.operation_id)})
            content = await asyncio.to_thread(self._object_store.get_bytes, source.object_key)
            actual_checksum = hashlib.sha256(content).hexdigest()
            if actual_checksum != source.checksum or len(content) != source.size_bytes:
                raise ApplicationError(
                    "Persisted ArtifactVersion does not match stored bytes",
                    type="GridCrewChecksumMismatch",
                    non_retryable=True,
                )
            content_summary = _content_summary(source.media_type, content)
            output_payload: dict[str, Any] = {
                "source_checksum": source.checksum,
                "byte_count": source.size_bytes,
                "content_summary": content_summary,
            }
            output = json.dumps(
                output_payload,
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
            output_checksum = hashlib.sha256(output).hexdigest()
            output_key = build_object_key(
                f"artifacts/task-{request.task_id.hex}/verification-result-v1.json",
                environment=self._environment,
                tenant_id=str(request.tenant_id),
            )
            activity.heartbeat({"phase": "write-result", "operation_id": str(source.operation_id)})
            await asyncio.to_thread(
                self._object_store.put_bytes,
                output_key,
                output,
                media_type="application/json",
                checksum=output_checksum,
            )
            stored = await asyncio.to_thread(self._object_store.head, output_key)
            if (
                stored.size_bytes != len(output)
                or stored.media_type != "application/json"
                or stored.checksum != output_checksum
            ):
                raise ApplicationError(
                    "Output Artifact bytes could not be verified",
                    type="GridCrewChecksumMismatch",
                    non_retryable=True,
                )
            activity.heartbeat({"phase": "commit-result", "operation_id": str(source.operation_id)})
            return await self._task_store.commit_inspection(
                request,
                namespace=info.workflow_namespace or info.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
                source=source,
                output_object_key=output_key,
                output_checksum=output_checksum,
                output_size_bytes=len(output),
                content_summary=content_summary,
            )
        except ApplicationError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ApplicationError(
                "Artifact content does not match its media type",
                type="GridCrewUnsupportedMediaType",
                non_retryable=True,
            ) from error
        except (InvalidMutation, ResourceConflict, ResourceNotFound) as error:
            raise _task_fact_error(error) from error
        except Exception as error:
            raise ApplicationError(
                "Task Artifact Activity failed",
                type="GridCrewTaskArtifactUnavailable",
                non_retryable=False,
            ) from error
        finally:
            clear_context()

    @activity.defn(name=TASK_STAGE_ARTIFACT_ACTIVITY_NAME)
    async def stage_task_artifact(self, request: TaskWorkflowInput) -> StageTaskArtifactResult:
        """Inspect real bytes without creating a deliverable before human approval."""

        if self._task_store is None:
            raise ApplicationError(
                "Task Activity persistence is unavailable",
                type="GridCrewTaskArtifactUnavailable",
                non_retryable=False,
            )
        info = activity.info()
        if info.workflow_id is None or info.workflow_run_id is None:
            raise ApplicationError(
                "Activity has no Workflow identity",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        bind_context(correlation_id=request.correlation_id, trace_id=request.trace_id)
        try:
            activity.heartbeat({"phase": "load-approval-input", "task_id": str(request.task_id)})
            source = await self._task_store.load_inspection(
                request,
                namespace=info.workflow_namespace or info.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
            )
            if not source.approval_required or source.existing_result is not None:
                raise ApplicationError(
                    "Approval stage does not match the Task lifecycle",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            activity.heartbeat({"phase": "read-approval-input", "task_id": str(request.task_id)})
            content = await asyncio.to_thread(self._object_store.get_bytes, source.object_key)
            if (
                hashlib.sha256(content).hexdigest() != source.checksum
                or len(content) != source.size_bytes
            ):
                raise ApplicationError(
                    "Persisted ArtifactVersion does not match stored bytes",
                    type="GridCrewChecksumMismatch",
                    non_retryable=True,
                )
            summary = _content_summary(source.media_type, content)
            output = json.dumps(
                {
                    "source_checksum": source.checksum,
                    "byte_count": source.size_bytes,
                    "content_summary": summary,
                },
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
            return StageTaskArtifactResult(
                task_id=request.task_id,
                source_checksum=source.checksum,
                output_checksum=hashlib.sha256(output).hexdigest(),
                output_size_bytes=len(output),
                byte_count=source.size_bytes,
                content_summary=summary,
            )
        except ApplicationError:
            raise
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ApplicationError(
                "Artifact content does not match its media type",
                type="GridCrewUnsupportedMediaType",
                non_retryable=True,
            ) from error
        except (InvalidMutation, ResourceConflict, ResourceNotFound) as error:
            raise _task_fact_error(error) from error
        except Exception as error:
            raise ApplicationError(
                "Task approval stage failed",
                type="GridCrewTaskArtifactUnavailable",
                non_retryable=False,
            ) from error
        finally:
            clear_context()

    @activity.defn(name=TASK_COMMIT_APPROVED_ACTIVITY_NAME)
    async def commit_approved_task(
        self, payload: CommitApprovedTaskInput
    ) -> InspectTaskArtifactResult:
        """Re-read and commit exact approved bytes only after server-side reauthorization."""

        if self._task_store is None:
            raise ApplicationError(
                "Task Activity persistence is unavailable",
                type="GridCrewTaskArtifactUnavailable",
                non_retryable=False,
            )
        info = activity.info()
        if info.workflow_id is None or info.workflow_run_id is None:
            raise ApplicationError(
                "Activity has no Workflow identity",
                type="GridCrewInvalidTaskFact",
                non_retryable=True,
            )
        request = payload.request
        stage = payload.stage
        approval = payload.approval
        bind_context(correlation_id=request.correlation_id, trace_id=request.trace_id)
        try:
            activity.heartbeat({"phase": "load-approved-input", "task_id": str(request.task_id)})
            source = await self._task_store.load_inspection(
                request,
                namespace=info.workflow_namespace or info.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
            )
            if not source.approval_required:
                raise ApplicationError(
                    "Approved commit targets an ungated Task",
                    type="GridCrewInvalidTaskFact",
                    non_retryable=True,
                )
            if source.existing_result is not None:
                return source.existing_result
            activity.heartbeat({"phase": "verify-approved-bytes", "task_id": str(request.task_id)})
            content = await asyncio.to_thread(self._object_store.get_bytes, source.object_key)
            if (
                hashlib.sha256(content).hexdigest() != source.checksum
                or len(content) != source.size_bytes
            ):
                raise ApplicationError(
                    "Persisted ArtifactVersion does not match stored bytes",
                    type="GridCrewChecksumMismatch",
                    non_retryable=True,
                )
            summary = _content_summary(source.media_type, content)
            output = json.dumps(
                {
                    "source_checksum": source.checksum,
                    "byte_count": source.size_bytes,
                    "content_summary": summary,
                },
                ensure_ascii=True,
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
            output_checksum = hashlib.sha256(output).hexdigest()
            if (
                stage.task_id != request.task_id
                or stage.source_checksum != source.checksum
                or stage.byte_count != source.size_bytes
                or stage.content_summary != summary
                or stage.output_checksum != output_checksum
                or stage.output_size_bytes != len(output)
            ):
                raise ApplicationError(
                    "Approved result differs from the staged result",
                    type="GridCrewChecksumMismatch",
                    non_retryable=True,
                )
            if approval.conditions is not None and (
                (
                    approval.conditions.require_source_checksum is not None
                    and approval.conditions.require_source_checksum != source.checksum
                )
                or (
                    approval.conditions.max_output_bytes is not None
                    and len(output) > approval.conditions.max_output_bytes
                )
            ):
                raise ApplicationError(
                    "Approval condition was not satisfied",
                    type="GridCrewAuthorizationDenied",
                    non_retryable=True,
                )
            output_key = build_object_key(
                f"artifacts/task-{request.task_id.hex}/verification-result-v1.json",
                environment=self._environment,
                tenant_id=str(request.tenant_id),
            )
            await self._task_store.authorize_approved_write(
                request,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
                source=source,
                approved=approval,
                stage=stage,
                output_checksum=output_checksum,
                output_size_bytes=len(output),
            )
            activity.heartbeat({"phase": "write-approved-result", "task_id": str(request.task_id)})
            await asyncio.to_thread(
                self._object_store.put_bytes,
                output_key,
                output,
                media_type="application/json",
                checksum=output_checksum,
            )
            stored = await asyncio.to_thread(self._object_store.head, output_key)
            if (
                stored.size_bytes != len(output)
                or stored.media_type != "application/json"
                or stored.checksum != output_checksum
            ):
                raise ApplicationError(
                    "Approved output bytes could not be verified",
                    type="GridCrewChecksumMismatch",
                    non_retryable=True,
                )
            activity.heartbeat({"phase": "commit-approved-result", "task_id": str(request.task_id)})
            return await self._task_store.commit_inspection(
                request,
                namespace=info.workflow_namespace or info.namespace,
                workflow_id=info.workflow_id,
                run_id=info.workflow_run_id,
                source=source,
                output_object_key=output_key,
                output_checksum=output_checksum,
                output_size_bytes=len(output),
                content_summary=summary,
                approved=approval,
                stage=stage,
            )
        except ApplicationError:
            raise
        except InvalidMutation as error:
            raise ApplicationError(
                "Approved Task authority or evidence is invalid",
                type="GridCrewAuthorizationDenied",
                non_retryable=True,
            ) from error
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise ApplicationError(
                "Artifact content does not match its media type",
                type="GridCrewUnsupportedMediaType",
                non_retryable=True,
            ) from error
        except (ResourceConflict, ResourceNotFound) as error:
            raise _task_fact_error(error) from error
        except Exception as error:
            raise ApplicationError(
                "Approved Task Artifact Activity failed",
                type="GridCrewTaskArtifactUnavailable",
                non_retryable=False,
            ) from error
        finally:
            clear_context()


def _task_fact_error(error: Exception) -> ApplicationError:
    return ApplicationError(
        "Task Artifact fact or authority is invalid",
        type="GridCrewInvalidTaskFact",
        non_retryable=True,
    )


def _content_summary(media_type: str, content: bytes) -> dict[str, object]:
    if media_type == "text/plain":
        text = content.decode("utf-8")
        return {
            "kind": "text",
            "character_count": len(text),
            "line_count": len(text.splitlines()),
            "word_count": len(text.split()),
        }
    if media_type == "application/json":
        value = json.loads(content.decode("utf-8"))
        if isinstance(value, dict):
            return {
                "kind": "json_object",
                "top_level_key_count": len(value),
                "top_level_keys": sorted(str(key) for key in value),
            }
        if isinstance(value, list):
            return {"kind": "json_array", "item_count": len(value)}
        return {"kind": "json_scalar", "value_type": type(value).__name__}
    if media_type == "application/pdf" and content.startswith(b"%PDF-"):
        return {
            "kind": "pdf",
            "page_marker_count": content.count(b"/Type /Page"),
            "eof_marker_present": b"%%EOF" in content[-1024:],
        }
    raise ApplicationError(
        "Artifact media type is not supported by the verifier",
        type="GridCrewUnsupportedMediaType",
        non_retryable=True,
    )
