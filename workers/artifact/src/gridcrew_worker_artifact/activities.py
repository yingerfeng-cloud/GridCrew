"""Artifact Worker activities for the M0 platform smoke path."""

from __future__ import annotations

import asyncio
import hashlib
import json

from gridcrew_contracts import ArtifactProbeInput, ArtifactProbeResult
from gridcrew_object_store import S3ObjectStore, build_object_key
from gridcrew_observability import bind_context, clear_context, get_logger
from gridcrew_temporal_workflows import ARTIFACT_ACTIVITY_NAME
from temporalio import activity
from temporalio.exceptions import ApplicationError

logger = get_logger(__name__)


class ArtifactActivities:
    def __init__(self, object_store: S3ObjectStore, service_name: str) -> None:
        self._object_store = object_store
        self._service_name = service_name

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
