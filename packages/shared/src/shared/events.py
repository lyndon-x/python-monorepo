from dataclasses import dataclass, field
from time import time
from uuid import uuid4

RUN_SUBMITTED = "run.submitted"


@dataclass(frozen=True)
class Event:
    kind: str
    payload: dict[str, str]
    id: str = field(default_factory=lambda: uuid4().hex)
    created_at: float = field(default_factory=time)
