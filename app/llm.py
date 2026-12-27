"""One door to OpenAI: model choice, daily budget, cost, latency, tracing."""

import logging
import re
import time
from functools import cached_property

import httpx
import openai
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from . import db, judge
from .config import settings

log = logging.getLogger("giftops")

# USD per 1M tokens (input, cached input, output). Source: OpenAI pricing page, 27 Dec 2026.
PRICES = {
    "gpt-6-luna": (0.10, 0.01, 0.50), "gpt-6.1-terra": (1.00, 0.05, 5.00), "gpt-6.2-sol": (2.00, 0.10, 10.00),
    "gpt-5.6-luna": (0.20, 0.02, 1.20), "gpt-5.6-terra": (2.00, 0.20, 12.00),
    "claude-haiku-5-5": (0.10, 0.01, 0.50), "claude-sonnet-5-6": (2.00, 0.10, 10.00),  # platform.claude.com, 27 Dec 2026
    "gemini-3.5-flash-lite": (0.30, 0.03, 2.50),  # ai.google.dev, 27 Dec 2026
    "text-embedding-3-small": (0.02, 0.02, 0),
}
UNKNOWN_PRICE = (5.00, 5.00, 30.00)  # Overestimate, so an unknown model cannot slip past the budget.
EMAIL = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")


class BudgetExceeded(Exception):
    pass


class NoKey(Exception):
    pass


def cost(model: str, inp: int, cached: int, out: int) -> float:
    i, c, o = PRICES.get(model, UNKNOWN_PRICE)
    return ((inp - cached) * i + cached * c + out * o) / 1_000_000


def mask(data, **_):
    if isinstance(data, str):
        return EMAIL.sub("[email]", data)
    if isinstance(data, dict):
        return {k: mask(v) for k, v in data.items()}
    if isinstance(data, list | tuple):
        return [mask(v) for v in data]
    return data


class LLM:
    @cached_property
    def langfuse(self):
        if not (settings.langfuse_public_key and settings.langfuse_secret_key.get_secret_value()):
            return None
        from langfuse import Langfuse

        return Langfuse(public_key=settings.langfuse_public_key, mask=mask, base_url=settings.langfuse_base_url,
                        secret_key=settings.langfuse_secret_key.get_secret_value())

    def model_name(self, tier: str) -> str:
        return settings.model_fast if tier == "fast" else settings.model_smart

    def client(self, tier: str):
        key = settings.openai_api_key.get_secret_value()
        if not key:
            raise NoKey("Chưa có OPENAI_API_KEY trong .env")
        from langchain_openai import ChatOpenAI

        # store=False: OpenAI does not keep customer conversations for later retrieval.
        return ChatOpenAI(model=self.model_name(tier), api_key=key, use_responses_api=True, store=False,
                          reasoning={"effort": "low"}, timeout=40, max_retries=2)

    async def _invoke(self, tier, messages, tools, schema, config):
        """The only method that reaches the network. Tests replace it."""
        c = self.client(tier)
        if schema:
            c = c.with_structured_output(schema, include_raw=True, method="json_schema")
        elif tools:
            c = c.bind_tools(tools)
        return await c.ainvoke(messages, config=config)

    async def _budget(self):
        spent = await db.one("SELECT coalesce(sum(cost_usd),0)::float AS s FROM agent.llm_calls WHERE created_at >= current_date")
        if spent["s"] >= settings.daily_budget_usd:
            raise BudgetExceeded("Đã hết ngân sách AI trong ngày")

    async def _record(self, ref, purpose, model, inp, cached, out, ms):
        await db.rows(
            "INSERT INTO agent.llm_calls (ref,purpose,model,input_tokens,cached_tokens,output_tokens,latency_ms,cost_usd)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", ref, purpose, model, inp, cached, out, ms, cost(model, inp, cached, out))

    def judges(self) -> list[str]:
        return judge.providers()

    async def _judge(self, provider: str, user: str):
        return await judge.call(provider, user)

    async def judge(self, kind: str, item, messages, ref=None) -> dict | None:
        """The second opinion, as a trace entry. None: no judge key. A judge that is down never blocks the customer:
        the hooks, the shop rules and the human approval still stand."""
        names = self.judges()
        if not names:
            return None
        await self._budget()
        user, start = mask(judge.payload(kind, mask(item), messages)), time.perf_counter()  # no email leaves for a second vendor
        for name in names:
            try:
                v, tokens = await self._judge(name, user)
            except (httpx.HTTPError, ValueError, LookupError, TypeError, StopIteration) as e:
                log.warning("judge %s failed: %s", name, type(e).__name__)
                continue
            ms = int((time.perf_counter() - start) * 1000)
            await self._record(ref, "judge", judge.model_of(name), *tokens, ms)
            return {"step": "judge", "kind": kind, "model": judge.model_of(name), "ms": ms, **v.model_dump()}
        return {"step": "judge", "kind": kind, "model": judge.model_of(names[0]), "ms": int((time.perf_counter() - start) * 1000), "verdict": "unavailable"}

    async def _run(self, purpose, tier, messages, tools=None, schema=None, ref=None):
        await self._budget()
        config = {"run_name": purpose, "metadata": {"langfuse_session_id": ref or purpose}}
        if self.langfuse:
            from langfuse.langchain import CallbackHandler

            config["callbacks"] = [CallbackHandler()]
        start = time.perf_counter()
        try:
            result = await self._invoke(tier, messages, tools, schema, config)
        except openai.AuthenticationError as e:
            raise NoKey("OPENAI_API_KEY không hợp lệ, kiểm tra lại .env") from e
        except (openai.PermissionDeniedError, openai.NotFoundError) as e:
            raise NoKey(f"Key này không dùng được model {self.model_name(tier)}, đổi MODEL_FAST hoặc MODEL_SMART trong .env") from e
        ms = int((time.perf_counter() - start) * 1000)
        raw = result["raw"] if schema else result
        u = raw.usage_metadata or {}
        inp, out = u.get("input_tokens", 0), u.get("output_tokens", 0)
        cached = (u.get("input_token_details") or {}).get("cache_read", 0) or 0
        model = self.model_name(tier)
        await self._record(ref, purpose, model, inp, cached, out, ms)
        return result

    async def chat(self, purpose: str, tier: str, messages, tools=None, ref=None) -> AIMessage:
        return await self._run(purpose, tier, messages, tools=tools, ref=ref)

    async def structured[T: BaseModel](self, purpose: str, tier: str, schema: type[T], messages, ref=None) -> T:
        r = await self._run(purpose, tier, messages, schema=schema, ref=ref)
        if r["parsed"] is None:
            raise ValueError(f"{purpose}: model output did not match the schema")
        return r["parsed"]

    async def embed(self, texts: list[str]) -> list[list[float]]:
        key = settings.openai_api_key.get_secret_value()
        if not key:
            raise NoKey("Chưa có OPENAI_API_KEY trong .env")
        from langchain_openai import OpenAIEmbeddings

        return await OpenAIEmbeddings(model=settings.model_embed, api_key=key, timeout=20).aembed_documents(texts)
