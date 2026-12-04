"""Explicit Agent Activity boundaries, not a global SDK failure converter."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Literal

from temporalio import activity
from temporalio.exceptions import ApplicationError, ApplicationErrorCategory, CancelledError

type Component = Literal["cognition", "evaluation", "publication"]

_FAILURES = {
    "cognition": (
        "Cognitive dependency did not complete; inspect persisted call facts",
        "GridCrewCognitiveDependency",
    ),
    "evaluation": (
        "Evaluation Activity result was not confirmed; inspect original execution facts",
        "GridCrewEvaluationActivityFailed",
    ),
    "publication": (
        "Publication Activity result was not confirmed; inspect original execution facts",
        "GridCrewPublicationActivityFailed",
    ),
}


def unconfirmed_activity_failure(error: Exception, component: Component) -> ApplicationError:
    """Fixed public error; preserve explicit SDK retry metadata, never raw details.

    The caller raises from None. The original exception object is not changed,
    nor are old Failure protobufs or the installed business data converter.
    """
    message, kind = _FAILURES[component]
    original = error if isinstance(error, ApplicationError) else None
    return ApplicationError(
        message,
        type=kind,
        non_retryable=original.non_retryable if original is not None else False,
        next_retry_delay=original.next_retry_delay if original is not None else None,
        category=original.category
        if original is not None
        else ApplicationErrorCategory.UNSPECIFIED,
    )


@asynccontextmanager
async def activity_heartbeats(
    component: Component, details: Callable[[], tuple[object, ...]] | None = None
) -> AsyncIterator[None]:
    """Keep each host's bounded pulse and preserve its primary rejection/cancel."""

    def once() -> None:
        try:
            if details is not None:
                activity.heartbeat(*details())
            elif component == "cognition":
                activity.heartbeat(
                    {"phase": "bounded_cognition", "attempt": activity.info().attempt}
                )
            else:
                activity.heartbeat()
        except CancelledError:
            raise
        except Exception as error:
            # Heartbeat ValueError is not a permanent business-source rejection.
            # Preserve its original SDK retry metadata before the host's known
            # source-error handler gets a chance to classify it.
            raise unconfirmed_activity_failure(error, component) from None

    once()

    async def beat() -> None:
        while True:
            once()
            await asyncio.sleep(2 if component == "cognition" else 5)

    pulse = asyncio.create_task(beat())
    primary_failure = False
    try:
        yield
    except BaseException:
        primary_failure = True
        raise
    finally:
        pulse.cancel()
        try:
            await pulse
        except asyncio.CancelledError:
            pass
        except Exception:
            # A pulse failure after otherwise successful work is unconfirmed
            # delivery and reaches the enclosing error boundary. It must not
            # replace a primary permission rejection or cancellation.
            if not primary_failure:
                raise
