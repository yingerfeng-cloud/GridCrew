"""Read-only M1 operations dashboard contracts."""

from datetime import datetime

from pydantic import Field

from gridcrew_contracts.base import ContractModel


class MetricSampleView(ContractModel):
    name: str
    labels: dict[str, str]
    value: float


class ObservabilitySnapshot(ContractModel):
    collected_at: datetime
    samples: list[MetricSampleView] = Field(max_length=500)
