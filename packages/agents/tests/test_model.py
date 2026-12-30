import json
import urllib.error
from typing import Self

import pytest
from agents.model import ChatModel, Observation, RuleModel, default_model
from agents.tools import default_tools


class FakeResponse:
    def __init__(self, payload: object) -> None:
        self._payload = payload

    def read(self) -> bytes:
        if isinstance(self._payload, bytes):
            return self._payload
        return json.dumps(self._payload).encode()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def test_rule_model_calls_planned_tools_then_answers() -> None:
    model = RuleModel()
    first = model.decide("计算 12 * 3", (), default_tools())
    assert first.tool_name == "calculate"
    assert first.tool_input == "12 * 3"
    done = model.decide(
        "计算 12 * 3",
        (
            Observation(
                tool_name="calculate",
                tool_input="12 * 3",
                output="36",
                error=None,
            ),
        ),
        default_tools(),
    )
    assert done.is_final
    assert done.answer == "36"


def test_rule_model_raises_when_a_tool_failed() -> None:
    model = RuleModel()
    with pytest.raises(RuntimeError, match="tool down"):
        model.decide(
            "随便说一句",
            (
                Observation(
                    tool_name="echo",
                    tool_input="hi",
                    output=None,
                    error="tool down",
                ),
            ),
            default_tools(),
        )


def test_rule_model_keeps_multi_tool_order() -> None:
    model = RuleModel()
    goal = "现在几点，并统计「hello world」的字数"
    first = model.decide(goal, (), default_tools())
    second = model.decide(
        goal,
        (
            Observation(
                tool_name="current_time",
                tool_input=goal,
                output="2026-01-01T00:00:00+00:00",
                error=None,
            ),
        ),
        default_tools(),
    )
    assert first.tool_name == "current_time"
    assert second.tool_name == "word_count"
    assert second.tool_input == "hello world"


def test_chat_model_returns_tool_then_answer() -> None:
    replies = [
        {"choices": [{"message": {"content": '{"tool":"echo","input":"hi"}'}}]},
        {"choices": [{"message": {"content": '{"answer":"hi"}'}}]},
    ]

    def opener(request: object, timeout: float) -> FakeResponse:
        del request, timeout
        return FakeResponse(replies.pop(0))

    model = ChatModel(api_key="test-key", opener=opener)
    first = model.decide("随便说一句", (), default_tools())
    second = model.decide(
        "随便说一句",
        (Observation(tool_name="echo", tool_input="hi", output="hi", error=None),),
        default_tools(),
    )
    assert first.tool_name == "echo"
    assert first.tool_input == "hi"
    assert second.answer == "hi"


def test_chat_model_reads_fenced_json_and_plain_text() -> None:
    replies = [
        {
            "choices": [
                {"message": {"content": '```json\n{"tool":"echo","input":null}\n```'}}
            ]
        },
        {"choices": [{"message": {"content": "直接回答"}}]},
        {"choices": [{"message": {"content": '["not","a","decision"]'}}]},
        {"choices": [{"message": {"content": '{"tool":"  "}'}}]},
    ]

    def opener(request: object, timeout: float) -> FakeResponse:
        del request, timeout
        return FakeResponse(replies.pop(0))

    model = ChatModel(api_key="test-key", opener=opener)
    tools = default_tools()
    fenced = model.decide("hi", (), tools)
    plain = model.decide("hi", (), tools)
    listed = model.decide("hi", (), tools)
    blank_tool = model.decide("hi", (), tools)
    assert fenced.tool_name == "echo"
    assert fenced.tool_input == ""
    assert plain.answer == "直接回答"
    assert listed.answer == '["not","a","decision"]'
    assert blank_tool.answer == '{"tool":"  "}'


def test_chat_model_includes_previous_tool_error() -> None:
    captured: dict[str, object] = {}

    def opener(request: object, timeout: float) -> FakeResponse:
        del timeout
        captured["body"] = json.loads(request.data.decode())  # type: ignore[attr-defined]
        return FakeResponse({"choices": [{"message": {"content": '{"answer":"停"}'}}]})

    model = ChatModel(api_key="test-key", opener=opener)
    decision = model.decide(
        "计算",
        (
            Observation(
                tool_name="calculate",
                tool_input="1 +",
                output=None,
                error="invalid expression",
            ),
        ),
        default_tools(),
    )
    messages = captured["body"]["messages"]  # type: ignore[index]
    assert decision.answer == "停"
    assert messages[-1]["content"] == "工具结果：invalid expression"


@pytest.mark.parametrize(
    "payload",
    [
        b"not-json",
        {"choices": []},
        {"choices": [{"message": {"content": "   "}}]},
        {"choices": [{"message": {"content": 1}}]},
    ],
)
def test_chat_model_rejects_invalid_response(payload: object) -> None:
    def opener(request: object, timeout: float) -> FakeResponse:
        del request, timeout
        return FakeResponse(payload)

    model = ChatModel(api_key="test-key", opener=opener)
    with pytest.raises(RuntimeError, match="model response"):
        model.decide("hi", (), default_tools())


def test_chat_model_wraps_request_error() -> None:
    def opener(request: object, timeout: float) -> FakeResponse:
        del request, timeout
        raise urllib.error.URLError("offline")

    model = ChatModel(api_key="test-key", opener=opener)
    with pytest.raises(RuntimeError, match="model request failed"):
        model.decide("hi", (), default_tools())


def test_default_model_uses_rule_without_api_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    model = default_model()
    assert isinstance(model, RuleModel)
    assert model.name == "rule"


def test_default_model_uses_chat_when_api_key_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", " test-key ")
    monkeypatch.setenv("OPENAI_BASE_URL", "https://example.test/v1/")
    monkeypatch.setenv("OPENAI_MODEL", "demo-model")
    model = default_model()
    assert isinstance(model, ChatModel)
    assert model.name == "demo-model"
