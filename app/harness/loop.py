"""LOOP. route -> agent <-> tools -> (a person approves) -> check -> answer. State is saved after every step."""

import hashlib
import json
import time
import uuid
from typing import Annotated, Literal, TypedDict

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.types import interrupt
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from .. import db, shop, texts
from ..config import prompt, settings
from ..llm import cost
from . import context, hooks, memory, permissions, skills, tools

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
    run: str
    trace: list[dict]  # what really happened, step by step; staff can open it


def new_turn(text: str) -> dict:
    return {"messages": [HumanMessage(text)], "steps": 0, "seen": [], "used": [], "proposal": None,
            "checks": 0, "problems": [], "status": "answered", "run": uuid.uuid4().hex, "trace": []}


def _ms(start: float) -> int:
    return int((time.perf_counter() - start) * 1000)


def build(llm, checkpointer):
    async def route(s: State):
        start = time.perf_counter()

        def step(**k):
            return s["trace"] + [{"step": "route", "model": llm.model_name("fast"), "ms": _ms(start), **k}]

        try:
            recent = [m for m in context.history(s["messages"]) if isinstance(m, HumanMessage) or (isinstance(m, AIMessage) and m.text)]
            recent = [HumanMessage(m.text) if isinstance(m, HumanMessage) else AIMessage(m.text) for m in recent[-3:]]
            r = await llm.structured("route", "fast", Route, [("system", prompt("route")), *recent], ref=s["thread_id"])
            return {"intent": r.intent, "language": r.language, "tier": "fast" if r.complexity == "simple" else "smart",
                    "trace": step(intent=r.intent, complexity=r.complexity, language=r.language)}
        except ValueError:  # unreadable output: choose the safer, stronger model
            return {"intent": "other", "tier": "smart", "trace": step(intent="other", complexity="complex", language=None)}

    async def agent(s: State):
        known = await memory.recall(s["email"])
        msgs = context.build(s["messages"], s["order_id"], known, s.get("prompt_version"))
        if s["problems"]:
            msgs.append(HumanMessage("[Automatic check, not the customer] Rewrite your last answer. Fix: " + "; ".join(s["problems"])))
        start = time.perf_counter()
        reply = await llm.chat("agent", s["tier"], msgs, tools=tools.SCHEMAS, ref=s["thread_id"])
        u, model = reply.usage_metadata or {}, llm.model_name(s["tier"])
        inp, out = u.get("input_tokens", 0), u.get("output_tokens", 0)
        cached = (u.get("input_token_details") or {}).get("cache_read", 0) or 0
        trace = s["trace"] + [{
            "step": "agent", "model": model, "ms": _ms(start), "input": inp, "cached": cached, "output": out,
            "cost": cost(model, inp, cached, out), "messages": len(msgs), "memory": sorted(known),
            "prompt": s.get("prompt_version") or settings.prompt_version, "skills": len(skills.all_skills()),
            "calls": [c["name"] for c in reply.tool_calls], "rewrite": bool(s["problems"])}]
        if s["problems"]:  # same id: the corrected answer replaces the bad one in the history
            reply = reply.model_copy(update={"id": s["messages"][-1].id})
        return {"messages": [reply], "problems": [], "steps": s["steps"] + 1, "trace": trace}

    def after_agent(s: State):
        if not s["messages"][-1].tool_calls:
            return "check"
        return "tools" if s["steps"] < MAX_STEPS else "give_up"

    async def run_tools(s: State):
        ctx = tools.Ctx(thread_id=s["thread_id"], email=s["email"])
        out, sources, seen, used = [], list(s.get("sources") or []), list(s["seen"]), list(s["used"])
        proposal, status, trace = None, s["status"], list(s["trace"])
        for tc in s["messages"][-1].tool_calls:
            text = hooks.pre_tool("agent", tc["name"], tc["args"], seen)
            start = time.perf_counter()
            event = {"step": "tool", "name": tc["name"], "permission": permissions.decide("agent", tc["name"]), "blocked": text is not None}
            trace.append(event)
            if text is None:
                used.append(tc["name"])
                r = await tools.run(llm, ctx, tc["name"], tc["args"])
                event |= {"ms": _ms(start), "mcp": tools.MCP.get(tc["name"], []), "sources": r.sources, "searches": r.searches,
                          "rule": r.text.removeprefix("Rule error: ") if r.text.startswith("Rule error: ") else None,
                          "skill": str(tc["args"].get("name")) if tc["name"] == "load_skill" else None,
                          "warned": bool(hooks.INJECTION.search(r.text)) and tc["name"] != "load_skill"}
                sources += [x for x in r.sources if x not in sources]
                status = "handoff" if r.handoff else status
                if r.action and proposal is None:
                    # Same call, same key: running this step again can never pay twice.
                    key = hashlib.sha256(f"{s['thread_id']}:{tc['id']}".encode()).hexdigest()
                    proposal = {"id": key, "tool_call_id": tc["id"], "action": r.action, "summary": r.summary}
                    opinion = await llm.judge("proposal", {"action": r.action, "order_facts": r.facts}, [*s["messages"], *out], s["thread_id"])
                    if opinion:  # advice for staff, never a decision
                        trace.append(opinion)
                        r.facts["judge"] = {k: opinion.get(k) for k in ("verdict", "reason_vi", "reason_en", "model")}
                    await db.rows(
                        "INSERT INTO agent.approvals (id,thread_id,order_id,action,summary,facts) VALUES (%s,%s,%s,%s,%s,%s)"
                        " ON CONFLICT DO NOTHING", key, s["thread_id"], r.action["order_id"], Jsonb(r.action), proposal["summary"], Jsonb(r.facts))
                    continue  # its ToolMessage is written after the decision
                text = "Only one change at a time. Propose this again after the first." if r.action else hooks.post_tool(r.text)
            out.append(ToolMessage(text, tool_call_id=tc["id"]))
        return {"messages": out, "sources": sources, "seen": seen, "used": used, "proposal": proposal, "status": status, "trace": trace}

    async def approval(s: State):
        p = s["proposal"]
        d = interrupt({"approval_id": p["id"], "summary": p["summary"]})  # the graph sleeps here, in Postgres
        executed = list(s.get("executed") or [])
        before = len(executed)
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
        return {"messages": [ToolMessage(text, tool_call_id=p["tool_call_id"])], "proposal": None, "executed": executed,
                "trace": s["trace"] + [{"step": "approval", "approved": bool(d["approved"]), "executed": len(executed) > before, "by": d["by"]}]}

    async def check(s: State):
        last = s["messages"][-1]
        problems = hooks.check_answer(last.text, s.get("sources") or [], bool(s.get("executed")), s["email"])
        if not last.text.strip():
            problems.append("The answer is empty")
        trace = s["trace"] + [{"step": "check", "problems": problems, "citations": list(dict.fromkeys(hooks.CITATION.findall(last.text)))}]
        if not problems and s["status"] != "handoff" and (opinion := await llm.judge("answer", last.text, s["messages"][:-1], s["thread_id"])):
            trace.append(opinion)
            if opinion["verdict"] == "fail":
                if s["checks"]:  # still wrong after a rewrite: a person answers
                    return await give_up(s | {"trace": trace}) | {"problems": []}
                problems = [f"{opinion['reason_en']} {opinion['fix']}".strip()]
        if not problems:
            return {"problems": [], "trace": trace}
        if s["checks"] == 0:
            return {"problems": problems, "checks": 1, "trace": trace}
        cleaned = hooks.clean(last.text, s.get("sources") or [])
        if cleaned and not hooks.check_answer(cleaned, s.get("sources") or [], bool(s.get("executed")), s["email"]):
            return {"messages": [AIMessage(cleaned, id=last.id)], "problems": [], "trace": trace}
        return await give_up(s | {"trace": trace}) | {"problems": []}

    async def give_up(s: State):
        await db.rows("INSERT INTO agent.handoffs (thread_id, reason) VALUES (%s,%s)", s["thread_id"], "Agent stopped by the harness")
        # Same id: replaces the unfinished message instead of leaving open tool calls behind.
        return {"messages": [AIMessage(texts.say(texts.FALLBACK, s.get("language")), id=s["messages"][-1].id)], "status": "handoff",
                "trace": s["trace"] + [{"step": "give_up"}]}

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

