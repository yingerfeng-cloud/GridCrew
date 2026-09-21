from gridcrew_observability import parse_gridcrew_metrics


def test_prometheus_query_keeps_only_gridcrew_metrics_and_safe_labels() -> None:
    payload = """
# HELP gridcrew_authorization_decisions_total decisions
gridcrew_authorization_decisions_total{actor_type="human",result="denied",tenant_id="secret"} 2
gridcrew_artifact_operations_total{operation="upload",result="success",filename="secret.txt"} 1
python_gc_objects_collected_total{generation="0"} 999
gridcrew_events_backlog{status="pending"} NaN
"""

    samples = parse_gridcrew_metrics(payload)

    assert [sample.name for sample in samples] == [
        "gridcrew_authorization_decisions_total",
        "gridcrew_artifact_operations_total",
    ]
    assert samples[0].labels == {"actor_type": "human", "result": "denied"}
    assert samples[1].labels == {"operation": "upload", "result": "success"}
