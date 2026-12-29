import asyncio

from shared.bus import EventBus
from shared.events import Event

from agents import planner, tools
from shared import events, runs

MAX_STEPS = 8


class AgentLoop:
    def __init__(
        self,
        bus: EventBus,
        store: runs.RunStore,
        available_tools: dict[str, tools.Tool] | None = None,
    ) -> None:
        self._bus = bus
        self._store = store
        self._tools = (
            available_tools if available_tools is not None else tools.default_tools()
        )
        self._worker: asyncio.Task[None] | None = None
        self._current_run_id: str | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and not self._worker.done()

    async def start(self) -> None:
        if self.is_running:
            return
        await self._recover_unfinished_runs()
        self._worker = asyncio.create_task(self._run_forever())

    async def stop(self) -> None:
        if self._worker is None:
            return
        self._worker.cancel()
        try:
            await self._worker
        except asyncio.CancelledError:
            pass
        self._worker = None
        await self._fail_current_run("cancelled")

    async def _recover_unfinished_runs(self) -> None:
        interrupted = await self._store.list_by_status(runs.RunStatus.RUNNING)
        for record in interrupted:
            await self._store.mark_failed(record.id, error="interrupted")
        queued = await self._store.list_by_status(runs.RunStatus.QUEUED)
        for record in queued:
            await self._bus.publish(
                Event(kind=events.RUN_SUBMITTED, payload={"run_id": record.id})
            )

    async def _run_forever(self) -> None:
        while True:
            event = await self._bus.consume()
            await self._execute_run(event)

    async def _execute_run(self, event: Event) -> None:
        if event.kind != events.RUN_SUBMITTED:
            return
        run_id = event.payload["run_id"]
        record = await self._store.get(run_id)
        if record is None or record.status != runs.RunStatus.QUEUED:
            return
        self._current_run_id = run_id
        try:
            await self._store.mark_running(run_id)
            result = await self._invoke_planned_tools(record.goal, run_id)
            await self._store.mark_completed(run_id, result=result)
        except asyncio.CancelledError:
            await self._fail_current_run("cancelled")
            raise
        except Exception as exc:  # noqa: BLE001
            await self._store.mark_failed(run_id, error=str(exc))
        finally:
            self._current_run_id = None

    async def _invoke_planned_tools(self, goal: str, run_id: str) -> str:
        actions = planner.plan_actions(goal)
        await self._store.append_step(
            run_id,
            kind="plan",
            output=", ".join(action.tool_name for action in actions),
        )
        outputs: list[str] = []
        for action in actions:
            if len(outputs) >= MAX_STEPS:
                raise RuntimeError("run exceeded max steps")
            tool = self._tools.get(action.tool_name)
            if tool is None:
                raise RuntimeError(f"unknown tool: {action.tool_name}")
            try:
                output = tool.run(action.tool_input)
            except Exception as exc:
                await self._store.append_step(
                    run_id,
                    kind="tool",
                    tool_name=action.tool_name,
                    tool_input=action.tool_input,
                    error=str(exc),
                )
                raise
            await self._store.append_step(
                run_id,
                kind="tool",
                tool_name=action.tool_name,
                tool_input=action.tool_input,
                output=output,
            )
            outputs.append(output)
        result = "\n".join(outputs)
        await self._store.append_step(run_id, kind="result", output=result)
        return result

    async def _fail_current_run(self, error: str) -> None:
        run_id = self._current_run_id
        if run_id is None:
            return
        record = await self._store.get(run_id)
        if record is None or record.status != runs.RunStatus.RUNNING:
            self._current_run_id = None
            return
        await self._store.mark_failed(run_id, error=error)
        self._current_run_id = None
