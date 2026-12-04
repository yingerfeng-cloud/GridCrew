"""Explicit API startup logging, before application imports or lifespan setup."""

import sys
from pathlib import Path

from gridcrew_observability.privacy import PrivacyLogFormatter, safe_process_exception


def api_startup_log_formatter() -> PrivacyLogFormatter:
    # Uvicorn loads this explicit bootstrap factory before it imports the ASGI
    # app or invokes its factory. Those failures precede runtime logging setup.
    # Formatting a standalone LogRecord remains free of process-wide effects.
    sys.excepthook = safe_process_exception
    return PrivacyLogFormatter()


def uvicorn_log_config_path() -> Path:
    # Wheels are installed as regular package files. A missing asset must fail
    # startup, rather than silently falling back to Uvicorn's raw formatter.
    path = Path(__file__).with_name("uvicorn_logging.json")
    if not path.is_file():
        raise RuntimeError("The API privacy logging configuration is unavailable")
    return path
