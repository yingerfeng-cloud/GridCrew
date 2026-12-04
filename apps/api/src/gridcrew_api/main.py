"""GridCrew API process entry point."""

import uvicorn
from gridcrew_observability.logging_config import uvicorn_log_config_path


def run() -> None:
    uvicorn.run(
        "gridcrew_api.app:create_app",
        factory=True,
        host="0.0.0.0",  # noqa: S104 - Compose binds the published port to loopback only.
        port=8000,
        access_log=False,  # Callback code/state must never appear in default access logs.
        log_config=str(uvicorn_log_config_path()),
    )
