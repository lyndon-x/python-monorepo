import asyncio
from collections.abc import Mapping

from agents.model import Model, Observation, RuleModel
from agents.tools import Tool, default_tools
from shared import RUN_SUBMITTED, Event, EventBus, RunStatus, RunStore

MAX_STEPS = 8


class AgentLoop:
    def __init__(
        self,
        bus: EventBus,
        store: RunStore,
        available_tools: Mapping[str, Tool] | None = None,
        model: Model | None = None,
    ) -> None:
        self._bus = bus
        self._store = store
        self._tools = (
            dict(available_tools) if available_tools is not None else default_tools()
        )
        self._model = model if model is not None else RuleModel()
        self._worker: asyncio.Task[None] | None = None
        self._current_run_id: str | None = None

    @property
    def is_running(self) -> bool:
        return self._worker is not None and not self._worker.done()

    @property
    def model_name(self) -> str:
        return self._model.name

    @property
    def tools(self) -> dict[str, Tool]:
        return dict(self._tools)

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
        interrupted = await self._store.list_by_status(RunStatus.RUNNING)
        for record in interrupted:
            await self._store.mark_failed(record.id, error="interrupted")
        queued = await self._store.list_by_status(RunStatus.QUEUED)
        for record in queued:
            await self._bus.publish(
                Event(kind=RUN_SUBMITTED, payload={"run_id": record.id})
            )

    async def _run_forever(self) -> None:
        while True:
            event = await self._bus.consume()
            await self._execute_run(event)

    async def _execute_run(self, event: Event) -> None:
        if event.kind != RUN_SUBMITTED:
            return
        run_id = event.payload["run_id"]
        record = await self._store.get(run_id)
        if record is None or record.status != RunStatus.QUEUED:
            return
        self._current_run_id = run_id
        try:
            await self._store.mark_running(run_id)
            result = await self._run_agent(record.goal, run_id)
            await self._store.mark_completed(run_id, result=result)
        except asyncio.CancelledError:
            await self._fail_current_run("cancelled")
            raise
        except Exception as exc:  # noqa: BLE001
            await self._store.mark_failed(run_id, error=str(exc))
        finally:
            self._current_run_id = None

    async def _run_agent(self, goal: str, run_id: str) -> str:
        observations: list[Observation] = []
        while True:
            decision = await asyncio.to_thread(
                self._model.decide, goal, tuple(observations), self._tools
            )
            if decision.is_final:
                answer = decision.answer or ""
                await self._store.append_step(run_id, kind="result", output=answer)
                return answer
            if len(observations) >= MAX_STEPS:
                raise RuntimeError("run exceeded max steps")
            tool_name = decision.tool_name
            tool_input = decision.tool_input or ""
            if not tool_name:
                raise RuntimeError("model returned empty decision")
            await self._store.append_step(
                run_id,
                kind="model",
                tool_name=tool_name,
                tool_input=tool_input,
            )
            tool = self._tools.get(tool_name)
            if tool is None:
                observations.append(
                    await self._record_tool_error(
                        run_id,
                        tool_name,
                        tool_input,
                        f"unknown tool: {tool_name}",
                    )
                )
                continue
            try:
                output = await asyncio.to_thread(tool.run, tool_input)
            except Exception as exc:  # noqa: BLE001
                observations.append(
                    await self._record_tool_error(
                        run_id, tool_name, tool_input, str(exc)
                    )
                )
                continue
            await self._store.append_step(
                run_id,
                kind="tool",
                tool_name=tool_name,
                tool_input=tool_input,
                output=output,
            )
            observations.append(
                Observation(
                    tool_name=tool_name,
                    tool_input=tool_input,
                    output=output,
                    error=None,
                )
            )

    async def _record_tool_error(
        self,
        run_id: str,
        tool_name: str,
        tool_input: str,
        error: str,
    ) -> Observation:
        await self._store.append_step(
            run_id,
            kind="tool",
            tool_name=tool_name,
            tool_input=tool_input,
            error=error,
        )
        return Observation(
            tool_name=tool_name,
            tool_input=tool_input,
            output=None,
            error=error,
        )

    async def _fail_current_run(self, error: str) -> None:
        run_id = self._current_run_id
        if run_id is None:
            return
        record = await self._store.get(run_id)
        if record is None or record.status != RunStatus.RUNNING:
            self._current_run_id = None
            return
        await self._store.mark_failed(run_id, error=error)
        self._current_run_id = None
