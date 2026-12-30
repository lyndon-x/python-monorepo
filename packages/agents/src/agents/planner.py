import re
from dataclasses import dataclass

from agents.tools import CALCULATE, CURRENT_TIME, ECHO, WORD_COUNT

TIME_HINTS = ("几点", "时间", "now", "current time")
COUNT_HINTS = ("字数", "字符数", "word count", "统计")
CALC_HINTS = ("计算", "calculate")
QUOTE_PATTERNS = (
    re.compile(r"「([^」]+)」"),
    re.compile(r"“([^”]+)”"),
    re.compile(r'"([^"]+)"'),
    re.compile(r"'([^']+)'"),
)
EXPRESSION_PATTERN = re.compile(r"[-+*/%().\d\s]{3,}")


@dataclass(frozen=True)
class PlannedAction:
    tool_name: str
    tool_input: str


def plan_actions(goal: str) -> list[PlannedAction]:
    text = goal.strip()
    folded = text.casefold()
    actions: list[PlannedAction] = []
    if _contains(folded, TIME_HINTS):
        actions.append(PlannedAction(tool_name=CURRENT_TIME, tool_input=text))
    if _contains(folded, COUNT_HINTS):
        actions.append(
            PlannedAction(
                tool_name=WORD_COUNT, tool_input=_extract_quoted(text) or text
            )
        )
    if _contains(folded, CALC_HINTS) or _looks_like_expression(text):
        actions.append(
            PlannedAction(
                tool_name=CALCULATE,
                tool_input=_extract_expression(text) or text,
            )
        )
    if actions:
        return actions
    return [PlannedAction(tool_name=ECHO, tool_input=text)]


def _contains(text: str, hints: tuple[str, ...]) -> bool:
    return any(hint.casefold() in text for hint in hints)


def _extract_quoted(text: str) -> str | None:
    for pattern in QUOTE_PATTERNS:
        matched = pattern.search(text)
        if matched is not None:
            return matched.group(1)
    return None


def _extract_expression(text: str) -> str | None:
    matched = EXPRESSION_PATTERN.search(text)
    if matched is None:
        return None
    expression = matched.group(0).strip()
    if not any(char.isdigit() for char in expression):
        return None
    return expression


def _looks_like_expression(text: str) -> bool:
    expression = _extract_expression(text)
    if expression is None:
        return False
    return any(operator in expression for operator in "+-*/%")
