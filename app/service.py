"""Conversation turns and staff jobs, shared by the API and the evals."""

import logging
import time
import uuid
from contextlib import asynccontextmanager

from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from psycopg.types.json import Jsonb

from . import db, deadline, preflight, shop, texts
from .config import settings
from .harness import hooks, loop
from .llm import LLM, BudgetExceeded, NoKey

log = logging.getLogger("giftops")
WAITING = texts.WAITING["en"]
LLM_LOOKS_AT = 40  # orders per preflight run that may use the LLM


class Busy(Exception):
    pass


class Conflict(Exception):
    pass


class Service:
    def __init__(self, llm: LLM | None = None):
        self.llm = llm or LLM()

    async def start(self):
        saver = AsyncPostgresSaver(db.pool)
        await saver.setup()
        self.graph = loop.build(self.llm, saver)

    async def open_thread(self, order_id: str, email: str) -> str:
        order = await shop.call("get_order", order_id=order_id, email=email)
        tid = uuid.uuid4().hex
        await db.rows("INSERT INTO agent.threads (id,email,order_id) VALUES (%s,%s,%s)", tid, order["email"], order["id"])
        return tid

    @asynccontextmanager
    async def _lock(self, tid: str):
        """One turn at a time per conversation, across all API instances."""
        async with db.pool.connection() as c:
            got = await (await c.execute("SELECT pg_try_advisory_lock(hashtextextended(%s,0)) AS ok", (tid,))).fetchone()
            if not got["ok"]:
                raise Busy
            try:
                yield
            finally:
                await c.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (tid,))

    def _cfg(self, tid: str) -> dict:
        return {"configurable": {"thread_id": tid}, "recursion_limit": 60}

    async def _finish(self, tid: str, question: str | None, start: float, since) -> dict:
        s = (await self.graph.aget_state(self._cfg(tid))).values
        pending = bool(s.get("proposal"))
        answer = texts.say(texts.WAITING, s.get("language")) if pending else s["messages"][-1].text
        status = "pending_approval" if pending else s["status"]
        cites = list(dict.fromkeys(hooks.CITATION.findall(answer)))
        spent = await db.one("SELECT coalesce(sum(cost_usd),0)::float AS c FROM agent.llm_calls WHERE ref=%s AND created_at >= %s", tid, since)
        ms = int((time.perf_counter() - start) * 1000)
        await db.rows(
            "INSERT INTO agent.turns (thread_id,question,answer,status,tier,intent,tools,citations,bad_citations,latency_ms,cost_usd,prompt_version,run,trace)"
            " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)", tid, question, answer, status, s.get("tier"), s.get("intent"),
            s.get("used") or [], cites, s.get("checks") or 0, ms, spent["c"], s.get("prompt_version"), s.get("run"),
            Jsonb(s.get("trace") or []))
        return {"status": status, "answer": answer, "citations": cites, "tools": s.get("used") or [], "tier": s.get("tier"),
                "intent": s.get("intent"), "latency_ms": ms, "cost_usd": round(spent["c"], 6),
                "approval": s["proposal"] if pending else None}

    async def _failed(self, tid: str, question: str | None, start: float, e: Exception) -> dict:
        s = (await self.graph.aget_state(self._cfg(tid))).values
        reply = texts.say(texts.FALLBACK, s.get("language"), question or "")
        log.error("Turn failed: %s: %s", type(e).__name__, e)
        await db.rows("INSERT INTO agent.handoffs (thread_id, reason) VALUES (%s,%s)", tid, f"System error: {type(e).__name__}")
        await db.rows("INSERT INTO agent.turns (thread_id,question,answer,status,latency_ms) VALUES (%s,%s,%s,'error',%s)",
                      tid, question, reply, int((time.perf_counter() - start) * 1000))
        return {"status": "error", "answer": reply, "citations": [], "tools": []}

    async def chat(self, tid: str, text: str, version: str | None = None) -> dict:
        t = await db.one("SELECT * FROM agent.threads WHERE id=%s", tid)
        if not t:
            raise KeyError(tid)
        async with self._lock(tid):
            snap = await self.graph.aget_state(self._cfg(tid))
            if "approval" in snap.next:
                return {"status": "pending_approval", "answer": texts.say(texts.WAITING, snap.values.get("language")), "citations": [], "tools": []}
            start, since = time.perf_counter(), (await db.one("SELECT now() AS n"))["n"]
            state = loop.new_turn(text) | {"thread_id": tid, "email": t["email"], "order_id": t["order_id"],
                                           "prompt_version": version or settings.prompt_version}
            try:
                await self.graph.ainvoke(state, self._cfg(tid))
                return await self._finish(tid, text, start, since)
            except NoKey:
                raise
            except Exception as e:  # The customer always gets a reply and a person is told.
                return await self._failed(tid, text, start, e)

    async def decide(self, approval_id: str, approved: bool, by: str, note: str = "") -> dict:
        a = await db.one("SELECT * FROM agent.approvals WHERE id=%s", approval_id)
        if not a:
            raise KeyError(approval_id)
        async with self._lock(a["thread_id"]):
            # Only one decision wins, even with two clicks at the same moment.
            if not await db.one("UPDATE agent.approvals SET status='executing', decided_by=%s, note=%s WHERE id=%s AND status='pending'"
                                " RETURNING id", by, note, approval_id):
                raise Conflict
            tid, cfg = a["thread_id"], self._cfg(a["thread_id"])
            start, since = time.perf_counter(), (await db.one("SELECT now() AS n"))["n"]
            before = len((await self.graph.aget_state(cfg)).values.get("executed") or [])
            error = None
            try:
                await self.graph.ainvoke(Command(resume={"approved": approved, "by": by, "note": note}), cfg)
            except Exception as e:
                error = e
            snap = await self.graph.aget_state(cfg)
            if "approval" in snap.next:  # The shop did not answer. Nothing was written, or a retry will replay it.
                await db.rows("UPDATE agent.approvals SET status='pending', decided_by=NULL WHERE id=%s", approval_id)
                raise shop.ShopDown("Shop system is unavailable") from error
            done = len(snap.values.get("executed") or []) > before
            status = "approved" if done else "failed" if approved else "rejected"
            await db.rows("UPDATE agent.approvals SET status=%s, decided_at=now() WHERE id=%s", status, approval_id)
            reply = await self._failed(tid, None, start, error) if error else await self._finish(tid, None, start, since)
            return {"approval": status, "reply": reply}

    async def order_view(self, tid: str) -> dict:
        """What the customer may see of the order in this conversation."""
        t = await db.one("SELECT * FROM agent.threads WHERE id=%s", tid)
        if not t:
            raise KeyError(tid)
        o = await shop.call("get_order", order_id=t["order_id"], email=t["email"])
        keep = ("id", "customer_name", "country", "currency", "total", "refunded", "status", "need_by", "shipped_at", "delivered_at", "note")
        items = [{k: i[k] for k in ("id", "sku", "title", "personalization", "replaced")} for i in o["items"]]
        return {k: o[k] for k in keep} | {"items": items}

    async def transcript(self, tid: str) -> list[dict]:
        s = (await self.graph.aget_state(self._cfg(tid))).values
        return [{"role": "customer" if isinstance(m, HumanMessage) else "agent", "text": m.text} for m in s.get("messages", [])
                if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and m.text and not m.tool_calls)]

    async def traces(self) -> list[dict]:
        """The latest questions with every step. A question that waited for approval is one entry, not two."""
        return await db.rows("""
            SELECT * FROM (
              SELECT DISTINCT ON (t.run) t.id, t.run, t.thread_id, h.order_id, t.status, t.tier, t.intent, t.answer, t.trace, t.created_at,
                (SELECT q.question FROM agent.turns q WHERE q.run = t.run AND q.question IS NOT NULL LIMIT 1) AS question,
                (SELECT sum(q.cost_usd)::float FROM agent.turns q WHERE q.run = t.run) AS cost_usd,
                (SELECT sum(q.latency_ms)::int FROM agent.turns q WHERE q.run = t.run) AS latency_ms
              FROM agent.turns t JOIN agent.threads h ON h.id = t.thread_id
              WHERE t.run IS NOT NULL ORDER BY t.run, t.id DESC) x
            ORDER BY id DESC LIMIT 20""")

    async def risk(self) -> dict:
        found = []
        for o in await shop.call("list_open_orders", limit=1000):
            e = deadline.estimate(o)
            if e["status"] in ("late", "at_risk"):
                found.append({"order_id": o["id"], "customer": o["customer_name"], "country": o["country"], "stage": o["status"],
                              "occasion": o["occasion"], "total": o["total"], **e})
        found.sort(key=lambda r: (r["status"] != "late", not r.get("express_saves_it"), -r["days_late"]))
        return {"orders": found, "late": sum(r["status"] == "late" for r in found),
                "at_risk": sum(r["status"] == "at_risk" for r in found),
                "express_saves": sum(bool(r.get("express_saves_it")) for r in found),
                "value": round(sum(r["total"] for r in found), 2)}

    async def run_preflight(self) -> dict:
        """Check queued items. Unchanged items keep their earlier result, so a rerun costs nothing."""
        has_key = bool(settings.openai_api_key.get_secret_value())
        old = {r["item_id"]: r["content_hash"] for r in await db.rows("SELECT item_id, content_hash FROM agent.preflight")}
        budget, checked, waiting, live = LLM_LOOKS_AT if has_key else 0, 0, 0, []
        for o in await shop.call("list_open_orders", limit=1000):
            if o["status"] != "queued":
                continue
            for i in o["items"]:
                live.append(i["id"])
                h = preflight.content_hash(i, o["note"])
                if old.get(i["id"]) == h:
                    continue
                use = self.llm if budget > 0 and o["note"].strip() else None
                try:
                    r = await preflight.check_item(i, o["note"], use)
                except BudgetExceeded:
                    use, budget, r = None, 0, await preflight.check_item(i, o["note"])
                budget -= r["used_llm"]
                if o["note"].strip() and not r["used_llm"] and r["verdict"] != "hold":
                    waiting += 1  # Never call it a pass when the note was not read.
                    r["verdict"], h = "unread", "retry"
                await db.rows(
                    "INSERT INTO agent.preflight (item_id,order_id,verdict,issues,used_llm,content_hash,sku,content) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)"
                    " ON CONFLICT (item_id) DO UPDATE SET verdict=excluded.verdict, issues=excluded.issues,"
                    " used_llm=excluded.used_llm, content_hash=excluded.content_hash, content=excluded.content, sku=excluded.sku, checked_at=now()",
                    i["id"], o["id"], r["verdict"], Jsonb(r["issues"]), r["used_llm"], h, i["sku"], " / ".join(i["personalization"].values()))
                checked += 1
        await db.rows("DELETE FROM agent.preflight WHERE NOT item_id = ANY(%s)", live)
        return {"checked_now": checked, "notes_waiting_for_ai": waiting} | await self.preflight_report()

    async def preflight_report(self) -> dict:
        found = await db.rows("SELECT * FROM agent.preflight ORDER BY verdict='hold' DESC, verdict='unread' DESC, order_id")
        count = {v: sum(r["verdict"] == v for r in found) for v in ("pass", "fix", "hold", "unread")}
        return {"total": len(found), **count, "items": [r for r in found if r["verdict"] != "pass"]}

    async def metrics(self) -> dict:
        t = await db.one("""SELECT count(*) AS turns, count(DISTINCT thread_id) AS conversations,
            count(DISTINCT thread_id) FILTER (WHERE status IN ('handoff','error')) AS handed_off,
            count(*) FILTER (WHERE bad_citations > 0) AS corrected,
            percentile_cont(0.5) WITHIN GROUP (ORDER BY latency_ms) AS p50,
            percentile_cont(0.95) WITHIN GROUP (ORDER BY latency_ms) AS p95,
            coalesce(sum(cost_usd),0)::float AS cost FROM agent.turns""")
        a = await db.one("""SELECT count(*) FILTER (WHERE status='pending') AS pending, count(*) FILTER (WHERE status='approved') AS approved,
            count(*) FILTER (WHERE status='rejected') AS rejected FROM agent.approvals""")
        m = await db.rows("""SELECT purpose, model, count(*) AS calls, sum(input_tokens) AS input, sum(cached_tokens) AS cached,
            sum(output_tokens) AS output, sum(cost_usd)::float AS cost FROM agent.llm_calls GROUP BY 1,2 ORDER BY cost DESC""")
        solved = t["conversations"] - t["handed_off"]
        return {"turns": t, "approvals": a, "models": m, "solved": solved, "minutes_per_ticket": settings.minutes_per_ticket,
                "hours_saved_estimate": round(solved * settings.minutes_per_ticket / 60, 1)}
