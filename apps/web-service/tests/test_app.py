import asyncio
import os
import time
from pathlib import Path
from typing import cast

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from web_service.app import create_app, load_env_file, main, resolve_db_path

from shared import RunStore


@pytest.fixture
def db_path(tmp_path: Path) -> Path:
    return tmp_path / "runs.db"


def _wait_completed(client: TestClient, run_id: str) -> dict[str, object]:
    for _ in range(50):
        fetched = client.get(f"/runs/{run_id}")
        assert fetched.status_code == 200
        body = fetched.json()
        if body["status"] == "completed":
            return body
        time.sleep(0.01)
    raise AssertionError("run was not completed")


def _tool_names(completed: dict[str, object]) -> list[str]:
    steps = completed["steps"]
    assert type(steps) is list
    names: list[str] = []
    for step in cast(list[object], steps):
        assert type(step) is dict
        record = cast(dict[str, object], step)
        if record.get("kind") == "tool":
            tool_name = record.get("tool_name")
            assert isinstance(tool_name, str)
            names.append(tool_name)
    return names


def test_index_and_tools_describe_the_service(db_path: Path) -> None:
    with TestClient(create_app(db_path)) as client:
        index = client.get("/")
        tools = client.get("/tools")
        assert index.status_code == 200
        assert index.json() == {
            "service": "web-service",
            "docs": "/docs",
            "submit": "POST /runs",
            "model": "rule",
        }
        assert tools.status_code == 200
        assert [item["name"] for item in tools.json()] == [
            "current_time",
            "word_count",
            "calculate",
            "echo",
        ]


def test_health_reports_running_loop(db_path: Path) -> None:
    with TestClient(create_app(db_path)) as client:
        response = client.get("/health")
        assert response.status_code == 200
        assert response.json() == {"status": "ok", "loop_running": True}


def test_health_fails_when_loop_stopped(db_path: Path) -> None:
    app = create_app(db_path)
    with TestClient(app) as client:
        assert client.portal is not None
        client.portal.call(app.state.agent_loop.stop)
        response = client.get("/health")
        assert response.status_code == 503
        assert response.json()["detail"] == {"status": "error", "loop_running": False}


@pytest.mark.parametrize(
    ("goal", "expected"),
    [
        ("计算 12 * 3", "36"),
        ("随便说一句", "随便说一句"),
        ("统计「hello world」的字数", "2 words"),
    ],
)
def test_create_run_is_completed(db_path: Path, goal: str, expected: str) -> None:
    with TestClient(create_app(db_path)) as client:
        created = client.post("/runs", json={"goal": goal})
        assert created.status_code == 202
        completed = _wait_completed(client, created.json()["id"])
        assert completed["result"] == expected
        assert completed["steps"]


def test_time_and_word_count_run(db_path: Path) -> None:
    with TestClient(create_app(db_path)) as client:
        created = client.post(
            "/runs",
            json={"goal": "现在几点，并统计「hello world」的字数"},
        )
        completed = _wait_completed(client, created.json()["id"])
        assert _tool_names(completed) == ["current_time", "word_count"]
        assert "2 words" in str(completed["result"])


def test_list_runs_returns_submitted_order(db_path: Path) -> None:
    with TestClient(create_app(db_path)) as client:
        first = client.post("/runs", json={"goal": "随便说一句"})
        second = client.post("/runs", json={"goal": "计算 1 + 1"})
        _wait_completed(client, first.json()["id"])
        _wait_completed(client, second.json()["id"])
        listed = client.get("/runs")
        assert listed.status_code == 200
        assert [item["id"] for item in listed.json()] == [
            first.json()["id"],
            second.json()["id"],
        ]


def test_run_survives_service_restart(db_path: Path) -> None:
    with TestClient(create_app(db_path)) as client:
        created = client.post("/runs", json={"goal": "计算 12 * 3"})
        run_id = created.json()["id"]
        completed = _wait_completed(client, run_id)

    with TestClient(create_app(db_path)) as client:
        loaded = client.get(f"/runs/{run_id}")
        assert loaded.status_code == 200
        assert loaded.json()["goal"] == "计算 12 * 3"
        assert loaded.json()["result"] == completed["result"]
        listed = client.get("/runs")
        assert [item["id"] for item in listed.json()] == [run_id]


def test_queued_run_resumes_after_restart(db_path: Path) -> None:
    store = RunStore(db_path)
    queued = asyncio.run(store.create("计算 1 + 1"))
    store.close()

    with TestClient(create_app(db_path)) as client:
        completed = _wait_completed(client, queued.id)
        assert completed["result"] == "2"


def test_get_missing_run_returns_404(db_path: Path) -> None:
    with TestClient(create_app(db_path)) as client:
        response = client.get("/runs/missing")
        assert response.status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {"goal": "   "},
        {"goal": "任" * 2001},
    ],
)
def test_create_run_rejects_invalid_goal(
    db_path: Path, payload: dict[str, str]
) -> None:
    with TestClient(create_app(db_path)) as client:
        response = client.post("/runs", json=payload)
        assert response.status_code == 422


def test_main_loads_env_then_starts_app(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / ".env").write_text(
        'RUNS_DB_PATH=from-file.db\nOPENAI_API_KEY="from-file"\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "preset")
    called: dict[str, object] = {}

    def fake_run(app: object, host: str, port: int) -> None:
        called["is_app"] = isinstance(app, FastAPI)
        called["host"] = host
        called["port"] = port
        called["db_path"] = os.environ["RUNS_DB_PATH"]
        called["api_key"] = os.environ["OPENAI_API_KEY"]

    monkeypatch.setattr("web_service.app.uvicorn.run", fake_run)
    main()
    assert called == {
        "is_app": True,
        "host": "127.0.0.1",
        "port": 8000,
        "db_path": "from-file.db",
        "api_key": "preset",
    }


def test_load_env_file_returns_none_when_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    assert load_env_file() is None


def test_resolve_db_path_prefers_explicit_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("RUNS_DB_PATH", "from-env.db")
    assert resolve_db_path("explicit.db") == Path("explicit.db")
    assert resolve_db_path() == Path("from-env.db")


def test_create_app_reads_db_path_from_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "from-env.db"
    monkeypatch.setenv("RUNS_DB_PATH", str(db_path))
    with TestClient(create_app()) as client:
        created = client.post("/runs", json={"goal": "计算 1 + 1"})
        completed = _wait_completed(client, created.json()["id"])
        assert completed["result"] == "2"
    assert db_path.exists()
