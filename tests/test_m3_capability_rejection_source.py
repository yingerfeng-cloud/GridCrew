"""Only bounded owned code locations enter Temporal rejection details."""

import asyncio
import json
from pathlib import Path
from types import FunctionType
from typing import Any, cast

import pytest
from google.protobuf.json_format import MessageToJson
from gridcrew_application import AuthorizationDenied, InvalidMutation
from gridcrew_application.authorization_capture import AuthorizationCapture
from gridcrew_contracts.task_agent import TaskAgentStepRequest
from gridcrew_persistence import tool_authorizations
from gridcrew_temporal_workflows.converter import DATA_CONVERTER
from gridcrew_tool_gateway.document_connector import ConnectorReadError
from gridcrew_worker_tool import capability_activities as module
from temporalio.api.failure.v1 import Failure
from temporalio.exceptions import ApplicationError

from tests.test_m3_capability_worker import host

CANARY = "private-prompt-key-request-and-customer-canary"


def core_error(mode: str = "unavailable") -> InvalidMutation:
    capture = AuthorizationCapture(unavailable=mode == "unavailable")
    try:
        tool_authorizations.tool_authorization_capture_envelope(
            capture, max_bytes=cast(Any, 1 if mode == "limit" else 524288)
        )
    except InvalidMutation as error:
        return error
    raise AssertionError("The deliberately rejected capture must fail")


def foreign_raise() -> None:
    secret_local = CANARY
    raise ValueError(secret_local)


def located_error(
    filename: str, name: object, function: str = "reject", line: int = 1
) -> ValueError:
    code = foreign_raise.__code__.replace(
        co_filename=filename, co_name=function, co_firstlineno=line
    )
    fail = FunctionType(code, {"__name__": name, "CANARY": CANARY})
    try:
        fail()
    except ValueError as error:
        return error
    raise AssertionError("The synthetic foreign error must fail")


@pytest.mark.parametrize("mode", ["unavailable", "limit", "shape"])
def test_owned_wrapper_and_suppressed_inner_guard_remain_distinct_safe_sites(mode: str) -> None:
    error = core_error(mode)
    assert error.__cause__ is None and error.__suppress_context__
    error.args = (CANARY, {"request": CANARY})
    assert error.__context__ is not None
    error.__context__.args = (CANARY,)
    result = module._rejection_source(error)
    assert set(result) == {"profile", "module", "function", "line", "cause_sites"}
    assert result["profile"] == "gridcrew.capability.rejection-source.v1"
    assert result["module"] == "gridcrew_persistence.tool_authorizations"
    assert result["function"] == "tool_authorization_capture_envelope"
    sites = cast(list[dict[str, Any]], result["cause_sites"])
    assert sites and sites[0]["module"] == result["module"]
    assert sites[0]["function"] == result["function"]
    assert sites[0]["line"] != result["line"]
    raw = json.dumps(result)
    assert CANARY not in raw and str(module._SOURCE_ROOT) not in raw
    assert "traceback" not in raw and "stack" not in raw and "args" not in raw


def test_different_internal_valueerror_guards_have_different_cause_locations() -> None:
    first = module._rejection_source(core_error("unavailable"))
    second = module._rejection_source(core_error("limit"))
    assert first["line"] == second["line"]
    assert first["cause_sites"] != second["cause_sites"]


@pytest.mark.parametrize(
    "change",
    [
        "external",
        "relative",
        "module",
        "unicode_module",
        "long_module",
        "missing_file",
        "unicode_function",
        "long_function",
        "line",
        "api",
        "agent",
    ],
)
def test_unknown_or_unbounded_frames_never_disclose_a_location(change: str) -> None:
    root = module._SOURCE_ROOT
    filename = str(Path(tool_authorizations.__file__).resolve())
    name: object = "gridcrew_persistence.tool_authorizations"
    function, line = "reject", 1
    if change == "external":
        filename = "/private/tmp/outside.py"
    elif change == "relative":
        filename = str(Path(filename).relative_to(root))
    elif change == "module":
        name = "gridcrew_persistence.another_module"
    elif change == "unicode_module":
        name = "gridcrew_persistence.私有"
    elif change == "long_module":
        name = "gridcrew_" + "a" * 160
    elif change == "missing_file":
        filename = str(Path(filename).with_name("absent.py"))
        name = "gridcrew_persistence.absent"
    elif change == "unicode_function":
        function = "私有"
    elif change == "long_function":
        function = "a" * 81
    elif change == "line":
        line = 1_000_001
    elif change == "api":
        filename = str(root / "apps/api/src/gridcrew_api/app.py")
        name = "gridcrew_api.app"
    else:
        filename = str(root / "workers/agent/src/gridcrew_worker_agent/factory.py")
        name = "gridcrew_worker_agent.factory"
    result = module._rejection_source(located_error(filename, name, function, line))
    assert result == {
        "profile": "gridcrew.capability.rejection-source.v1",
        "module": "unknown",
        "function": "unknown",
        "line": 0,
        "cause_sites": [],
    }


def test_no_traceback_and_non_string_module_use_unknown_without_stringifying() -> None:
    class Poison:
        def __str__(self) -> str:
            raise AssertionError("private values must never be stringified")

    assert module._rejection_source(ValueError(Poison()))["module"] == "unknown"
    error = located_error(str(Path(tool_authorizations.__file__).resolve()), Poison())
    assert module._rejection_source(error)["module"] == "unknown"


def test_failed_foreign_introspection_cannot_replace_the_original_error_mapping() -> None:
    class ForeignError(ValueError):
        def __getattribute__(self, name: str) -> Any:
            if name == "__traceback__":
                raise RuntimeError(CANARY)
            return super().__getattribute__(name)

    result = module._rejection_source(ForeignError(CANARY))
    assert result["module"] == "unknown" and result["cause_sites"] == []
    assert CANARY not in json.dumps(result)


def test_cause_chain_is_two_layers_deduplicated_cycle_safe_and_prefers_explicit_cause() -> None:
    error = core_error()
    first = core_error("limit").__context__
    second = core_error("shape").__context__
    assert first is not None and second is not None
    first.__cause__, second.__cause__ = second, core_error()
    error.__cause__ = first
    result = module._rejection_source(error)
    sites = cast(list[dict[str, Any]], result["cause_sites"])
    assert len(sites) == 2 and sites[0] != sites[1]
    assert sites[0] == module._source_site(first)
    assert sites[1] == module._source_site(second)
    error.__cause__ = error
    assert module._rejection_source(error)["cause_sites"] == []
    duplicate = core_error()
    error.__cause__, duplicate.__cause__ = duplicate, error
    assert module._rejection_source(error)["cause_sites"] == []


async def test_sdk_failure_details_roundtrip_preserves_semantics_and_hides_original_values(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, executor, _ = host(monkeypatch)
    error = core_error()
    error.args = (CANARY,)
    assert error.__context__ is not None
    error.__context__.args = (CANARY,)
    executor.execute.side_effect = error
    with pytest.raises(ApplicationError) as caught:
        await service.execute_step(cast(TaskAgentStepRequest, None))
    rejection = caught.value
    assert rejection.message == "Capability context, facts or limits rejected the step"
    assert rejection.type == "GridCrewInvalidTaskFact" and rejection.non_retryable
    assert rejection.__cause__ is None and rejection.__suppress_context__
    assert rejection.details == (module._rejection_source(error),)
    failure = Failure()
    await DATA_CONVERTER.encode_failure(rejection, failure)
    decoded = await DATA_CONVERTER.decode_failure(failure)
    assert isinstance(decoded, ApplicationError) and decoded.details == rejection.details
    assert decoded.type == rejection.type and decoded.non_retryable == rejection.non_retryable
    details = b"".join(p.data for p in failure.application_failure_info.details.payloads).decode()
    assert CANARY not in details and str(module._SOURCE_ROOT) not in details
    assert CANARY not in MessageToJson(failure) and not failure.HasField("cause")


@pytest.mark.parametrize(
    "error", [AuthorizationDenied(CANARY), ConnectorReadError(CANARY), RuntimeError(CANARY)]
)
async def test_other_error_categories_keep_empty_details(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    service, executor, _ = host(monkeypatch)
    executor.execute.side_effect = error
    with pytest.raises(ApplicationError) as caught:
        await service.execute_step(cast(TaskAgentStepRequest, None))
    assert caught.value.details == ()


async def test_cancelled_activity_never_constructs_rejection_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    service, executor, _ = host(monkeypatch)
    executor.execute.side_effect = asyncio.CancelledError

    def unexpected(error: BaseException) -> dict[str, object]:
        raise AssertionError("Cancellation must not be mapped")

    monkeypatch.setattr(module, "_rejection_source", unexpected)
    with pytest.raises(asyncio.CancelledError):
        await service.execute_step(cast(TaskAgentStepRequest, None))
