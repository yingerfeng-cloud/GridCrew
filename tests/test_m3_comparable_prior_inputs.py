"""Independent prior captures over declared software ports; no live model/DB qualification."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import ArtifactService, AuthorizationDenied, InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_comparison_inputs import (
    CheckedComparisonPriorInputs,
    ComparisonPriorInputsReader,
    checked_comparison_cases,
)
from gridcrew_application.evaluation_comparisons import (
    ComparisonSources,
    EvaluationComparisonService,
    compare_original_results,
    conditions,
)
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_prior_fault_inputs import EvaluationPriorFaultInputs
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_application.prior_fault_observations import PriorFaultCapture
from gridcrew_contracts.assembly import PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.prior_fault_records import CapturePriorFaultRequestV1
from gridcrew_domain.assembly import payload_checksum

from tests.fixtures.m3_evaluation_comparisons import (
    ComparisonReadPort,
    rebind,
    result_view,
    source_pair,
)
from tests.test_m3_prior_fault_producer import DatasetsPort, producer

BUSINESS_TIME = datetime(2026, 10, 24, tzinfo=UTC)


async def cohort(
    monkeypatch: pytest.MonkeyPatch,
    source: ComparisonSources,
    *,
    business_time: datetime = BUSINESS_TIME,
    expected_checksum: str = "b" * 64,
) -> tuple[Any, Any]:
    snapshot = source.dataset.snapshot.model_copy(
        update={
            "schema_version": 2,
            "request_manifest": synthetic_request_manifest(version=3),
        }
    )
    dataset = source.dataset.model_copy(update={"snapshot": snapshot})
    source = rebind(replace(source, dataset=dataset))
    r, d = source.run.snapshot, source.dataset
    values: dict[str, Any] = {}
    goal_bytes: dict[Any, ArtifactDownload] = {}
    cases = []
    all_cases = {c.case_id: c for c in evaluation_preset().cases}
    for case in r.cases:
        original = all_cases[case.case_id]
        prior = None
        if original.slice == "tool_failure":
            f = producer(monkeypatch)
            f.service._datasets = DatasetsPort(d)
            f.source.scope = f.artifacts.scope = r.scope
            # The existing SourcePort creates physical-clock observations/journals;
            # this wrapper models stable stored business time, preserving all their bytes/pins.
            old_probe = f.source.probe

            async def stable_probe(subject: Any, request: Any, probe: Any = old_probe) -> Any:
                capture = await probe(subject, request)
                fault = capture.observation.fault_response.model_copy(
                    update={"data_time": business_time}
                )
                raw = assembly_bytes(fault.model_dump(mode="json"))
                observation = capture.observation.model_copy(
                    update={
                        "fault_response": fault,
                        "response_sha256": hashlib.sha256(raw).hexdigest(),
                        "response_bytes": len(raw),
                    }
                )
                return PriorFaultCapture(observation, raw)

            f.source.probe = stable_probe
            request = f.request.model_dump(mode="json")
            request.update(
                scope=r.scope.model_dump(mode="json"),
                dataset=r.dataset.model_dump(mode="json"),
                case_id=case.case_id,
            )
            request["probe"]["read"]["operation_key"] = "unit.prior." + uuid4().hex
            request["probe"]["read"]["input"]["expected_checksum"] = expected_checksum
            for ref in (
                request["probe"]["tool"],
                request["probe"]["read"]["connector"],
                request["probe"]["read"]["environment"],
            ):
                ref["scope"] = r.scope.model_dump(mode="json")
            f.request = CapturePriorFaultRequestV1.model_validate(request)
            await f.service.capture(f.subject, f.request)
            prior = await f.service.prepare_case(f.subject, d, case.case_id)
            values[case.case_id] = f
        payload = case_input_for_dataset(d.snapshot, d.checksum, original, prior_fault_input=prior)
        ref = PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum=payload.checksum)
        cases.append(case.model_copy(update={"goal_input": ref}))
        goal_bytes[ref.artifact_id] = ArtifactDownload(
            "unit-goal",
            payload.media_type,
            payload.checksum,
            len(payload.content),
            payload.content,
        )
        if prior is not None:
            await values[case.case_id].service.bind_case(
                values[case.case_id].subject, d, case.case_id, ref, prior
            )
    source = rebind(
        replace(
            source, run=replace(source.run, snapshot=r.model_copy(update={"cases": tuple(cases)}))
        )
    )

    class Authority:
        async def read_case(
            self, subject: Any, dataset: Any, case_id: str, goal: Any, *, historical: bool = False
        ) -> Any:
            assert historical
            f = values[case_id]
            return await f.service.read_case(subject, dataset, case_id, goal, historical=True)

    class Goals:
        async def download_bounded(
            self, _subject: Any, identity: Any, version: int, *, max_bytes: int
        ) -> ArtifactDownload:
            assert version == 1 and max_bytes == 65536
            return goal_bytes[identity]

    authority, goals = Authority(), Goals()
    reader = ComparisonPriorInputsReader(
        cast(ArtifactService, goals), cast(EvaluationPriorFaultInputs, authority)
    )
    proof = await reader.read(next(iter(values.values())).subject, source.run, source.dataset)
    return replace(source, prior_inputs=proof), SimpleNamespace(
        reader=reader, values=values, goals=goal_bytes, subject=next(iter(values.values())).subject
    )


async def pair(monkeypatch: pytest.MonkeyPatch) -> tuple[Any, Any, Any, Any]:
    a, b, _ = source_pair()
    a, pa = await cohort(monkeypatch, a)
    b, pb = await cohort(monkeypatch, b)
    return a, b, pa, pb


async def test_independent_actual_byte_envelopes_compare_only_after_full_authorized_recompile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b, pa, _pb = await pair(monkeypatch)
    assert a.run.snapshot.scope.workspace_id != b.run.snapshot.scope.workspace_id
    for case_id in pa.values:
        x = next(c for c in a.run.snapshot.cases if c.case_id == case_id)
        y = next(c for c in b.run.snapshot.cases if c.case_id == case_id)
        assert x.goal_input.checksum != y.goal_input.checksum
    assert conditions(a) == conditions(b)
    result = compare_original_results(a, b, result_view(a), result_view(b))
    proof = result.prior_input_equivalence
    assert proof is not None and len(proof.baseline) == len(proof.candidate) == 3
    assert {x.response_sha256 for x in proof.baseline}.isdisjoint(
        x.response_sha256 for x in proof.candidate
    )
    assert all(x.business_data_time == BUSINESS_TIME for x in (*proof.baseline, *proof.candidate))
    assert len(result.cases) == 180 and len(result.rounds) == 3


@pytest.mark.parametrize(
    "damage",
    [
        "missing",
        "partial",
        "copied_run",
        "goal_bytes",
        "archive_bytes",
        "scope",
        "business_time",
        "unknown",
        "extra_journal",
        "normal_goal",
        "fixture_time",
        "policy",
        "environment",
        "rules",
    ],
)
async def test_unverified_or_semantically_changed_inputs_cannot_compare(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    a, b, _, _ = await pair(monkeypatch)
    assert b.prior_inputs is not None
    proof = b.prior_inputs
    if damage == "missing":
        b = replace(b, prior_inputs=None)
    elif damage == "partial":
        b = replace(b, prior_inputs=replace(proof, cases=proof.cases[:2]))
    elif damage == "copied_run":
        b = replace(b, prior_inputs=a.prior_inputs)
    elif damage in {"normal_goal", "fixture_time", "policy", "environment", "rules"}:
        if damage == "normal_goal":
            rows = list(b.run.snapshot.cases)
            rows[0] = rows[0].model_copy(
                update={"goal_input": rows[0].goal_input.model_copy(update={"checksum": "f" * 64})}
            )
            b = replace(
                b,
                run=replace(
                    b.run, snapshot=b.run.snapshot.model_copy(update={"cases": tuple(rows)})
                ),
            )
        elif damage == "fixture_time":
            from datetime import timedelta

            fixtures = list(b.dataset.snapshot.fixtures)
            fixtures[0] = fixtures[0].model_copy(
                update={"data_time": fixtures[0].data_time + timedelta(seconds=1)}
            )
            b = replace(
                b,
                dataset=b.dataset.model_copy(
                    update={
                        "snapshot": b.dataset.snapshot.model_copy(
                            update={"fixtures": tuple(fixtures)}
                        )
                    }
                ),
            )
        else:
            definition = b.suite.snapshot.definition
            if damage == "policy":
                definition = definition.model_copy(
                    update={
                        "model_policy": definition.model_policy.model_copy(
                            update={"checksum": "f" * 64}
                        )
                    }
                )
            if damage == "environment":
                definition = definition.model_copy(update={"environments": ()})
            suite = b.suite.snapshot.model_copy(update={"definition": definition})
            if damage == "rules":
                suite = suite.model_copy(
                    update={"rules": suite.rules.model_copy(update={"decision_p95_seconds": 29})}
                )
            b = replace(b, suite=b.suite.model_copy(update={"snapshot": suite}))
    else:
        item = proof.cases[0]
        if damage == "goal_bytes":
            item = replace(item, download=replace(item.download, content=b"{}"))
        else:
            import json

            archive = json.loads(item.prior.content)
            if damage == "archive_bytes":
                changed = replace(
                    item.prior,
                    content=b"{}",
                    artifact=item.prior.artifact.model_copy(
                        update={"checksum": hashlib.sha256(b"{}").hexdigest()}
                    ),
                )
            else:
                if damage == "scope":
                    archive["intent"]["request"]["scope"]["workspace_id"] = str(uuid4())
                elif damage == "business_time":
                    archive["observation"]["fault_response"]["data_time"] = "2026-10-25T00:00:00Z"
                elif damage == "unknown":
                    archive["observation"]["outcome"] = "unknown"
                else:
                    closing = json.loads(archive["closing_raw"])
                    closing["document_entries"].append(closing["document_entries"][0])
                    archive["closing_raw"] = json.dumps(closing)
                raw = assembly_bytes(archive)
                changed = replace(
                    item.prior,
                    content=raw,
                    artifact=item.prior.artifact.model_copy(
                        update={"checksum": hashlib.sha256(raw).hexdigest()}
                    ),
                )
            item = replace(item, prior=changed)
        b = replace(b, prior_inputs=replace(proof, cases=(item, *proof.cases[1:])))
    with pytest.raises((InvalidMutation, ValueError)):
        compare_original_results(a, b, result_view(a), result_view(b))


async def test_current_permission_revocation_and_service_recheck_reject(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b, pa, pb = await pair(monkeypatch)
    first = next(iter(pb.values.values()))
    first.source.denied = True
    with pytest.raises(AuthorizationDenied):
        await pb.reader.read(pb.subject, b.run, b.dataset)
    first.source.denied = False
    # The service must read all three protected archives twice, before conditions and before return.
    f = source_pair()[2]
    port = cast(Any, ComparisonReadPort())
    port.sources = {s.run.snapshot.run_id: replace(s, prior_inputs=None) for s in (a, b)}
    port.views = {s.run.snapshot.run_id: result_view(s) for s in (a, b)}
    calls = []

    async def read_proof(subject: Any, source: ComparisonSources) -> CheckedComparisonPriorInputs:
        calls.append(source.run.snapshot.run_id)
        p = pa if source.run.snapshot.run_id == a.run.snapshot.run_id else pb
        value = await p.reader.read(subject, source.run, source.dataset)
        assert isinstance(value, CheckedComparisonPriorInputs)
        return value

    port.read_comparison_inputs = read_proof
    await EvaluationComparisonService(port).compare(
        f.subject,
        a.run.snapshot.run_id,
        result_view(a).receipt.document.result_id,
        b.run.snapshot.run_id,
        result_view(b).receipt.document.result_id,
    )
    assert len(calls) == 4


@pytest.mark.parametrize("change", ["business_time", "document_checksum"])
async def test_valid_independent_prior_with_different_business_facts_is_not_equivalent(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    from datetime import timedelta

    old, new, _ = source_pair()
    a, _ = await cohort(monkeypatch, old)
    b, _ = await cohort(
        monkeypatch,
        new,
        business_time=BUSINESS_TIME + timedelta(seconds=1)
        if change == "business_time"
        else BUSINESS_TIME,
        expected_checksum="f" * 64 if change == "document_checksum" else "b" * 64,
    )
    assert checked_comparison_cases(b.run, b.dataset, b.prior_inputs)
    assert conditions(a)[:2] == conditions(b)[:2]
    assert conditions(a)[2] != conditions(b)[2]
    with pytest.raises(InvalidMutation, match="equivalent"):
        compare_original_results(a, b, result_view(a), result_view(b))


async def test_uploaded_report_labels_and_missing_reader_never_enable_v3_comparison(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a, b, _pa, _pb = await pair(monkeypatch)
    port = cast(Any, ComparisonReadPort())
    port.sources = {s.run.snapshot.run_id: replace(s, prior_inputs=None) for s in (a, b)}
    port.views = {s.run.snapshot.run_id: result_view(s) for s in (a, b)}
    ids = (
        a.run.snapshot.run_id,
        result_view(a).receipt.document.result_id,
        b.run.snapshot.run_id,
        result_view(b).receipt.document.result_id,
    )
    with pytest.raises(InvalidMutation, match="authority"):
        await EvaluationComparisonService(port).compare(port.f.subject, *ids)

    async def supplied_label(*_: Any) -> dict[str, str]:
        return {"status": "verified", "business_checksum": "a" * 64}

    port.read_comparison_inputs = supplied_label
    with pytest.raises(InvalidMutation, match="unverified report label"):
        await EvaluationComparisonService(port).compare(port.f.subject, *ids)


def test_v2_none_still_uses_all_sixty_raw_goal_hashes_and_legacy_wire() -> None:
    sources = []
    for old in source_pair()[:2]:
        snapshot = old.dataset.snapshot.model_copy(
            update={"schema_version": 2, "request_manifest": synthetic_request_manifest(version=2)}
        )
        source = rebind(replace(old, dataset=old.dataset.model_copy(update={"snapshot": snapshot})))
        cases = {c.case_id: c for c in evaluation_preset().cases}
        inputs = tuple(
            c.model_copy(
                update={
                    "goal_input": c.goal_input.model_copy(
                        update={
                            "checksum": case_input_for_dataset(
                                source.dataset.snapshot, source.dataset.checksum, cases[c.case_id]
                            ).checksum
                        }
                    )
                }
            )
            for c in source.run.snapshot.cases
        )
        sources.append(
            rebind(
                replace(
                    source,
                    run=replace(
                        source.run,
                        snapshot=source.run.snapshot.model_copy(update={"cases": inputs}),
                    ),
                )
            )
        )
    a, b = sources
    assert a.prior_inputs is b.prior_inputs is None
    assert conditions(a) == conditions(b)
    value = compare_original_results(a, b, result_view(a), result_view(b))
    assert "prior_input_equivalence" not in value.model_dump(mode="json")
    legacy_input_checksum = payload_checksum(
        [
            {
                "case_id": v.case_id,
                "goal_checksum": v.goal_input.checksum,
                "source_checksums": [ref.checksum for ref in v.sources],
            }
            for v in sorted(a.run.snapshot.cases, key=lambda x: x.case_id)
        ]
    )
    assert conditions(a)[2] == legacy_input_checksum == value.input_equivalence_checksum
