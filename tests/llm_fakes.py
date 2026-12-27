"""A scripted stand-in for the LLM client, shared by unit and integration tests."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel

from app.llm.client import LLMError, LLMResult, Usage

Reply = BaseModel | LLMError | Callable[[dict[str, Any]], BaseModel]


@dataclass
class FakeLLM:
    """Returns the scripted replies per purpose ("parse", "answer"), in order.

    A reply is an output model instance, an LLMError to raise, or a function of the call's
    arguments that returns an output. The last reply repeats once the script runs out.
    """

    replies: dict[str, list[Reply]] = field(default_factory=dict)
    calls: list[dict[str, Any]] = field(default_factory=list)

    def generate_structured(self, **kwargs: Any) -> LLMResult[Any]:
        self.calls.append(kwargs)
        script = self.replies.get(kwargs["purpose"])
        if not script:
            raise LLMError("unavailable", f"no scripted reply for {kwargs['purpose']}")
        reply = script.pop(0) if len(script) > 1 else script[0]
        if isinstance(reply, LLMError):
            raise reply
        if callable(reply) and not isinstance(reply, BaseModel):
            reply = reply(kwargs)
        assert isinstance(reply, kwargs["output"])
        return LLMResult(parsed=reply, model=kwargs["model"], stop_reason="end_turn", usage=Usage())

    def count(self, purpose: str) -> int:
        return sum(1 for c in self.calls if c["purpose"] == purpose)
