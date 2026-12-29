import asyncio
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from web_service.app import create_app, main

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


def _tool_names(completed: dict[str, object]) -> list[object]:
    steps = completed["steps"]
    assert isinstance(steps, list)
    return [step["tool_name"] for step in steps if step["kind"] == "tool"]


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


def test_main_starts_uvicorn(monkeypatch: pytest.MonkeyPatch) -> None:
    called: dict[str, object] = {}

    def fake_run(app: str, host: str, port: int) -> None:
        called["app"] = app
        called["host"] = host
        called["port"] = port

    monkeypatch.setattr("web_service.app.uvicorn.run", fake_run)
    main()
    assert called == {
        "app": "web_service.app:app",
        "host": "127.0.0.1",
        "port": 8000,
    }
