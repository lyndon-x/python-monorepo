import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from agents.loop import AgentLoop
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, ValidationInfo, field_validator
from shared.bus import EventBus
from shared.events import Event
from shared.runs import RunRecord, RunStore

from shared import events, runs

DEFAULT_DB_PATH = Path("data/runs.db")
MAX_GOAL_LENGTH = 2000


class CreateRunRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=MAX_GOAL_LENGTH)

    @field_validator("goal")
    @classmethod
    def goal_must_have_content(cls, value: str, info: ValidationInfo) -> str:
        return runs.require_text(value, info.field_name or "goal")


class RunStepResponse(BaseModel):
    index: int
    kind: str
    tool_name: str | None
    tool_input: str | None
    output: str | None
    error: str | None


class RunResponse(BaseModel):
    id: str
    goal: str
    status: str
    result: str | None
    error: str | None
    steps: list[RunStepResponse]


def _to_response(record: RunRecord) -> RunResponse:
    return RunResponse(
        id=record.id,
        goal=record.goal,
        status=record.status,
        result=record.result,
        error=record.error,
        steps=[
            RunStepResponse(
                index=step.index,
                kind=step.kind,
                tool_name=step.tool_name,
                tool_input=step.tool_input,
                output=step.output,
                error=step.error,
            )
            for step in record.steps
        ],
    )


def create_app(db_path: str | Path = DEFAULT_DB_PATH) -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        bus = EventBus()
        store = await asyncio.to_thread(RunStore, db_path)
        agent_loop = AgentLoop(bus, store)
        await agent_loop.start()
        app.state.bus = bus
        app.state.store = store
        app.state.agent_loop = agent_loop
        try:
            yield
        finally:
            await agent_loop.stop()
            await asyncio.to_thread(store.close)

    app = FastAPI(lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, str | bool]:
        loop_running = app.state.agent_loop.is_running
        if not loop_running:
            raise HTTPException(
                status_code=503,
                detail={"status": "error", "loop_running": False},
            )
        return {"status": "ok", "loop_running": True}

    @app.post("/runs", status_code=202)
    async def create_run(body: CreateRunRequest) -> RunResponse:
        record = await app.state.store.create(body.goal)
        await app.state.bus.publish(
            Event(kind=events.RUN_SUBMITTED, payload={"run_id": record.id})
        )
        return _to_response(record)

    @app.get("/runs")
    async def list_runs() -> list[RunResponse]:
        records = await app.state.store.list()
        return [_to_response(record) for record in records]

    @app.get("/runs/{run_id}")
    async def get_run(run_id: str) -> RunResponse:
        record = await app.state.store.get(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="run not found")
        return _to_response(record)

    return app


def main() -> None:
    uvicorn.run("web_service.app:app", host="127.0.0.1", port=8000)


app = create_app()
