"""Native persistence probe, explicitly not a GridCrew business Task."""

from temporalio import workflow


@workflow.defn
class OwnedPersistenceRestoreProbeWorkflow:
    def __init__(self) -> None:
        self.released = False

    @workflow.run
    async def run(self, value: str) -> str:
        if value == "waiting":
            await workflow.wait_condition(lambda: self.released)
        return "original-run:" + value

    @workflow.signal
    def release(self) -> None:
        self.released = True

    @workflow.query
    def state(self) -> str:
        return "released" if self.released else "waiting"
