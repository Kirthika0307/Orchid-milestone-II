"""Embeddings (P3.1) and the Groq client's handling of SDK replies (P3.4)."""

from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import BaseModel

from app.llm.client import GroqClient, LLMError
from ingestion.embeddings import EmbeddingUnavailable, HashingEmbedder, load_embedder


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def test_hashing_embedder_is_normalised_and_deterministic() -> None:
    e = HashingEmbedder(dim=384)
    a = e.embed_query("trastuzumab breast cancer")
    assert len(a) == 384 and math.isclose(math.sqrt(sum(v * v for v in a)), 1.0)
    assert a == e.embed_passages(["trastuzumab breast cancer"])[0]
    assert cosine(a, e.embed_query("breast cancer trastuzumab biosimilar")) > cosine(
        a, e.embed_query("insulin diabetes")
    )


def test_wrong_dimension_or_off_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    # EC-P3A-13: never write vectors that do not fit the column.
    from ingestion import embeddings

    monkeypatch.setattr(embeddings, "HashingEmbedder", lambda dim: HashingEmbedder(dim=768))
    with pytest.raises(EmbeddingUnavailable, match="768-dimensional"):
        embeddings._build("hashing", "x", 384)
    with pytest.raises(EmbeddingUnavailable):
        load_embedder("none", "x", 384)


class Out(BaseModel):
    value: str


class FakeCompletions:
    def __init__(self, response: Any = None, error: Exception | None = None):
        self.response, self.error, self.kwargs = response, error, {}

    def create(self, **kwargs: Any) -> Any:
        self.kwargs = kwargs
        if self.error:
            raise self.error
        return self.response


class FakeGroqError(Exception):
    pass


def client_with(
    response: Any = None,
    error: Exception | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> tuple[GroqClient, FakeCompletions]:
    completions = FakeCompletions(response, error)
    sdk = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    fake_module = SimpleNamespace(
        Groq=lambda **_: SimpleNamespace(with_options=lambda **_: sdk),
        APITimeoutError=type("APITimeoutError", (FakeGroqError,), {}),
        AuthenticationError=type("AuthenticationError", (FakeGroqError,), {}),
        BadRequestError=type("BadRequestError", (FakeGroqError,), {}),
        RateLimitError=type("RateLimitError", (FakeGroqError,), {}),
        APIConnectionError=type("APIConnectionError", (FakeGroqError,), {}),
        APIStatusError=type("APIStatusError", (FakeGroqError,), {}),
    )
    if monkeypatch is not None:
        monkeypatch.setitem(__import__("sys").modules, "groq", fake_module)
    client = GroqClient("test-key")
    return client, completions


def response(stop: str, *, content: str | None = None, tool_calls: list[Any] | None = None) -> Any:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                finish_reason=stop,
                message=SimpleNamespace(
                    content=content,
                    refusal=None,
                    tool_calls=tool_calls,
                ),
            )
        ],
        model="openai/gpt-oss-120b",
        usage=SimpleNamespace(prompt_tokens=10, completion_tokens=5),
    )


def call(client: GroqClient, **extra: Any) -> Any:
    return client.generate_structured(
        model="openai/gpt-oss-120b",
        system="s",
        user="u",
        output=Out,
        max_tokens=100,
        effort="low",
        timeout_s=5,
        purpose="test",
        **extra,
    )


def test_json_schema_output_is_parsed_and_usage_is_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client, completions = client_with(
        response("stop", content='{"value":"ok"}'), monkeypatch=monkeypatch
    )
    monkeypatch.setattr("app.core.ops.record_llm_usage", lambda *_: None)
    result = call(client)
    assert result.parsed.value == "ok" and result.usage.input_tokens == 10
    assert completions.kwargs["response_format"]["type"] == "json_schema"
    assert "temperature" not in completions.kwargs
    assert completions.kwargs["model"] == "openai/gpt-oss-120b"


def test_required_tool_call_is_forced_and_validated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tool_call = SimpleNamespace(
        function=SimpleNamespace(name="set_search_filters", arguments='{"value":"ok"}')
    )
    client, completions = client_with(
        response("stop", tool_calls=[tool_call]), monkeypatch=monkeypatch
    )
    monkeypatch.setattr("app.core.ops.record_llm_usage", lambda *_: None)

    result = call(client, tool_name="set_search_filters")

    assert result.parsed.value == "ok"
    assert completions.kwargs["tool_choice"]["function"]["name"] == "set_search_filters"


@pytest.mark.parametrize(("stop", "kind"), [("refusal", "refusal"), ("max_tokens", "truncated")])
def test_refusal_and_truncation_are_errors(
    monkeypatch: pytest.MonkeyPatch, stop: str, kind: str
) -> None:
    client, _ = client_with(response(stop), monkeypatch=monkeypatch)
    monkeypatch.setattr("app.core.ops.record_llm_usage", lambda *_: None)
    with pytest.raises(LLMError) as raised:
        call(client)
    assert raised.value.kind == kind


def test_sdk_timeout_is_mapped_to_llm_error(monkeypatch: pytest.MonkeyPatch) -> None:
    client, completions = client_with(monkeypatch=monkeypatch)
    import sys

    completions.error = sys.modules["groq"].APITimeoutError()
    with pytest.raises(LLMError) as raised:
        call(client)
    assert raised.value.kind == "timeout"
