"""The disclaimer (task P2.9, architecture.md §7.5 and §10).

The disclaimer is one constant, added by code to every API response. It is never
left to the LLM (EC-P3C-12, EC-P3C-13):

- JSON object responses get a top-level "disclaimer" field, and a "notice" field
  with the "not a medical advisor / not affiliated with CDSCO" wording.
- Every response, whatever its type, also carries the X-Disclaimer header.
- The 500 handler in app.main builds its body with `with_disclaimer`, because
  Starlette runs that handler outside the middleware stack.

`strip_model_disclaimers` removes disclaimer-like sentences that a model writes
itself, so only the standard wording is shown (EC-P3C-13; used from Phase 3).
"""

from __future__ import annotations

import json
import re
from typing import Any

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

DISCLAIMER = "For information only; consult a qualified oncologist."
NOTICE = "Not a medical advisor. Not affiliated with CDSCO."
HEADER_NAME = "X-Disclaimer"

# Machine-readable documents whose shape is fixed by a specification.
_BODY_EXEMPT_PATHS = ("/openapi.json",)

_MODEL_DISCLAIMER = re.compile(
    r"[^.!?\n]*\b(for information(al)? (only|purposes)|not (a substitute for|medical advice)"
    r"|consult (a|your) (qualified )?(doctor|oncologist|physician|healthcare))[^.!?\n]*[.!?]?",
    re.IGNORECASE,
)


def with_disclaimer(body: dict[str, Any]) -> dict[str, Any]:
    """Return a copy of a JSON body with the standard disclaimer and notice set."""
    return {**body, "disclaimer": DISCLAIMER, "notice": NOTICE}


def strip_model_disclaimers(text: str) -> str:
    """Remove disclaimer sentences written by a model (EC-P3C-13)."""
    return re.sub(r"\s{2,}", " ", _MODEL_DISCLAIMER.sub("", text)).strip()


class DisclaimerMiddleware:
    """Pure ASGI middleware that adds the disclaimer to every HTTP response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        exempt = scope.get("path", "") in _BODY_EXEMPT_PATHS
        start: Message | None = None
        chunks: list[bytes] = []
        is_json = False

        async def send_wrapper(message: Message) -> None:
            nonlocal start, is_json
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers[HEADER_NAME] = DISCLAIMER
                is_json = not exempt and headers.get("content-type", "").startswith(
                    "application/json"
                )
                if not is_json:
                    await send(message)
                    return
                start = message  # held until the body is complete
                return
            if message["type"] == "http.response.body" and is_json and start is not None:
                chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                body = _add_to_json(b"".join(chunks))
                headers = MutableHeaders(scope=start)
                headers["content-length"] = str(len(body))
                await send(start)
                await send({"type": "http.response.body", "body": body, "more_body": False})
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)


def _add_to_json(raw: bytes) -> bytes:
    try:
        data = json.loads(raw) if raw else {}
    except ValueError:
        return raw
    # A bare JSON list or value is wrapped so the disclaimer can sit beside it.
    data = with_disclaimer(data if isinstance(data, dict) else {"data": data})
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
