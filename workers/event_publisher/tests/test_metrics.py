from gridcrew_application import DeliveryRunResult, OutboxBacklog
from gridcrew_event_publisher import EventPublisherMetrics
from gridcrew_observability import create_noop_observability


def test_event_publisher_metrics_accept_only_aggregate_low_cardinality_values() -> None:
    runtime = create_noop_observability()
    metrics = EventPublisherMetrics(runtime.meter)

    metrics.record_run(
        DeliveryRunResult(claimed=3, delivered=1, retried=1, quarantined=1),
        12.5,
    )
    metrics.record_backlog(OutboxBacklog(pending=2, leased=1, quarantined=1))
    metrics.record_backlog(OutboxBacklog(pending=1, leased=0, quarantined=2))
    metrics.record_replay()

    assert not hasattr(metrics, "tenant_id")
    assert not hasattr(metrics, "event_id")
