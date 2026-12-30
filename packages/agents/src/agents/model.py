import json
import os
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Protocol, Self, cast

from agents.planner import plan_actions
from agents.tools import Tool

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_CHAT_MODEL = "gpt-4o-mini"
REQUEST_TIMEOUT_SECONDS = 30


@dataclass(frozen=True)
class Observation:
    tool_name: str
    tool_input: str
    output: str | None
    error: str | None


@dataclass(frozen=True)
class ModelDecision:
    tool_name: str | None = None
    tool_input: str | None = None
    answer: str | None = None

    @property
    def is_final(self) -> bool:
        return self.answer is not None


class Model(Protocol):
    name: str

    def decide(
        self,
        goal: str,
        observations: Sequence[Observation],
        available_tools: Mapping[str, Tool],
    ) -> ModelDecision: ...


class RuleModel:
    name = "rule"

    def decide(
        self,
        goal: str,
        observations: Sequence[Observation],
        available_tools: Mapping[str, Tool],
    ) -> ModelDecision:
        del available_tools
        failed = next((item for item in observations if item.error), None)
        if failed is not None:
            raise RuntimeError(failed.error)
        actions = plan_actions(goal)
        if len(observations) < len(actions):
            action = actions[len(observations)]
            return ModelDecision(
                tool_name=action.tool_name, tool_input=action.tool_input
            )
        outputs = [item.output or "" for item in observations]
        return ModelDecision(answer="\n".join(outputs))


class _HttpResponse(Protocol):
    def read(self) -> bytes: ...

    def __enter__(self) -> Self: ...

    def __exit__(self, *exc: object) -> None: ...


class ChatModel:
    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = DEFAULT_BASE_URL,
        model: str = DEFAULT_CHAT_MODEL,
        timeout: float = REQUEST_TIMEOUT_SECONDS,
        opener: Callable[..., _HttpResponse] | None = None,
    ) -> None:
        self.name = model
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._opener = (
            opener
            if opener is not None
            else cast(Callable[..., _HttpResponse], urllib.request.urlopen)
        )

    def decide(
        self,
        goal: str,
        observations: Sequence[Observation],
        available_tools: Mapping[str, Tool],
    ) -> ModelDecision:
        payload: dict[str, object] = {
            "model": self.name,
            "messages": _build_messages(goal, observations, available_tools),
        }
        content = self._complete(payload)
        return _parse_decision(content)

    def _complete(self, payload: dict[str, object]) -> str:
        request = urllib.request.Request(
            f"{self._base_url}/chat/completions",
            data=json.dumps(payload).encode(),
            headers={
                "Authorization": f"Bearer {self._api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with self._opener(request, timeout=self._timeout) as response:
                raw = response.read()
        except urllib.error.URLError as exc:
            raise RuntimeError(f"model request failed: {exc.reason}") from exc
        try:
            content = _message_content(json.loads(raw.decode()))
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as exc:
            raise RuntimeError("model response is invalid") from exc
        if not content.strip():
            raise RuntimeError("model response is empty")
        return content


def default_model() -> RuleModel | ChatModel:
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return RuleModel()
    return ChatModel(
        api_key=api_key,
        base_url=os.environ.get("OPENAI_BASE_URL", DEFAULT_BASE_URL),
        model=os.environ.get("OPENAI_MODEL", DEFAULT_CHAT_MODEL),
    )


def _build_messages(
    goal: str,
    observations: Sequence[Observation],
    available_tools: Mapping[str, Tool],
) -> list[dict[str, str]]:
    tool_lines = [
        f"- {tool.name}: {tool.description}" for tool in available_tools.values()
    ]
    system = (
        "你是一个会调用工具的助手。每次只做一件事。\n"
        "可用工具：\n" + "\n".join(tool_lines) + "\n如果需要工具，只返回 JSON："
        '{"tool":"工具名","input":"输入"}\n'
        "如果已经可以回答，只返回 JSON："
        '{"answer":"最终回答"}\n'
        "不要输出其它文字。"
    )
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": goal},
    ]
    for item in observations:
        result = item.output if item.error is None else item.error
        messages.append(
            {
                "role": "assistant",
                "content": json.dumps(
                    {"tool": item.tool_name, "input": item.tool_input},
                    ensure_ascii=False,
                ),
            }
        )
        messages.append({"role": "user", "content": f"工具结果：{result}"})
    return messages


def _message_content(body: object) -> str:
    choices = _items(_lookup(body, "choices"))
    if choices is None or not choices:
        raise TypeError("choices is missing")
    content = _lookup(_lookup(choices[0], "message"), "content")
    if not isinstance(content, str):
        raise TypeError("content is missing")
    return content


def _parse_decision(content: str) -> ModelDecision:
    text = _extract_json(content)
    try:
        loaded: object = json.loads(text)
    except json.JSONDecodeError:
        return ModelDecision(answer=text)
    fields = _mapping(loaded)
    if fields is None:
        return ModelDecision(answer=text)
    answer = fields.get("answer")
    if isinstance(answer, str) and answer.strip():
        return ModelDecision(answer=answer.strip())
    tool_name = fields.get("tool")
    if isinstance(tool_name, str) and tool_name.strip():
        tool_input = fields.get("input", "")
        return ModelDecision(
            tool_name=tool_name.strip(),
            tool_input="" if tool_input is None else str(tool_input),
        )
    return ModelDecision(answer=text)


def _lookup(value: object, name: str) -> object:
    fields = _mapping(value)
    if fields is None:
        raise TypeError(f"{name} is missing")
    return fields.get(name)


def _mapping(value: object) -> dict[str, object] | None:
    if type(value) is not dict:
        return None
    raw = cast(dict[object, object], value)
    return {key: item for key, item in raw.items() if isinstance(key, str)}


def _items(value: object) -> list[object] | None:
    if type(value) is not list:
        return None
    return cast(list[object], value)


def _extract_json(content: str) -> str:
    text = content.strip()
    if not text.startswith("```"):
        return text
    lines = [line for line in text.splitlines() if not line.startswith("```")]
    return "\n".join(lines).strip()
