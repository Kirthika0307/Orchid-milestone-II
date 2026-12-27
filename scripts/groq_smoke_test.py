"""Check Groq tool calling and JSON-schema output with non-sensitive synthetic prompts."""

from __future__ import annotations

import argparse
import os
import sys
from typing import Literal

from pydantic import BaseModel

from app.llm.client import GroqClient, LLMError

SUPPORTED_MODELS = ("openai/gpt-oss-120b", "qwen/qwen3.6-27b")


class SmokeOutput(BaseModel):
    result: Literal["ok"]


def check_mode(client: GroqClient, model: str, *, tool_call: bool) -> None:
    mode = "tool_call" if tool_call else "json_schema"
    result = client.generate_structured(
        model=model,
        system='Return the required result with the value "ok".',
        user='Set result to "ok".',
        output=SmokeOutput,
        max_tokens=128,
        effort="low",
        timeout_s=30,
        purpose=f"deployment_smoke_{mode}",
        tool_name="confirm_smoke_result" if tool_call else None,
    )
    if result.parsed.result != "ok":
        raise LLMError("invalid_output", "smoke result did not match")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--model",
        action="append",
        choices=SUPPORTED_MODELS,
        help="Model to test; repeat to test multiple models (default: both supported models).",
    )
    args = parser.parse_args()
    api_key = os.environ.get("GROQ_API_KEY")
    if not api_key:
        parser.error("GROQ_API_KEY must be set in the environment.")

    client = GroqClient(api_key, max_retries=0)
    failed = False
    for model in args.model or SUPPORTED_MODELS:
        for tool_call in (True, False):
            mode = "tool_call" if tool_call else "json_schema"
            try:
                check_mode(client, model, tool_call=tool_call)
            except LLMError as exc:
                print(f"FAIL {model} {mode}: {exc.kind}", file=sys.stderr)
                failed = True
            else:
                print(f"PASS {model} {mode}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
