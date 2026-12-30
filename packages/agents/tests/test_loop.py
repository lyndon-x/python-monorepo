import asyncio
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path

import pytest
from agents.model import ModelDecision, Observation
from agents.planner import PlannedAction
from agents.tools import Tool

from agents import AgentLoop
from shared import RUN_SUBMITTED, Event, EventBus, RunStatus, RunStore


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    run_store = RunStore(tmp_path / "runs.db")
    yield run_store
    run_store.close()


def _repeat_echo(goal: str, count: int) -> list[PlannedAction]:
    return [PlannedAction(tool_name="echo", tool_input=goal)] * count


async def _wait_for_status(store: RunStore, run_id: str, status: RunStatus) -> None:
    for _ in range(50):
        current = await store.get(run_id)
        if current is not None and current.status == status:
            return
        await asyncio.sleep(0.01)
    raise AssertionError(f"run did not reach {status}")


async def _assert_bus_idle(bus: EventBus) -> None:
    with pytest.raises(TimeoutError):
        await asyncio.wait_for(bus.consume(), timeout=0.05)


class HidingStore:
    def __init__(self, store: RunStore) -> None:
        self._store = store
        self.hidden_ids: set[str] = set()

    async def get(self, run_id: str) -> object:
        if run_id in self.hidden_ids:
            return None
        return await self._store.get(run_id)

    async def mark_running(self, run_id: str) -> object:
        record = await self._store.mark_running(run_id)
        self.hidden_ids.add(run_id)
        await asyncio.sleep(10)
        return record

    async def mark_completed(self, run_id: str, *, result: str) -> object:
        return await self._store.mark_completed(run_id, result=result)

    async def mark_failed(self, run_id: str, *, error: str) -> object:
        return await self._store.mark_failed(run_id, error=error)

    async def append_step(self, run_id: str, **fields: object) -> object:
        return await self._store.append_step(run_id, **fields)  # type: ignore[arg-type]

    async def list_by_status(self, status: RunStatus) -> object:
        return await self._store.list_by_status(status)


def test_agent_loop_runs_planned_tools(store: RunStore) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)
        await loop.start()
        run = await store.create("现在几点，并统计「hello world」的字数")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)

        completed = await store.get(run.id)
        await _assert_bus_idle(bus)
        await loop.stop()
        assert completed is not None
        assert completed.result is not None
        assert "2 words" in completed.result
        assert [step.tool_name for step in completed.steps if step.kind == "tool"] == [
            "current_time",
            "word_count",
        ]
        assert loop.is_running is False

    asyncio.run(scenario())


def test_calculate_run_returns_number(store: RunStore) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)
        await loop.start()
        run = await store.create("计算 12 * 3")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)
        completed = await store.get(run.id)
        await loop.stop()
        assert completed is not None
        assert completed.result == "36"

    asyncio.run(scenario())


def test_duplicate_submit_does_not_overwrite_result(store: RunStore) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)
        await loop.start()
        run = await store.create("计算 12 * 3")
        event = Event(kind=RUN_SUBMITTED, payload={"run_id": run.id})
        await bus.publish(event)
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)
        first = await store.get(run.id)
        await bus.publish(event)
        await asyncio.sleep(0.05)
        second = await store.get(run.id)
        await loop.stop()
        assert first is not None
        assert second == first

    asyncio.run(scenario())


def test_agent_loop_marks_unexpected_error_as_failed(
    store: RunStore,
) -> None:
    async def scenario() -> None:
        bus = EventBus()

        def boom(tool_input: str) -> str:
            raise RuntimeError("tool down")

        loop = AgentLoop(
            bus,
            store,
            available_tools={
                "echo": Tool(name="echo", description="boom", run=boom),
            },
        )
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.FAILED)

        failed = await store.get(run.id)
        assert loop.is_running is True
        await loop.stop()
        assert failed is not None
        assert failed.error == "tool down"

    asyncio.run(scenario())


def test_stop_marks_running_run_as_failed(
    store: RunStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)
        started = asyncio.Event()
        original_mark_running = store.mark_running

        async def slow_mark_running(run_id: str) -> object:
            record = await original_mark_running(run_id)
            started.set()
            await asyncio.sleep(10)
            return record

        monkeypatch.setattr(store, "mark_running", slow_mark_running)
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await started.wait()
        await loop.stop()

        current = await store.get(run.id)
        assert current is not None
        assert current.status == RunStatus.FAILED
        assert current.error == "cancelled"
        assert loop.is_running is False

    asyncio.run(scenario())


def test_stop_does_not_overwrite_completed_run(
    store: RunStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)
        started = asyncio.Event()
        original_mark_completed = store.mark_completed

        async def slow_mark_completed(run_id: str, *, result: str) -> object:
            record = await original_mark_completed(run_id, result=result)
            started.set()
            await asyncio.sleep(10)
            return record

        monkeypatch.setattr(store, "mark_completed", slow_mark_completed)
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await started.wait()
        await loop.stop()

        current = await store.get(run.id)
        assert current is not None
        assert current.status == RunStatus.COMPLETED
        assert current.result == "随便说一句"

    asyncio.run(scenario())


def test_stop_leaves_run_when_store_hides_running_record(store: RunStore) -> None:
    async def scenario() -> None:
        bus = EventBus()
        hiding = HidingStore(store)
        loop = AgentLoop(bus, hiding)  # type: ignore[arg-type]
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        for _ in range(50):
            current = await store.get(run.id)
            if current is not None and current.status == RunStatus.RUNNING:
                break
            await asyncio.sleep(0.01)
        await loop.stop()
        current = await store.get(run.id)
        assert current is not None
        assert current.status == RunStatus.RUNNING

    asyncio.run(scenario())


def test_agent_loop_ignores_unknown_event_and_missing_run(store: RunStore) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)
        await loop.start()
        await bus.publish(Event(kind="other", payload={"run_id": "x"}))
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": "missing"}))
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)

        await loop.stop()
        await loop.stop()
        assert loop.is_running is False

    asyncio.run(scenario())


def test_start_replays_queued_and_fails_interrupted_runs(store: RunStore) -> None:
    async def scenario() -> None:
        queued = await store.create("计算 1 + 1")
        interrupted = await store.create("随便说一句")
        await store.mark_running(interrupted.id)

        loop = AgentLoop(EventBus(), store)
        await loop.start()
        await _wait_for_status(store, queued.id, RunStatus.COMPLETED)
        failed = await store.get(interrupted.id)
        completed = await store.get(queued.id)
        await loop.stop()
        assert failed is not None
        assert failed.status == RunStatus.FAILED
        assert failed.error == "interrupted"
        assert completed is not None
        assert completed.result == "2"

    asyncio.run(scenario())


def test_start_is_idempotent(store: RunStore) -> None:
    async def scenario() -> None:
        loop = AgentLoop(EventBus(), store)
        await loop.start()
        await loop.start()
        assert loop.is_running is True
        await loop.stop()
        assert loop.is_running is False

    asyncio.run(scenario())


def test_run_completes_when_plan_reaches_max_steps(
    store: RunStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)

        def plan_eight(goal: str) -> list[PlannedAction]:
            return _repeat_echo(goal, 8)

        monkeypatch.setattr("agents.model.plan_actions", plan_eight)
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)
        completed = await store.get(run.id)
        await loop.stop()
        assert completed is not None
        assert completed.result == "\n".join(["随便说一句"] * 8)
        assert [step.tool_name for step in completed.steps if step.kind == "tool"] == [
            "echo"
        ] * 8

    asyncio.run(scenario())


def test_run_fails_when_plan_exceeds_max_steps(
    store: RunStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store)

        def plan_nine(goal: str) -> list[PlannedAction]:
            return _repeat_echo(goal, 9)

        monkeypatch.setattr("agents.model.plan_actions", plan_nine)
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.FAILED)
        failed = await store.get(run.id)
        await loop.stop()
        assert failed is not None
        assert failed.error == "run exceeded max steps"

    asyncio.run(scenario())


def test_model_recovers_after_tool_error(store: RunStore) -> None:
    class RecoverModel:
        name = "recover"

        def decide(
            self,
            goal: str,
            observations: Sequence[Observation],
            available_tools: Mapping[str, Tool],
        ) -> ModelDecision:
            del goal, available_tools
            if not observations:
                return ModelDecision(tool_name="echo", tool_input="hi")
            last = observations[-1]
            assert last.error == "tool down"
            return ModelDecision(answer="recovered")

    async def scenario() -> None:
        bus = EventBus()

        def boom(tool_input: str) -> str:
            raise RuntimeError("tool down")

        loop = AgentLoop(
            bus,
            store,
            available_tools={"echo": Tool(name="echo", description="boom", run=boom)},
            model=RecoverModel(),
        )
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)
        completed = await store.get(run.id)
        await loop.stop()
        assert completed is not None
        assert completed.result == "recovered"
        tool_steps = [step for step in completed.steps if step.kind == "tool"]
        assert len(tool_steps) == 1
        assert tool_steps[0].error == "tool down"

    asyncio.run(scenario())


def test_model_recovers_after_unknown_tool(store: RunStore) -> None:
    class SwitchModel:
        name = "switch"

        def decide(
            self,
            goal: str,
            observations: Sequence[Observation],
            available_tools: Mapping[str, Tool],
        ) -> ModelDecision:
            del goal, available_tools
            if not observations:
                return ModelDecision(tool_name="missing", tool_input="")
            last = observations[-1]
            assert last.error == "unknown tool: missing"
            return ModelDecision(answer="switched")

    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store, model=SwitchModel())
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)
        completed = await store.get(run.id)
        await loop.stop()
        assert completed is not None
        assert completed.result == "switched"
        assert completed.steps[1].error == "unknown tool: missing"

    asyncio.run(scenario())


def test_unknown_tool_marks_run_failed(store: RunStore) -> None:
    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store, available_tools={})
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.FAILED)
        failed = await store.get(run.id)
        await loop.stop()
        assert failed is not None
        assert failed.error == "unknown tool: echo"

    asyncio.run(scenario())


def test_custom_model_can_answer_without_tools(store: RunStore) -> None:
    class DirectModel:
        name = "direct"

        def decide(
            self,
            goal: str,
            observations: object,
            available_tools: object,
        ) -> ModelDecision:
            del observations, available_tools
            return ModelDecision(answer=goal)

    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store, model=DirectModel())
        await loop.start()
        run = await store.create("直接回答")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.COMPLETED)
        completed = await store.get(run.id)
        await loop.stop()
        assert completed is not None
        assert completed.result == "直接回答"
        assert [step.kind for step in completed.steps] == ["result"]
        assert loop.model_name == "direct"

    asyncio.run(scenario())


def test_empty_model_decision_marks_run_failed(store: RunStore) -> None:
    class EmptyModel:
        name = "empty"

        def decide(
            self,
            goal: str,
            observations: object,
            available_tools: object,
        ) -> ModelDecision:
            del goal, observations, available_tools
            return ModelDecision()

    async def scenario() -> None:
        bus = EventBus()
        loop = AgentLoop(bus, store, model=EmptyModel())
        await loop.start()
        run = await store.create("随便说一句")
        await bus.publish(Event(kind=RUN_SUBMITTED, payload={"run_id": run.id}))
        await _wait_for_status(store, run.id, RunStatus.FAILED)
        failed = await store.get(run.id)
        await loop.stop()
        assert failed is not None
        assert failed.error == "model returned empty decision"

    asyncio.run(scenario())
