"""GridCrew API process entry point."""

import uvicorn


def run() -> None:
    uvicorn.run(
        "gridcrew_api.app:create_app",
        factory=True,
        host="0.0.0.0",  # noqa: S104 - Compose binds the published port to loopback only.
        port=8000,
        access_log=False,  # Callback code/state must never appear in default access logs.
    )
