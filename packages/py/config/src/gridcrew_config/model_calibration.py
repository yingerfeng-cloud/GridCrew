"""Explicit, default-off runtime binding. No ambient environment or credential file reads."""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID


@dataclass(frozen=True, slots=True)
class CalibrationSwitch:
    enabled: bool = False
    authorized_run_id: UUID | None = None
    authorized_plan_checksum: str | None = None

    def require(
        self, run_id: UUID, checksum: str, created_at: datetime, expires_at: datetime
    ) -> None:
        if (
            self.enabled is not True
            or self.authorized_run_id != run_id
            or self.authorized_plan_checksum != checksum
            or not created_at <= datetime.now(UTC) < expires_at
        ):
            raise ValueError("calibration.explicit_current_run_enablement_required")
