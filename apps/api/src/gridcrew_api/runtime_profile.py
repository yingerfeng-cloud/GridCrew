"""Server-owned composition selection, never an HTTP or client-supplied flag."""


def uses_observed_usage(runtime: object) -> bool:
    from gridcrew_api.runtime import InfrastructureRuntime

    return isinstance(runtime, InfrastructureRuntime) and runtime._usage_based is True
