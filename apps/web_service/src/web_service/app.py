import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, Field, ValidationInfo, field_validator

from agents import AgentLoop, Model, default_model
from shared import RUN_SUBMITTED, Event, EventBus, RunRecord, RunStore, require_text

DEFAULT_DB_PATH = Path("data/runs.db")
MAX_GOAL_LENGTH = 2000


class CreateRunRequest(BaseModel):
    goal: str = Field(min_length=1, max_length=MAX_GOAL_LENGTH)

    @field_validator("goal")
    @classmethod
    def goal_must_have_content(cls, value: str, info: ValidationInfo) -> str:
        return require_text(value, info.field_name or "goal")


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


class ToolResponse(BaseModel):
    name: str
    description: str


class ServiceResponse(BaseModel):
    service: str
    docs: str
    submit: str
    model: str


def resolve_db_path(db_path: str | Path | None = None) -> Path:
    if db_path is not None:
        return Path(db_path)
    return Path(os.environ.get("RUNS_DB_PATH", DEFAULT_DB_PATH))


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


def create_app(
    db_path: str | Path | None = None,
    model: Model | None = None,
) -> FastAPI:
    resolved_db_path = resolve_db_path(db_path)
    resolved_model = model if model is not None else default_model()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncGenerator[None]:
        bus = EventBus()
        store = await asyncio.to_thread(RunStore, resolved_db_path)
        agent_loop = AgentLoop(bus, store, model=resolved_model)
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

    async def index() -> ServiceResponse:
        return ServiceResponse(
            service="web-service",
            docs="/docs",
            submit="POST /runs",
            model=app.state.agent_loop.model_name,
        )

    async def health() -> dict[str, str | bool]:
        loop_running = app.state.agent_loop.is_running
        if not loop_running:
            raise HTTPException(
                status_code=503,
                detail={"status": "error", "loop_running": False},
            )
        return {"status": "ok", "loop_running": True}

    async def list_tools() -> list[ToolResponse]:
        return [
            ToolResponse(name=tool.name, description=tool.description)
            for tool in app.state.agent_loop.tools.values()
        ]

    async def create_run(body: CreateRunRequest) -> RunResponse:
        record = await app.state.store.create(body.goal)
        await app.state.bus.publish(
            Event(kind=RUN_SUBMITTED, payload={"run_id": record.id})
        )
        return _to_response(record)

    async def list_runs() -> list[RunResponse]:
        records = await app.state.store.list()
        return [_to_response(record) for record in records]

    async def get_run(run_id: str) -> RunResponse:
        record = await app.state.store.get(run_id)
        if record is None:
            raise HTTPException(status_code=404, detail="run not found")
        return _to_response(record)

    app.add_api_route("/", index, methods=["GET"])
    app.add_api_route("/health", health, methods=["GET"])
    app.add_api_route("/tools", list_tools, methods=["GET"])
    app.add_api_route("/runs", create_run, methods=["POST"], status_code=202)
    app.add_api_route("/runs", list_runs, methods=["GET"])
    app.add_api_route("/runs/{run_id}", get_run, methods=["GET"])

    return app


def main() -> None:
    uvicorn.run("web_service.app:app", host="127.0.0.1", port=8000)


app = create_app()
