"""LOOP. route -> agent <-> tools -> (a person approves) -> check -> answer. State is saved after every step."""

import hashlib
import json
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from .. import db, shop, texts
from ..config import prompt
from . import context, hooks, memory, tools

MAX_STEPS = 8
FALLBACK = texts.FALLBACK["en"]


class Route(BaseModel):
    intent: Literal["order_status", "personalization", "refund_or_replacement", "cancel", "policy_question", "other"]
    complexity: Literal["simple", "complex"]
    language: Literal["en", "vi", "de", "fr", "es", "other"]


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    thread_id: str
    email: str
    order_id: str
    prompt_version: str
    # Kept for the whole conversation, so later turns can cite or mention them:
    sources: list[str]
    executed: list[dict]
    language: str | None
    # Reset at the start of every turn:
    tier: str
    intent: str
    steps: int
    seen: list[str]
    used: list[str]
    proposal: dict | None
    checks: int
    problems: list[str]
    status: str


def new_turn(text: str) -> dict:
    return {"messages": [HumanMessage(text)], "steps": 0, "seen": [], "used": [], "proposal": None,
            "checks": 0, "problems": [], "status": "answered"}


def build(llm, checkpointer):
    async def route(s: State):
        try:
            recent = [m for m in context.history(s["messages"]) if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and m.text)]
            recent = [HumanMessage(m.text) if isinstance(m, HumanMessage) else AIMessage(m.text) for m in recent[-3:]]
            r = await llm.structured("route", "fast", Route, [("system", prompt("route")), *recent], ref=s["thread_id"])
            return {"intent": r.intent, "language": r.language, "tier": "fast" if r.complexity == "simple" else "smart"}
        except ValueError:  # unreadable output: choose the safer, stronger model
            return {"intent": "other", "tier": "smart"}

    async def agent(s: State):
        msgs = context.build(s["messages"], s["order_id"], await memory.recall(s["email"]), s.get("prompt_version"))
        if s["problems"]:
            msgs.append(HumanMessage("[Automatic check, not the customer] Rewrite your last answer. Fix: " + "; ".join(s["problems"])))
        reply = await llm.chat("agent", s["tier"], msgs, tools=tools.SCHEMAS, ref=s["thread_id"])
        if s["problems"]:  # same id: the corrected answer replaces the bad one in the history
            reply = reply.model_copy(update={"id": s["messages"][-1].id})
        return {"messages": [reply], "problems": [], "steps": s["steps"] + 1}

    def after_agent(s: State):
        if not s["messages"][-1].tool_calls:
            return "check"
        return "tools" if s["steps"] < MAX_STEPS else "give_up"

    async def run_tools(s: State):
        ctx = tools.Ctx(thread_id=s["thread_id"], email=s["email"])
        out, sources, seen, used = [], list(s.get("sources") or []), list(s["seen"]), list(s["used"])
        proposal, status = None, s["status"]
        for tc in s["messages"][-1].tool_calls:
            text = hooks.pre_tool("agent", tc["name"], tc["args"], seen)
            if text is None:
                used.append(tc["name"])
                r = await tools.run(llm, ctx, tc["name"], tc["args"])
                sources += [x for x in r.sources if x not in sources]
                status = "handoff" if r.handoff else status
                if r.action and proposal is None:
                    # Same call, same key: running this step again can never pay twice.
                    key = hashlib.sha256(f"{s['thread_id']}:{tc['id']}".encode()).hexdigest()
                    proposal = {"id": key, "tool_call_id": tc["id"], "action": r.action, "summary": r.summary}
                    await db.rows(
                        "INSERT INTO agent.approvals (id,thread_id,order_id,action,summary,facts) VALUES (%s,%s,%s,%s,%s,%s)"
                        " ON CONFLICT DO NOTHING", key, s["thread_id"], r.action["order_id"], Jsonb(r.action), proposal["summary"], Jsonb(r.facts))
                    continue  # its ToolMessage is written after the decision
                text = "Only one change at a time. Propose this again after the first." if r.action else hooks.post_tool(r.text)
            out.append(ToolMessage(text, tool_call_id=tc["id"]))
        return {"messages": out, "sources": sources, "seen": seen, "used": used, "proposal": proposal, "status": status}

    async def approval(s: State):
        p = s["proposal"]
        d = interrupt({"approval_id": p["id"], "summary": p["summary"]})  # the graph sleeps here, in Postgres
        executed = list(s.get("executed") or [])
        if d["approved"]:
            try:
                r = await shop.call("execute_action", write=True, action=p["action"], idempotency_key=p["id"], approved_by=d["by"])
                executed.append(r)
                text = "executed: " + json.dumps(r, ensure_ascii=False)
            except shop.ShopRule as e:  # the order changed while the request waited
                text = f"Not executed. Rule error: {e}"
        else:
            text = "Not executed. A person declined this request. Tell the customer politely; do not propose it again."
            if d.get("note"):
                text += " Staff note: " + context.data_block("staff", d["note"])
        return {"messages": [ToolMessage(text, tool_call_id=p["tool_call_id"])], "proposal": None, "executed": executed}

    async def check(s: State):
        last = s["messages"][-1]
        problems = hooks.check_answer(last.text, s.get("sources") or [], bool(s.get("executed")), s["email"])
        if not last.text.strip():
            problems.append("The answer is empty")
        if not problems:
            return {"problems": []}
        if s["checks"] == 0:
            return {"problems": problems, "checks": 1}
        cleaned = hooks.clean(last.text, s.get("sources") or [])
        if cleaned and not hooks.check_answer(cleaned, s.get("sources") or [], bool(s.get("executed")), s["email"]):
            return {"messages": [AIMessage(cleaned, id=last.id)], "problems": []}
        return await give_up(s) | {"problems": []}

    async def give_up(s: State):
        await db.rows("INSERT INTO agent.handoffs (thread_id, reason) VALUES (%s,%s)", s["thread_id"], "Agent stopped by the harness")
        # Same id: replaces the unfinished message instead of leaving open tool calls behind.
        return {"messages": [AIMessage(texts.say(texts.FALLBACK, s.get("language")), id=s["messages"][-1].id)], "status": "handoff"}

    g = StateGraph(State)
    for name, node in [("route", route), ("agent", agent), ("tools", run_tools), ("approval", approval), ("check", check), ("give_up", give_up)]:
        g.add_node(name, node)
    g.add_edge(START, "route")
    g.add_edge("route", "agent")
    g.add_conditional_edges("agent", after_agent, ["tools", "check", "give_up"])
    g.add_conditional_edges("tools", lambda s: "approval" if s["proposal"] else "agent", ["approval", "agent"])
    g.add_edge("approval", "agent")
    g.add_conditional_edges("check", lambda s: "agent" if s["problems"] else END, ["agent", END])
    g.add_edge("give_up", END)
    return g.compile(checkpointer=checkpointer)

