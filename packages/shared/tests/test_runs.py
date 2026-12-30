import asyncio
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from shared import (
    InvalidRunTransitionError,
    RunStatus,
    RunStore,
    require_text,
)


@pytest.fixture
def store(tmp_path: Path) -> Iterator[RunStore]:
    run_store = RunStore(tmp_path / "runs.db")
    yield run_store
    run_store.close()


def test_require_text_strips_value() -> None:
    assert require_text("  计算 1 + 1  ", "goal") == "计算 1 + 1"


def test_require_text_rejects_blank() -> None:
    with pytest.raises(ValueError, match="goal is empty"):
        require_text("   ", "goal")


def test_create_get_and_list_runs(store: RunStore) -> None:
    async def scenario() -> None:
        first = await store.create("  计算 1 + 1  ")
        second = await store.create("现在几点")

        await store.mark_running(first.id)
        stepped = await store.append_step(
            first.id,
            kind="tool",
            tool_name="calculate",
            tool_input="1 + 1",
            output="2",
        )
        loaded = await store.get(first.id)
        missing = await store.get("missing")
        listed = await store.list()
        queued = await store.list_by_status(RunStatus.QUEUED)

        assert loaded == stepped
        assert loaded is not None
        assert loaded.goal == "计算 1 + 1"
        assert loaded.status == RunStatus.RUNNING
        assert loaded.steps[0].output == "2"
        assert missing is None
        assert [item.id for item in listed] == [first.id, second.id]
        assert listed[0].steps[0].tool_name == "calculate"
        assert [item.id for item in queued] == [second.id]

    asyncio.run(scenario())


def test_steps_and_terminal_transitions(store: RunStore) -> None:
    async def scenario() -> None:
        run = await store.create("计算 2 + 3")
        running = await store.mark_running(run.id)
        assert running.status == RunStatus.RUNNING

        stepped = await store.append_step(
            run.id,
            kind="tool",
            tool_name="calculate",
            tool_input="2 + 3",
            output="5",
        )
        assert len(stepped.steps) == 1
        assert stepped.steps[0].output == "5"

        completed = await store.mark_completed(run.id, result="5")
        assert completed.status == RunStatus.COMPLETED
        assert completed.result == "5"
        assert completed.error is None

        with pytest.raises(InvalidRunTransitionError, match="expected running"):
            await store.mark_failed(run.id, error="cancelled")

        failed_run = await store.create("现在几点")
        await store.mark_running(failed_run.id)
        failed = await store.mark_failed(failed_run.id, error="cancelled")
        assert failed.status == RunStatus.FAILED
        assert failed.error == "cancelled"

    asyncio.run(scenario())


def test_illegal_transitions_and_missing_run(store: RunStore) -> None:
    async def scenario() -> None:
        run = await store.create("echo hi")
        with pytest.raises(InvalidRunTransitionError, match="expected running"):
            await store.mark_completed(run.id, result="hi")
        with pytest.raises(InvalidRunTransitionError, match="expected running"):
            await store.append_step(run.id, kind="plan", output="echo")
        with pytest.raises(KeyError):
            await store.mark_running("missing")
        with pytest.raises(KeyError):
            await store.append_step("missing", kind="plan", output="echo")

    asyncio.run(scenario())


def test_store_persists_across_reopen(tmp_path: Path) -> None:
    async def scenario() -> None:
        path = tmp_path / "runs.db"
        first = RunStore(path)
        run = await first.create("计算 2 + 3")
        await first.mark_running(run.id)
        await first.append_step(
            run.id,
            kind="tool",
            tool_name="calculate",
            tool_input="2 + 3",
            output="5",
        )
        await first.mark_completed(run.id, result="5")
        first.close()

        second = RunStore(path)
        loaded = await second.get(run.id)
        second.close()
        assert loaded is not None
        assert loaded.goal == "计算 2 + 3"
        assert loaded.status == RunStatus.COMPLETED
        assert loaded.result == "5"
        assert loaded.steps[0].tool_name == "calculate"

    asyncio.run(scenario())


def test_store_context_manager_closes(tmp_path: Path) -> None:
    path = tmp_path / "runs.db"
    with RunStore(path) as store:
        created = asyncio.run(store.create("echo hi"))
        assert created.goal == "echo hi"
    with pytest.raises(sqlite3.ProgrammingError):
        asyncio.run(store.get(created.id))
