"""SDK Core logging at process/client startup only, never from Workflow code."""

from __future__ import annotations

import logging
from functools import lru_cache

from temporalio.runtime import (
    LogForwardingConfig,
    LoggingConfig,
    Runtime,
    TelemetryConfig,
    TelemetryFilter,
)


@lru_cache(maxsize=1)
def safe_temporal_runtime() -> Runtime:
    # All product clients explicitly share this process-local runtime. Do not
    # replace an unrelated/default SDK runtime or create one per reconnect.
    # Core still reports WARN/ERROR, through the configured safe Python output;
    # it cannot bypass that boundary with raw stderr or arbitrary Core fields.
    return Runtime(
        telemetry=TelemetryConfig(
            logging=LoggingConfig(
                filter=TelemetryFilter(core_level="WARN", other_level="ERROR"),
                forwarding=LogForwardingConfig(
                    logging.getLogger("temporalio.core"),
                    append_target_to_name=False,
                    prepend_target_on_message=False,
                    append_log_fields_to_message=False,
                ),
            )
        )
    )
