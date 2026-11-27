"""Synthetic semantic records only; native stream completeness is not mocked as true."""

from __future__ import annotations

import json
from dataclasses import asdict, replace

import pytest
from gridcrew_observability.privacy_infrastructure_logs import (
    IMAGE_PROFILES,
    InfrastructureLogContext,
    InfrastructureService,
    inspect_infrastructure_logs,
)

STAMP = "2026-11-02T01:02:03.123456789Z"


def context(service: InfrastructureService) -> InfrastructureLogContext:
    return InfrastructureLogContext(
        IMAGE_PROFILES[service],
        "a" * 64,
        "2026-11-01T01:00:00Z",
        temporal_namespace="synthetic-test-namespace",
        temporal_task_queues=("synthetic-test-queue",),
    )


def line(body: str) -> bytes:
    return (STAMP + " " + body + "\n").encode()


def temporal(**changes: object) -> bytes:
    return line(
        json.dumps(
            {
                "level": "info",
                "msg": "frontend stopped",
                "ts": STAMP,
                "logging-call-at": "frontend/service.go:551",
                "service": "frontend",
                **changes,
            }
        )
    )


@pytest.mark.parametrize(
    "message",
    [
        "received fast shutdown request",
        "aborting any active transactions",
        "shutting down",
        "checkpoint starting: shutdown immediate",
        'background worker "logical replication launcher" (PID 23) exited with exit code 1',
    ],
)
def test_postgres_public_fixed_templates(message: str) -> None:
    result = inspect_infrastructure_logs(
        "postgres",
        "stderr",
        line("2026-11-02 01:02:03.123 UTC [1] LOG:  " + message),
        context("postgres"),
    )
    assert result.status == "verified"
    assert len(result.members) == 1
    assert result.source_completeness_proven is False


@pytest.mark.parametrize(
    ("pid", "reviewed"),
    [("1", True), ("2147483647", True), ("2147483648", False), ("01", False), ("x", False)],
)
def test_postgres_cancel_requires_the_native_stderr_template_and_pid(
    pid: str, reviewed: bool
) -> None:
    message = f"PID {pid} in cancel request did not match any process"
    raw = line("2026-11-02 01:02:03.123 UTC [1] LOG:  " + message)
    assert (
        inspect_infrastructure_logs("postgres", "stderr", raw, context("postgres")).status
        == "verified"
    ) is reviewed
    assert (
        inspect_infrastructure_logs("postgres", "stdout", raw, context("postgres")).status
        != "verified"
    )


def test_postgres_checkpoint_all_dynamic_fields_are_numeric_only() -> None:
    body = (
        "checkpoint complete: wrote 3 buffers (0.1%), wrote 0 SLRU buffers; "
        "0 WAL file(s) added, 0 removed, 0 recycled; write=0.001 s, sync=0.002 s, "
        "total=0.003 s; sync files=1, longest=0.001 s, average=0.001 s; "
        "distance=1 kB, estimate=1 kB; lsn=0/ABCD, redo lsn=0/ABCD"
    )
    prefix = "2026-11-02 01:02:03.123 UTC [1] LOG:  "
    assert (
        inspect_infrastructure_logs(
            "postgres", "stderr", line(prefix + body), context("postgres")
        ).status
        == "verified"
    )
    bad = inspect_infrastructure_logs(
        "postgres", "stderr", line(prefix + body + " customer text"), context("postgres")
    )
    assert bad.status == "unavailable"


def test_postgres_sql_and_unknown_background_worker_not_inferred_safe() -> None:
    for body in (
        "statement: SELECT customer_secret",
        'background worker "customer content" (PID 23) exited with exit code 1',
    ):
        result = inspect_infrastructure_logs(
            "postgres",
            "stderr",
            line("2026-11-02 01:02:03.123 UTC [1] LOG:  " + body),
            context("postgres"),
        )
        assert result.status == "unavailable"


def test_temporal_public_literal_alone_does_not_allow_extra_fields_or_foreign_source() -> None:
    assert (
        inspect_infrastructure_logs("temporal", "stdout", temporal(), context("temporal")).status
        == "verified"
    )
    for changes in (
        {"customer": "synthetic body"},
        {"logging-call-at": "other.go:551"},
        {"service": "customer"},
        {"service": {"x": 1}},
    ):
        result = inspect_infrastructure_logs(
            "temporal", "stdout", temporal(**changes), context("temporal")
        )
        assert result.status == "unavailable"


def test_temporal_errors_and_stack_never_accepted_as_free_strings() -> None:
    result = inspect_infrastructure_logs(
        "temporal",
        "stdout",
        temporal(error="context canceled", stacktrace="synthetic stack"),
        context("temporal"),
    )
    assert result.status == "unavailable"
    assert "temporal_error_original_unclassified" in result.unavailable_codes
    assert "temporal_stacktrace_original_unclassified" in result.unavailable_codes


def test_temporal_full_caller_build_root_is_not_stripped_to_a_public_suffix() -> None:
    for caller in (
        "synthetic-private-build-root/frontend/service.go:551",
        "synthetic-private-build-root/service/frontend/service.go:551",
        "go.temporal.io/server/service/frontend/service.go:551",
    ):
        result = inspect_infrastructure_logs(
            "temporal", "stdout", temporal(**{"logging-call-at": caller}), context("temporal")
        )
        assert result.status == "unavailable"
        assert "temporal_template_scalar_or_source_binding_differs" in result.unavailable_codes
        assert caller not in json.dumps(asdict(result))


def test_temporal_worker_site_is_public_Info_call_not_next_literal_line() -> None:
    fields = {
        "msg": "worker service stopped",
        "service": "worker",
        "component": "worker",
        "address": "172.18.0.2:7239",
    }
    native = replace(context("temporal"), native_endpoint_addresses=("172.18.0.2:7239",))
    root = "/home/runner/work/temporal/temporal/service/worker/service.go:"
    current = temporal(**fields, **{"logging-call-at": root + "302"})
    assert inspect_infrastructure_logs("temporal", "stdout", current, native).status == "verified"
    previous = temporal(**fields, **{"logging-call-at": root + "303"})
    assert (
        inspect_infrastructure_logs("temporal", "stdout", previous, native).status == "unavailable"
    )


def test_temporal_public_but_unreviewed_message_and_queue_tags_remain_gaps() -> None:
    assert (
        inspect_infrastructure_logs(
            "temporal", "stdout", temporal(msg="service failures"), context("temporal")
        ).status
        == "unavailable"
    )
    queue = temporal(
        msg="Stopped physicalTaskQueueManager",
        **{"wf-namespace": "foreign", "wf-task-queue-name": "foreign"},
    )
    result = inspect_infrastructure_logs("temporal", "stdout", queue, context("temporal"))
    assert "temporal_queue_identity_not_native_bound" in result.unavailable_codes
    assert "temporal_queue_inherited_tags_unreviewed" in result.unavailable_codes


def test_keycloak_fixed_health_names_and_exact_structure() -> None:
    health = {"status": "UP", "checks": [{"name": "Keycloak Initialized", "status": "UP"}]}
    assert (
        inspect_infrastructure_logs(
            "keycloak", "stdout", line(json.dumps(health)), context("keycloak")
        ).status
        == "verified"
    )
    health["checks"] = [{"name": "customer", "status": "UP"}]
    assert (
        inspect_infrastructure_logs(
            "keycloak", "stdout", line(json.dumps(health)), context("keycloak")
        ).status
        == "unavailable"
    )


@pytest.mark.parametrize(
    "body",
    [
        '{"status":{},"checks":[]}',
        '{"status":"UP","checks":[{"name":"Keycloak Initialized","status":{}}]}',
        '{"status":"UP","checks":[],"data":"synthetic business"}',
        '{"status":"UP","status":"DOWN","checks":[]}',
    ],
)
def test_keycloak_unknown_or_malformed_fields_remain_unavailable(body: str) -> None:
    assert (
        inspect_infrastructure_logs("keycloak", "stdout", line(body), context("keycloak")).status
        == "unavailable"
    )


def test_seaweed_fixed_literal_requires_original_source_location() -> None:
    good = "I1102 01:02:03.123456 volume_server.go:184] Shut down successfully!"
    assert (
        inspect_infrastructure_logs("seaweedfs", "stderr", line(good), context("seaweedfs")).status
        == "verified"
    )
    for bad in (
        good + " customer data",
        good.replace(":184]", ":999]"),
        good.replace("volume_server", "private_file"),
    ):
        assert (
            inspect_infrastructure_logs(
                "seaweedfs", "stderr", line(bad), context("seaweedfs")
            ).status
            == "unavailable"
        )


@pytest.mark.parametrize("service", ["postgres", "keycloak", "seaweedfs", "temporal"])
def test_empty_stream_cannot_prove_source_or_privacy(service: InfrastructureService) -> None:
    result = inspect_infrastructure_logs(service, "stdout", b"", context(service))
    assert result.status == "unavailable" and result.empty_stream
    assert result.members == () and result.source_completeness_proven is False
    assert result.unavailable_codes == ("empty_stream_requires_independent_source_inventory",)


def test_explicit_credentials_and_body_fields_are_violations_without_echoing_body() -> None:
    sensitive_text = "synthetic-forbidden-credential-123456"
    for raw in (
        temporal(authorization="Bearer " + sensitive_text),
        temporal(prompt=sensitive_text),
        line("unknown password=" + sensitive_text),
        line('{"\\u0070rompt":"' + sensitive_text + '"}'),
        line('{"extra":"Bearer\\u0020' + sensitive_text + '"}'),
    ):
        result = inspect_infrastructure_logs("temporal", "stdout", raw, context("temporal"))
        assert result.status == "violation"
        assert result.violation_codes
        assert sensitive_text not in json.dumps(asdict(result))
        assert any(member.status == "violation" for member in result.members)


def test_context_profile_invalid_UTF8_controls_and_unterminated_lines() -> None:
    assert (
        inspect_infrastructure_logs(
            "temporal",
            "stdout",
            temporal(),
            replace(context("temporal"), image_reference="untrusted:latest"),
        ).status
        == "unavailable"
    )
    assert (
        inspect_infrastructure_logs("temporal", "stdout", b"\xff\n", context("temporal")).status
        == "unavailable"
    )
    assert (
        inspect_infrastructure_logs(
            "temporal", "stdout", temporal().replace(b"\n", b""), context("temporal")
        ).status
        == "unavailable"
    )
    assert (
        inspect_infrastructure_logs(
            "temporal", "stdout", line("arbitrary\x00content"), context("temporal")
        ).status
        == "violation"
    )


def test_nonfinite_JSON_and_type_confusion_never_escape_parser() -> None:
    for body in (
        '{"level":"info","msg":NaN}',
        '{"level":"info","msg":[]}',
        '{"status":"UP","checks":NaN}',
    ):
        for service in ("temporal", "keycloak"):
            assert (
                inspect_infrastructure_logs(service, "stdout", line(body), context(service)).status
                == "unavailable"
            )


def test_server_stop_literal_is_finite_timestamped_stderr_content_only() -> None:
    raw = line("All services are stopped.")
    result = inspect_infrastructure_logs("temporal", "stderr", raw, context("temporal"))
    assert result.status == "verified"
    assert result.members[0].template_code == "temporal_sdk.server_stopped_stderr"
    assert result.source_completeness_proven is False
    assert (
        inspect_infrastructure_logs("temporal", "stdout", raw, context("temporal")).status
        == "unavailable"
    )
    for malformed in (
        b"All services are stopped.\n",
        b"bad-timestamp All services are stopped.\n",
        line("All services are stopped. synthetic-private-body"),
    ):
        assert (
            inspect_infrastructure_logs("temporal", "stderr", malformed, context("temporal")).status
            == "unavailable"
        )
    carrier = line("All services are stopped. password=example-private-value")
    assert (
        inspect_infrastructure_logs("temporal", "stderr", carrier, context("temporal")).status
        == "violation"
    )
