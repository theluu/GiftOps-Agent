"""JUDGE. A model from another vendor checks the agent's work. It can send an answer back or warn staff; it can never approve."""

from datetime import date
from typing import Literal

import httpx
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from pydantic import BaseModel, ConfigDict

from .config import prompt, settings
from .harness.context import data_block

MAX_EVIDENCE = 14_000  # characters
TIMEOUT = 15


class Verdict(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reason_en: str
    reason_vi: str
    fix: str
    verdict: Literal["pass", "fail", "uncertain"]


def providers() -> list[str]:
    """Vendors that have a key, the preferred one first. The second is the backup."""
    keys = {"anthropic": settings.anthropic_api_key, "gemini": settings.gemini_api_key}
    return sorted((p for p, k in keys.items() if k.get_secret_value()), key=lambda p: p != settings.judge_provider)


def model_of(provider: str) -> str:
    return settings.judge_model_anthropic if provider == "anthropic" else settings.judge_model_gemini


def payload(kind: str, item, messages: list) -> str:
    """What the judge sees. Newest evidence is kept when there is too much."""
    talk, evidence, size = [], [], 0
    for m in reversed(messages):
        if isinstance(m, ToolMessage) and size < MAX_EVIDENCE:
            evidence.insert(0, m.text[: MAX_EVIDENCE - size])
            size += len(m.text)
        elif isinstance(m, HumanMessage | AIMessage) and m.text and len(talk) < 8:
            talk.insert(0, ("Customer: " if isinstance(m, HumanMessage) else "Assistant: ") + m.text)
    return "\n".join([f"Today is {date.today():%Y-%m-%d}.", data_block("conversation", "\n".join(talk)),
                      data_block("evidence", "\n\n".join(evidence) or "none"), f"Judge this {kind.upper()}:", data_block(kind, item)])


async def call(provider: str, user: str, transport=None) -> tuple[Verdict, tuple[int, int, int]]:
    """One request. Returns the verdict and (input, cached, output) tokens. Raises on any failure."""
    schema, model = Verdict.model_json_schema(), model_of(provider)
    async with httpx.AsyncClient(timeout=TIMEOUT, transport=transport) as c:
        if provider == "anthropic":
            r = await c.post(
                "https://api.anthropic.com/v1/messages",
                headers={"x-api-key": settings.anthropic_api_key.get_secret_value(), "anthropic-version": "2026-10-21"},
                json={"model": model, "max_tokens": 2000, "system": prompt("judge"), "messages": [{"role": "user", "content": user}],
                      "output_config": {"format": {"type": "json_schema", "schema": schema}}})
            d = r.raise_for_status().json()
            text = next(b["text"] for b in d["content"] if b["type"] == "text") if d["stop_reason"] == "end_turn" else ""
            u, cached = d["usage"], d["usage"].get("cache_read_input_tokens") or 0
            tokens = u["input_tokens"] + cached, cached, u["output_tokens"]
        else:
            r = await c.post(
                f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent",
                headers={"x-goog-api-key": settings.gemini_api_key.get_secret_value()},
                json={"systemInstruction": {"parts": [{"text": prompt("judge")}]}, "contents": [{"role": "user", "parts": [{"text": user}]}],
                      "generationConfig": {"responseFormat": {"text": {"mimeType": "APPLICATION_JSON", "schema": schema}}}})
            d = r.raise_for_status().json()
            text = "".join(p.get("text", "") for p in d["candidates"][0]["content"]["parts"] if not p.get("thought"))
            u = d["usageMetadata"]
            tokens = u["promptTokenCount"], u.get("cachedContentTokenCount", 0), u.get("candidatesTokenCount", 0) + u.get("thoughtsTokenCount", 0)
    return Verdict.model_validate_json(text), tokens
