import asyncio
import os
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import APIRouter, FastAPI, HTTPException, Request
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


def load_env_file(start: Path | None = None) -> Path | None:
    current = (start or Path.cwd()).resolve()
    env_path: Path | None = None
    for directory in (current, *current.parents):
        candidate = directory / ".env"
        if candidate.is_file():
            env_path = candidate
            break
    if env_path is None:
        return None
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue
        os.environ[key] = _unquote_env_value(value.strip())
    return env_path


def _unquote_env_value(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        return value[1:-1]
    return value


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


router = APIRouter()


@router.get("/")
async def index(request: Request) -> ServiceResponse:
    return ServiceResponse(
        service="web-service",
        docs="/docs",
        submit="POST /runs",
        model=request.app.state.agent_loop.model_name,
    )


@router.get("/health")
async def health(request: Request) -> dict[str, str | bool]:
    loop_running = request.app.state.agent_loop.is_running
    if not loop_running:
        raise HTTPException(
            status_code=503,
            detail={"status": "error", "loop_running": False},
        )
    return {"status": "ok", "loop_running": True}


@router.get("/tools")
async def list_tools(request: Request) -> list[ToolResponse]:
    return [
        ToolResponse(name=tool.name, description=tool.description)
        for tool in request.app.state.agent_loop.tools.values()
    ]


@router.post("/runs", status_code=202)
async def create_run(body: CreateRunRequest, request: Request) -> RunResponse:
    record = await request.app.state.store.create(body.goal)
    await request.app.state.bus.publish(
        Event(kind=RUN_SUBMITTED, payload={"run_id": record.id})
    )
    return _to_response(record)


@router.get("/runs")
async def list_runs(request: Request) -> list[RunResponse]:
    records = await request.app.state.store.list()
    return [_to_response(record) for record in records]


@router.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request) -> RunResponse:
    record = await request.app.state.store.get(run_id)
    if record is None:
        raise HTTPException(status_code=404, detail="run not found")
    return _to_response(record)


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
    app.include_router(router)
    return app


def main() -> None:
    load_env_file()
    uvicorn.run(create_app(), host="127.0.0.1", port=8000)


app = create_app()
