"""TOOLS & SKILLS. What the model can call. The customer's email comes from the session, never from the model."""

from typing import Literal

from langchain_core.utils.function_calling import convert_to_openai_tool
from pydantic import BaseModel, Field, ValidationError

from .. import db, deadline, rag, shop
from . import memory, skills, subagent
from .context import data_block


class get_order(BaseModel):
    """Read an order: status, items, personalization text, dates, totals."""

    order_id: str = Field(description="For example #1023")


class estimate_delivery(BaseModel):
    """Calculate when an order arrives and if it meets the need-by date."""

    order_id: str


class search_policy(BaseModel):
    """Search shop policy for one rule. Returns sections with source IDs."""

    query: str = Field(description="In English")


class research_policy(BaseModel):
    """Ask a researcher a policy question that needs several rules at once. Slower than search_policy."""

    question: str = Field(description="In English, with all details the researcher needs")


class load_skill(BaseModel):
    """Load the steps for a type of problem listed under Skills."""

    name: str


class remember(BaseModel):
    """Save a lasting preference that the customer stated directly."""

    kind: Literal["language", "name_spelling", "preference"]
    fact: str = Field(description="At most 120 characters")


class handoff_to_human(BaseModel):
    """Pass the conversation to a person on the team."""

    reason_vi: str = Field(description="For the staff: one short sentence in Vietnamese")
    reason_en: str = Field(description="The same sentence in English")


class propose_action(BaseModel):
    """Ask a person to approve one change to an order. Fill only the fields that the type needs."""

    type: Literal["update_personalization", "create_refund", "create_replacement"]
    order_id: str
    item_id: str | None = Field(None, description="For update_personalization and create_replacement")
    field: str | None = Field(None, description="For update_personalization: the personalization key")
    value: str | None = Field(None, description="For update_personalization: the exact new text")
    amount: float | None = Field(None, description="For create_refund, in the order currency")
    reason: Literal["misprint", "damaged", "lost", "late", "customer_typo", "changed_mind"] | None = Field(
        None, description="For create_refund and create_replacement")


TOOLS = {t.__name__: t for t in (get_order, estimate_delivery, search_policy, research_policy, load_skill, remember,
                                 handoff_to_human, propose_action)}
SCHEMAS = [convert_to_openai_tool(t) for t in TOOLS.values()]
# Which MCP tools each agent tool uses. Shown in the trace.
MCP = {"get_order": ["get_order"], "estimate_delivery": ["get_order"], "propose_action": ["get_order", "check_action"]}
HIDDEN = {"email", "customer_name", "print_method"}


class Ctx(BaseModel):
    thread_id: str
    email: str


class Result(BaseModel):
    text: str
    sources: list[str] = []
    action: dict | None = None  # set only by propose_action, after the rules accepted it
    summary: str = ""
    facts: dict = {}  # what the approval screen shows next to the action
    handoff: bool = False
    searches: int = 0  # by the sub-agent


REASON_VI = {"misprint": "in sai", "damaged": "hàng hỏng", "lost": "thất lạc", "late": "giao trễ",
             "customer_typo": "khách gõ sai", "changed_mind": "khách đổi ý"}
PRODUCT_VI = {"MUG-11": "Cốc", "TEE-01": "Áo thun", "BLK-50": "Chăn", "PST-A3": "Poster", "ORN-01": "Đồ treo trang trí"}


def facts(a: dict, order: dict) -> dict:
    i = next((i for i in order["items"] if i["id"] == a.get("item_id")), order["items"][0])
    return {"sku": i["sku"], "title": i["title"], "text": " ".join(i["personalization"].values()),
            "before": i["personalization"].get(a.get("field", "")), "total": order["total"], "currency": order["currency"]}


def _money(n: float) -> str:
    return f"{n:.2f}".replace(".", ",")


def summary_vi(a: dict, order: dict) -> str:
    """Written by code from the exact action, so the approver never relies on the model's wording."""
    i = next((i for i in order["items"] if i["id"] == a.get("item_id")), None)
    if a["type"] == "update_personalization":
        return f"Đơn {a['order_id']}, {PRODUCT_VI.get(i['sku'], i['title'])}: đổi “{i['personalization'][a['field']]}” thành “{a['value']}”"
    if a["type"] == "create_refund":
        return f"Đơn {a['order_id']}: hoàn {_money(a['amount'])} trên tổng {_money(order['total'])} {order['currency']} (lý do: {REASON_VI[a['reason']]})"
    return f"Đơn {a['order_id']}: gửi bù {PRODUCT_VI.get(i['sku'], i['title']).lower()} (lý do: {REASON_VI[a['reason']]})"


async def run(llm, ctx: Ctx, name: str, args: dict) -> Result:
    try:
        a = TOOLS[name](**args)
        match name:
            case "get_order":
                o = await shop.call("get_order", order_id=a.order_id, email=ctx.email)
                return Result(text=data_block("order", {k: v for k, v in o.items() if k not in HIDDEN}))
            case "estimate_delivery":
                o = await shop.call("get_order", order_id=a.order_id, email=ctx.email)
                return Result(text=data_block("delivery", deadline.estimate(o)))
            case "search_policy":
                found = await rag.search(llm, a.query)
                return Result(text=data_block("policy", found) if found else "Nothing found", sources=[c["id"] for c in found])
            case "research_policy":
                text, sources, n = await subagent.research(llm, a.question, ctx.thread_id)
                return Result(text=data_block("policy", text), sources=sources, searches=n)
            case "load_skill":
                return Result(text=skills.load(a.name))
            case "remember":
                return Result(text=await memory.remember(ctx.email, a.kind, a.fact))
            case "handoff_to_human":
                await db.rows("INSERT INTO agent.handoffs (thread_id, reason, reason_en) VALUES (%s,%s,%s)",
                              ctx.thread_id, a.reason_vi[:500], a.reason_en[:500])
                return Result(text="A person will reply by email. Tell the customer.", handoff=True)
            case "propose_action":
                action = a.model_dump(exclude_none=True)
                o = await shop.call("get_order", order_id=a.order_id, email=ctx.email)  # must be this customer's order
                action["order_id"] = o["id"]
                await shop.call("check_action", action=action)
                return Result(text="", action=action, summary=summary_vi(action, o), facts=facts(action, o))
    except ValidationError as e:
        return Result(text="Invalid input: " + "; ".join(f"{x['loc']}: {x['msg']}" for x in e.errors()))
    except shop.ShopRule as e:
        return Result(text=f"Rule error: {e}")
    except shop.ShopDown:
        return Result(text="The shop system is not available now. Offer a handoff to a person.")
    raise KeyError(name)
