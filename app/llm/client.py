"""Groq-backed structured generation behind the provider-neutral LLM interface."""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

ErrorKind = Literal[
    "not_configured",
    "timeout",
    "unavailable",
    "refusal",
    "truncated",
    "invalid_output",
    "bad_request",
]


class LLMError(RuntimeError):
    def __init__(self, kind: ErrorKind, message: str = ""):
        super().__init__(f"{kind}: {message}" if message else kind)
        self.kind: ErrorKind = kind


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_input_tokens: int = 0


@dataclass
class LLMResult[T: BaseModel]:
    parsed: T
    model: str
    stop_reason: str | None
    usage: Usage = field(default_factory=Usage)
    latency_ms: float = 0.0


class LLMClient(Protocol):
    def generate_structured(
        self,
        *,
        model: str,
        system: str,
        user: str,
        output: type[T],
        max_tokens: int,
        effort: str,
        timeout_s: float,
        purpose: str,
        server_fallback: bool = False,
        tool_name: str | None = None,
    ) -> LLMResult[T]: ...


def _strict_schema(output: type[BaseModel]) -> dict[str, Any]:
    """Prepare Pydantic JSON schema for strict OpenAI-compatible structured outputs."""
    schema = output.model_json_schema()

    def normalize(node: Any) -> None:
        if isinstance(node, dict):
            properties = node.get("properties")
            if isinstance(properties, dict):
                node["additionalProperties"] = False
                node["required"] = list(properties)
                for child in properties.values():
                    normalize(child)
            for key in ("items", "anyOf", "oneOf", "allOf", "$defs"):
                value = node.get(key)
                if isinstance(value, dict):
                    normalize(value)
                elif isinstance(value, list):
                    for child in value:
                        normalize(child)

    normalize(schema)
    return schema


def _schema_name(output: type[BaseModel]) -> str:
    return re.sub(r"[^a-zA-Z0-9_-]", "_", output.__name__)[:64]


class GroqClient:
    """`LLMClient` implementation using Groq's OpenAI-compatible chat completions API."""

    def __init__(self, api_key: str, *, max_retries: int = 1):
        import groq

        self._groq = groq
        self._client = groq.Groq(api_key=api_key, max_retries=max_retries)

    def generate_structured(
        self,
        *,
        model: str,
        system: str,
        user: str,
        output: type[T],
        max_tokens: int,
        effort: str,
        timeout_s: float,
        purpose: str,
        server_fallback: bool = False,
        tool_name: str | None = None,
    ) -> LLMResult[T]:
        del effort, server_fallback
        schema = _strict_schema(output)
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
        }
        if tool_name:
            kwargs["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": tool_name,
                        "description": "Return the requested structured result.",
                        "strict": True,
                        "parameters": schema,
                    },
                }
            ]
            kwargs["tool_choice"] = {
                "type": "function",
                "function": {"name": tool_name},
            }
        else:
            kwargs["response_format"] = {
                "type": "json_schema",
                "json_schema": {
                    "name": _schema_name(output),
                    "strict": True,
                    "schema": schema,
                },
            }

        client = self._client.with_options(timeout=timeout_s)
        start = time.perf_counter()
        try:
            response = client.chat.completions.create(**kwargs)
        except self._groq.APITimeoutError as exc:
            raise LLMError("timeout", type(exc).__name__) from exc
        except self._groq.AuthenticationError as exc:
            raise LLMError("not_configured", "the API key was rejected") from exc
        except self._groq.BadRequestError as exc:
            logger.error("Groq request rejected (%s, HTTP %s)", purpose, exc.status_code)
            raise LLMError("bad_request", "request rejected") from exc
        except (self._groq.RateLimitError, self._groq.APIConnectionError) as exc:
            raise LLMError("unavailable", type(exc).__name__) from exc
        except self._groq.APIStatusError as exc:
            raise LLMError("unavailable", f"HTTP {exc.status_code}") from exc
        latency_ms = (time.perf_counter() - start) * 1000

        choice = response.choices[0]
        message = choice.message
        served_by = str(getattr(response, "model", model))
        usage = Usage(
            input_tokens=getattr(response.usage, "prompt_tokens", 0) or 0,
            output_tokens=getattr(response.usage, "completion_tokens", 0) or 0,
        )
        logger.info(
            "llm_call provider=groq purpose=%s model=%s stop=%s in=%d out=%d ms=%.0f request=%s",
            purpose,
            served_by,
            choice.finish_reason,
            usage.input_tokens,
            usage.output_tokens,
            latency_ms,
            getattr(response, "_request_id", None),
        )
        from app.core.ops import record_llm_usage

        record_llm_usage(served_by, usage.input_tokens, usage.output_tokens)

        if getattr(message, "refusal", None) or choice.finish_reason in (
            "refusal",
            "content_filter",
        ):
            raise LLMError("refusal")
        if choice.finish_reason in ("length", "max_tokens"):
            raise LLMError("truncated", f"max_tokens={max_tokens}")

        try:
            if tool_name:
                calls = message.tool_calls or []
                if len(calls) != 1 or calls[0].function.name != tool_name:
                    raise LLMError("invalid_output", "required tool call was not returned")
                data = json.loads(calls[0].function.arguments)
            else:
                if not message.content:
                    raise LLMError("invalid_output", "empty structured response")
                data = json.loads(message.content)
            parsed = output.model_validate(data)
        except LLMError:
            raise
        except (json.JSONDecodeError, ValidationError, TypeError) as exc:
            raise LLMError("invalid_output", type(exc).__name__) from exc

        return LLMResult(
            parsed=parsed,
            model=served_by,
            stop_reason=choice.finish_reason,
            usage=usage,
            latency_ms=latency_ms,
        )


def make_client(api_key: str | None) -> LLMClient | None:
    """Return the Groq client, or None when no key is configured."""
    return GroqClient(api_key) if api_key else None
