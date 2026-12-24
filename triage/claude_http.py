"""Minimal async client for the Claude Messages API, built on httpx.

Used instead of the official `anthropic` SDK so the project has no compiled
dependencies: some Windows machines (Smart App Control / WDAC) refuse to load
the SDK's compiled `jiter` module. Responses come back with the same shape
the SDK returns (`.content` blocks, `.stop_reason`, `.usage`), so callers can
use either.
"""

from __future__ import annotations

import asyncio
import os
from types import SimpleNamespace as NS
from typing import Any

import httpx

API_VERSION = "2023-06-01"
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}


class ClaudeAPIError(Exception):
    pass


def block_to_param(block: Any) -> dict:
    """Turn a response block (SDK object, namespace or dict) back into request JSON."""
    if isinstance(block, dict):
        return block
    btype = getattr(block, "type", None)
    if btype == "text":
        return {"type": "text", "text": block.text}
    if btype == "tool_use":
        return {"type": "tool_use", "id": block.id, "name": block.name, "input": dict(block.input)}
    if hasattr(block, "model_dump"):
        return block.model_dump(exclude_none=True)
    if isinstance(block, NS):  # any other block type (e.g. thinking): send back exactly as received
        return dict(vars(block))
    raise TypeError(f"Cannot serialise content block of type {btype!r}")


def _message_param(m: dict) -> dict:
    content = m["content"]
    if not isinstance(content, str):
        content = [block_to_param(b) for b in content]
    return {"role": m["role"], "content": content}


def _to_ns(data: dict) -> NS:
    blocks = [NS(**b) for b in data.get("content", [])]
    u = data.get("usage") or {}
    return NS(
        id=data.get("id"),
        model=data.get("model"),
        content=blocks,
        stop_reason=data.get("stop_reason"),
        usage=NS(input_tokens=u.get("input_tokens", 0), output_tokens=u.get("output_tokens", 0)),
    )


class ClaudeHTTP:
    def __init__(self, api_key: str, base_url: str | None = None, timeout: float = 120,
                 transport: httpx.AsyncBaseTransport | None = None, max_retries: int = 3):
        self.api_key = api_key
        self.base_url = (base_url or os.getenv("ANTHROPIC_BASE_URL") or "https://api.anthropic.com").rstrip("/")
        self.timeout = timeout
        self.transport = transport
        self.max_retries = max_retries
        self.messages = self  # so `client.messages.create(...)` works like the SDK

    async def create(self, **kwargs: Any) -> NS:
        payload = {k: v for k, v in kwargs.items() if v is not None}
        payload["messages"] = [_message_param(m) for m in payload["messages"]]
        headers = {"x-api-key": self.api_key, "anthropic-version": API_VERSION, "content-type": "application/json"}
        async with httpx.AsyncClient(timeout=self.timeout, transport=self.transport) as client:
            for attempt in range(self.max_retries + 1):
                try:
                    res = await client.post(f"{self.base_url}/v1/messages", json=payload, headers=headers)
                except httpx.TransportError as exc:
                    if attempt == self.max_retries:
                        raise ClaudeAPIError(f"Claude API unreachable: {exc}") from exc
                    await asyncio.sleep(2 ** attempt)
                    continue
                if res.status_code in RETRY_STATUS and attempt < self.max_retries:
                    await asyncio.sleep(float(res.headers.get("retry-after", 2 ** attempt)))
                    continue
                break
        if res.status_code >= 400:
            try:
                err = res.json().get("error", {})
                message = f"{err.get('type', 'error')}: {err.get('message', res.text)}"
            except ValueError:
                message = res.text[:300]
            raise ClaudeAPIError(f"Claude API {res.status_code} {message}")
        return _to_ns(res.json())
