import asyncio
import sqlite3
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Self
from uuid import uuid4


class RunStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"


class InvalidRunTransitionError(ValueError):
    pass


@dataclass(frozen=True)
class RunStep:
    index: int
    kind: str
    tool_name: str | None
    tool_input: str | None
    output: str | None
    error: str | None


@dataclass(frozen=True)
class RunRecord:
    id: str
    goal: str
    status: RunStatus
    result: str | None = None
    error: str | None = None
    steps: tuple[RunStep, ...] = ()


def require_text(value: str, field_name: str) -> str:
    stripped = value.strip()
    if not stripped:
        raise ValueError(f"{field_name} is empty")
    return stripped


class RunStore:
    def __init__(self, path: str | Path) -> None:
        self._path = Path(path)
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._conn = sqlite3.connect(self._path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS runs (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                id TEXT NOT NULL UNIQUE,
                goal TEXT NOT NULL,
                status TEXT NOT NULL,
                result TEXT,
                error TEXT
            )
            """
        )
        self._conn.execute(
            """
            CREATE TABLE IF NOT EXISTS run_steps (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                step_index INTEGER NOT NULL,
                kind TEXT NOT NULL,
                tool_name TEXT,
                tool_input TEXT,
                output TEXT,
                error TEXT
            )
            """
        )
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    async def create(self, goal: str) -> RunRecord:
        record = RunRecord(
            id=uuid4().hex,
            goal=require_text(goal, "goal"),
            status=RunStatus.QUEUED,
        )
        await self._execute(
            """
            INSERT INTO runs (id, goal, status, result, error)
            VALUES (?, ?, ?, ?, ?)
            """,
            (record.id, record.goal, record.status, record.result, record.error),
        )
        return record

    async def get(self, run_id: str) -> RunRecord | None:
        row = await self._fetchone("SELECT * FROM runs WHERE id = ?", (run_id,))
        if row is None:
            return None
        steps = await self._load_steps(run_id)
        return _record_from_row(row, steps)

    async def list(self) -> list[RunRecord]:
        rows = await self._fetchall("SELECT * FROM runs ORDER BY seq")
        return await self._records_with_steps(rows)

    async def list_by_status(self, status: RunStatus) -> list[RunRecord]:
        rows = await self._fetchall(
            "SELECT * FROM runs WHERE status = ? ORDER BY seq",
            (status,),
        )
        return await self._records_with_steps(rows)

    async def mark_running(self, run_id: str) -> RunRecord:
        return await self._transition(
            run_id, expected=RunStatus.QUEUED, status=RunStatus.RUNNING
        )

    async def append_step(
        self,
        run_id: str,
        *,
        kind: str,
        tool_name: str | None = None,
        tool_input: str | None = None,
        output: str | None = None,
        error: str | None = None,
    ) -> RunRecord:
        async with self._lock:
            row = await asyncio.to_thread(self._select_run, run_id)
            if row is None:
                raise KeyError(run_id)
            current = _record_from_row(
                row, await asyncio.to_thread(self._select_steps, run_id)
            )
            if current.status != RunStatus.RUNNING:
                raise InvalidRunTransitionError(
                    f"{run_id} is {current.status}, expected {RunStatus.RUNNING}"
                )
            step = RunStep(
                index=len(current.steps) + 1,
                kind=kind,
                tool_name=tool_name,
                tool_input=tool_input,
                output=output,
                error=error,
            )
            await asyncio.to_thread(self._insert_step, run_id, step)
            return _record_from_row(row, (*current.steps, step))

    async def mark_completed(self, run_id: str, *, result: str) -> RunRecord:
        return await self._transition(
            run_id,
            expected=RunStatus.RUNNING,
            status=RunStatus.COMPLETED,
            result=result,
            error=None,
        )

    async def mark_failed(self, run_id: str, *, error: str) -> RunRecord:
        return await self._transition(
            run_id,
            expected=RunStatus.RUNNING,
            status=RunStatus.FAILED,
            error=error,
        )

    async def _transition(
        self,
        run_id: str,
        *,
        expected: RunStatus,
        status: RunStatus,
        result: str | None = None,
        error: str | None = None,
    ) -> RunRecord:
        async with self._lock:
            row = await asyncio.to_thread(self._select_run, run_id)
            if row is None:
                raise KeyError(run_id)
            current = _record_from_row(
                row, await asyncio.to_thread(self._select_steps, run_id)
            )
            if current.status != expected:
                raise InvalidRunTransitionError(
                    f"{run_id} is {current.status}, expected {expected}"
                )
            next_result = (
                current.result
                if result is None and status != RunStatus.COMPLETED
                else result
            )
            next_error = error if status == RunStatus.FAILED else None
            if status == RunStatus.RUNNING:
                next_result = current.result
                next_error = current.error
            updated = RunRecord(
                id=current.id,
                goal=current.goal,
                status=status,
                result=next_result,
                error=next_error,
                steps=current.steps,
            )
            await asyncio.to_thread(self._update_run, updated)
            return updated

    async def _execute(self, sql: str, params: tuple[object, ...]) -> None:
        async with self._lock:
            await asyncio.to_thread(self._execute_sync, sql, params)

    async def _fetchone(
        self, sql: str, params: tuple[object, ...]
    ) -> sqlite3.Row | None:
        async with self._lock:
            return await asyncio.to_thread(self._fetchone_sync, sql, params)

    async def _fetchall(
        self, sql: str, params: tuple[object, ...] = ()
    ) -> list[sqlite3.Row]:
        async with self._lock:
            return await asyncio.to_thread(self._fetchall_sync, sql, params)

    async def _load_steps(self, run_id: str) -> tuple[RunStep, ...]:
        async with self._lock:
            return await asyncio.to_thread(self._select_steps, run_id)

    async def _records_with_steps(self, rows: list[sqlite3.Row]) -> list[RunRecord]:
        async with self._lock:
            steps_by_run = await asyncio.to_thread(self._select_all_steps)
        return [_record_from_row(row, steps_by_run.get(row["id"], ())) for row in rows]

    def _execute_sync(self, sql: str, params: tuple[object, ...]) -> None:
        self._conn.execute(sql, params)
        self._conn.commit()

    def _fetchone_sync(
        self, sql: str, params: tuple[object, ...]
    ) -> sqlite3.Row | None:
        return self._conn.execute(sql, params).fetchone()

    def _fetchall_sync(self, sql: str, params: tuple[object, ...]) -> list[sqlite3.Row]:
        return list(self._conn.execute(sql, params).fetchall())

    def _select_run(self, run_id: str) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM runs WHERE id = ?", (run_id,)
        ).fetchone()

    def _select_all_steps(self) -> dict[str, tuple[RunStep, ...]]:
        rows = self._conn.execute(
            """
            SELECT run_id, step_index, kind, tool_name, tool_input, output, error
            FROM run_steps
            ORDER BY run_id, step_index
            """
        ).fetchall()
        grouped: dict[str, list[RunStep]] = {}
        for row in rows:
            grouped.setdefault(row["run_id"], []).append(_step_from_row(row))
        return {run_id: tuple(steps) for run_id, steps in grouped.items()}

    def _select_steps(self, run_id: str) -> tuple[RunStep, ...]:
        rows = self._conn.execute(
            """
            SELECT step_index, kind, tool_name, tool_input, output, error
            FROM run_steps
            WHERE run_id = ?
            ORDER BY step_index
            """,
            (run_id,),
        ).fetchall()
        return tuple(_step_from_row(row) for row in rows)

    def _insert_step(self, run_id: str, step: RunStep) -> None:
        self._conn.execute(
            """
            INSERT INTO run_steps (
                run_id, step_index, kind, tool_name, tool_input, output, error
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                step.index,
                step.kind,
                step.tool_name,
                step.tool_input,
                step.output,
                step.error,
            ),
        )
        self._conn.commit()

    def _update_run(self, record: RunRecord) -> None:
        self._conn.execute(
            """
            UPDATE runs
            SET status = ?, result = ?, error = ?
            WHERE id = ?
            """,
            (record.status, record.result, record.error, record.id),
        )
        self._conn.commit()


def _step_from_row(row: sqlite3.Row) -> RunStep:
    return RunStep(
        index=row["step_index"],
        kind=row["kind"],
        tool_name=row["tool_name"],
        tool_input=row["tool_input"],
        output=row["output"],
        error=row["error"],
    )


def _record_from_row(row: sqlite3.Row, steps: tuple[RunStep, ...]) -> RunRecord:
    return RunRecord(
        id=row["id"],
        goal=row["goal"],
        status=RunStatus(row["status"]),
        result=row["result"],
        error=row["error"],
        steps=steps,
    )
