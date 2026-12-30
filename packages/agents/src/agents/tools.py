import ast
import operator
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime


def _divide(left: float, right: float) -> float:
    return left / right


def _power(left: float, right: float) -> float:
    return left**right


BINARY_OPERATORS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: _divide,
    ast.Mod: operator.mod,
    ast.Pow: _power,
}
UNARY_OPERATORS: dict[type[ast.unaryop], Callable[[float], float]] = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}
CURRENT_TIME = "current_time"
WORD_COUNT = "word_count"
CALCULATE = "calculate"
ECHO = "echo"


@dataclass(frozen=True)
class Tool:
    name: str
    description: str
    run: Callable[[str], str]


def current_time(tool_input: str) -> str:
    del tool_input
    return datetime.now(UTC).replace(microsecond=0).isoformat()


def word_count(tool_input: str) -> str:
    text = tool_input.strip()
    if not text:
        raise ValueError("word_count input is empty")
    if any(char.isspace() for char in text):
        count = len(text.split())
        unit = "words"
    else:
        count = len(text)
        unit = "chars"
    return f"{count} {unit}"


def calculate(tool_input: str) -> str:
    expression = tool_input.strip()
    if not expression:
        raise ValueError("calculate input is empty")
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"invalid expression: {expression}") from exc
    value = _eval_number(tree.body)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def echo(tool_input: str) -> str:
    text = tool_input.strip()
    if not text:
        raise ValueError("echo input is empty")
    return text


def default_tools() -> dict[str, Tool]:
    tools = (
        Tool(name=CURRENT_TIME, description="返回当前 UTC 时间", run=current_time),
        Tool(name=WORD_COUNT, description="统计文本的词数或字数", run=word_count),
        Tool(
            name=CALCULATE,
            description="计算含括号的 + - * / % ** 表达式",
            run=calculate,
        ),
        Tool(name=ECHO, description="原样返回目标文本", run=echo),
    )
    return {tool.name: tool for tool in tools}


def _eval_number(node: ast.AST) -> float:
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and type(node.op) in UNARY_OPERATORS:
        return UNARY_OPERATORS[type(node.op)](_eval_number(node.operand))
    if isinstance(node, ast.BinOp) and type(node.op) in BINARY_OPERATORS:
        left = _eval_number(node.left)
        right = _eval_number(node.right)
        return BINARY_OPERATORS[type(node.op)](left, right)
    raise ValueError("expression contains unsupported syntax")
