"""Real content/authorization algorithms over explicit SQL, IAM, native and object doubles.

These are software tests, not historical production receipts or real model evaluations.
"""

import hashlib
import json
from dataclasses import replace
from functools import partial
from types import MappingProxyType
from typing import Any, cast
from uuid import UUID

import pytest
from gridcrew_application.artifacts import ArtifactDownload, ArtifactObjectStore
from gridcrew_application.evaluation_decision_sources import HistoricalDecisionAnalysis
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.document_tool_dispatches import DocumentToolDispatchDocument
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_contents import EvaluationCaseContentSources
from gridcrew_contracts.evaluation_native import NativeStepFact
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.document_tool_dispatch_models import DocumentToolDispatchRecord
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.evaluation_content_sources import SqlEvaluationContentSources
from gridcrew_persistence.models import ArtifactEvidenceLink
from gridcrew_tool_gateway.agent_contracts import deployed_agent_contracts
from gridcrew_tool_gateway.platform_tools import _inspect_file

from tests.fixtures.m3_evaluation_capabilities import EvaluationCapabilityFixture


class EvaluationContentFixture:
    f: EvaluationCapabilityFixture
    reader: SqlEvaluationContentSources
    byte_reads: int
    analysis_reads: int
    on_bytes: Any
    on_analysis: Any
    uncheckable: bool

    @classmethod
    async def create(
        cls, monkeypatch: pytest.MonkeyPatch, *, document: bool = False
    ) -> "EvaluationContentFixture":
        x = cls()
        x.f = await EvaluationCapabilityFixture.create(monkeypatch, document=document)
        f = x.f
        x.byte_reads = 0
        x.analysis_reads = 0
        x.on_bytes = x.on_analysis = None
        x.uncheckable = False
        # The old metadata-only fixture did not model canonical request keys or raw ownership.
        # Make those explicit locally, without upgrading its claim to a real external send.
        if document:
            dispatch = DocumentToolDispatchDocument.model_validate(
                f.rows[DocumentToolDispatchRecord][0].body
            )
            body = json.loads(f.out.outputs[f.out.child.output_artifact_id][2].content)
            body["request_key"] = dispatch.operation_key
            x.rewrite(f.out.child, body)
            collector = f.base.collector.principal_id
            wire = DocumentTransportDocument.model_validate(f.rows[DocumentTransportRecord][0].body)
            a, v, d = f.out.outputs[wire.raw.artifact_id]
            f.out.outputs[wire.raw.artifact_id] = (a, replace(v, created_by=collector), d)
            next(
                r for r in f.rows[ArtifactEvidenceLink] if r.id == wire.raw_link_id
            ).created_by = collector
        from gridcrew_application import ArtifactRecord
        from gridcrew_application.artifacts import ArtifactVersionRecord

        c = f.base.prepared.request.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        for pin, source in zip(f.base.d.m.references, f.base.d.m.sources, strict=True):
            f.out.outputs[pin.artifact_id] = (
                ArtifactRecord(
                    pin.artifact_id,
                    c.scope.tenant_id,
                    c.scope.organization_id,
                    c.scope.workspace_id,
                    "synthetic-input",
                    "Synthetic input",
                    "active",
                    pin.artifact_version,
                    1,
                ),
                ArtifactVersionRecord(
                    pin.artifact_id,
                    pin.artifact_version,
                    "synthetic/input",
                    pin.checksum,
                    source.size_bytes,
                    source.media_type,
                    "available",
                    "clean",
                    c.actor_principal_id,
                ),
                ArtifactDownload(
                    "input", source.media_type, pin.checksum, source.size_bytes, source.content
                ),
            )
        for identity, (a, v, d) in tuple(f.out.outputs.items()):
            f.out.outputs[identity] = (
                a,
                replace(v, object_key=f"synthetic/{identity}/{v.version}"),
                d,
            )
        load = f.load

        async def current(**kwargs: object):  # type: ignore[no-untyped-def]
            snapshot = await load(**kwargs)
            actions = snapshot.grants[0].actions
            if "employee_release:read" not in f.denied:
                actions = (*actions, "employee_release:read")
            if "artifact:download" not in f.denied:
                actions = (*actions, "artifact:download")
            from gridcrew_application import policy_checksum

            grant = replace(
                snapshot.grants[0],
                actions=actions,
                checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
            )
            return replace(snapshot, grants=(grant,))

        monkeypatch.setattr(f, "load", current)
        monkeypatch.setattr(f, "get_version", x.get_version, raising=False)
        f.artifacts._object_store = cast(ArtifactObjectStore, x)
        x.reader = SqlEvaluationContentSources(
            f.reader, x, deployed_agent_contracts(), partial(_inspect_file, bounded=True)
        )
        return x

    async def read_with_checks(self, subject: Any, native: Any) -> HistoricalDecisionAnalysis:
        self.analysis_reads += 1
        if self.on_analysis:
            self.on_analysis(self.analysis_reads)
        f = self.f
        request = f.base.prepared.request
        checked = await f.base.d.checker.recheck_for_evaluation(
            subject=subject,
            request=request,
            release=f.base.d.m.release,
            response=json.dumps(f.base.d.decision).encode(),
        )
        identity = f.decisions.decisions[0].reference.evidence_id
        return HistoricalDecisionAnalysis(
            f.decisions, MappingProxyType({} if self.uncheckable else {identity: checked})
        )

    async def read(self, subject: Any, native: Any):  # type: ignore[no-untyped-def]
        return self.f.decisions

    async def get_version(self, tenant: UUID, identity: UUID, version: int):  # type: ignore[no-untyped-def]
        _, v, _ = self.f.out.outputs[identity]
        return v if v.version == version else None

    def get_bytes_bounded(self, key: str, bound: int) -> bytes:
        self.byte_reads += 1
        if self.on_bytes:
            self.on_bytes(self.byte_reads)
        data = next(d.content for a, v, d in self.f.out.outputs.values() if v.object_key == key)
        if len(data) > bound:
            raise ValueError("synthetic object exceeds bound")
        return data

    def rewrite(self, row: Any, value: dict[str, object], *, mirror_wire: bool = True) -> None:
        """Coherently change fixture bytes and their SHA graph to test semantic forgery."""
        f = self.f
        content = assembly_bytes(value)
        sha = hashlib.sha256(content).hexdigest()
        a, v, d = f.out.outputs[row.output_artifact_id]
        f.out.outputs[a.id] = (
            a,
            replace(v, checksum=sha, size_bytes=len(content)),
            replace(d, checksum=sha, size_bytes=len(content), content=content),
        )
        doc = CapabilityResultDocument.model_validate(row.body)
        doc = doc.model_copy(update={"output": doc.output.model_copy(update={"checksum": sha})})
        row.body, row.output_checksum = doc.model_dump(mode="json"), sha
        row.checksum = payload_checksum(row.body)
        f.out.evidence[row.evidence_id] = replace(
            f.out.evidence[row.evidence_id], checksum=row.checksum, verification_details=row.body
        )
        transports = [t for t in f.rows.get(DocumentTransportRecord, []) if t.result_id == row.id]
        if mirror_wire and transports:
            t = transports[0]
            proof = DocumentTransportDocument.model_validate(t.body)
            raw_ref = proof.raw.model_copy(update={"checksum": sha})
            a, v, d = f.out.outputs[raw_ref.artifact_id]
            f.out.outputs[a.id] = (
                a,
                replace(v, checksum=sha, size_bytes=len(content)),
                replace(d, checksum=sha, size_bytes=len(content), content=content),
            )
            proof = proof.model_copy(
                update={"raw": raw_ref, "raw_size_bytes": len(content), "output_checksum": sha}
            )
            t.body, t.checksum, t.raw_checksum = (
                proof.model_dump(mode="json"),
                payload_checksum(proof.model_dump(mode="json")),
                sha,
            )
        if row.id == f.out.result.id:
            run = f.native.runs[0]
            activity = run.activities[1]
            fact = activity.fact
            assert isinstance(fact, NativeStepFact) and fact.result is not None
            receipt = fact.result.model_copy(
                update={"output": doc.output, "evidence_checksum": row.checksum}
            )
            activity = activity.model_copy(
                update={"fact": fact.model_copy(update={"result": receipt})}
            )
            f.native = f.native.model_copy(
                update={
                    "runs": (run.model_copy(update={"activities": (run.activities[0], activity)}),)
                }
            )
            from gridcrew_application.evaluation_model_sources import native_model_source_checksum

            f.decisions = f.decisions.model_copy(
                update={
                    "models": f.decisions.models.model_copy(
                        update={"native_source_checksum": native_model_source_checksum(f.native)}
                    )
                }
            )

    async def collect(self) -> EvaluationCaseContentSources:
        return await self.reader.read(self.f.base.collector, self.f.native)
