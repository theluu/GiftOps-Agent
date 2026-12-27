"""CONTEXT. Decides what the model sees: stable rules first (cache), facts next, then a trimmed history."""

import json
from datetime import date

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage, ToolMessage

from ..config import prompt, settings
from . import skills

KEEP_TURNS = 6
OLD_RESULT_CHARS = 200


def data_block(source: str, content) -> str:
    """Mark outside text as data. Escaping '<' stops the text from closing the tag itself."""
    text = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False, default=str)
    return f'<data source="{source}">\n{text.replace("<", "&lt;")}\n</data>'


def system(version: str | None = None) -> SystemMessage:
    # No date or customer here: an identical prefix lets OpenAI reuse its prompt cache.
    return SystemMessage(prompt("agent", version or settings.prompt_version).replace("{skills}", skills.catalog()))


def facts(order_id: str, memory: dict[str, str]) -> SystemMessage:
    text = f"Today is {date.today():%A %Y-%m-%d}. The customer signed in with order {order_id}."
    if memory:
        text += "\nSaved about this customer:\n" + data_block("memory", memory)
    return SystemMessage(text)


def history(messages: list[AnyMessage]) -> list[AnyMessage]:
    starts = [i for i, m in enumerate(messages) if isinstance(m, HumanMessage)]
    if not starts:
        return []
    current, window = starts[-1], messages[starts[-KEEP_TURNS] if len(starts) >= KEEP_TURNS else starts[0]:]
    offset = len(messages) - len(window)
    answered = {m.tool_call_id for m in window if isinstance(m, ToolMessage)}
    out: list[AnyMessage] = []
    for i, m in enumerate(window, offset):
        if isinstance(m, AIMessage):
            # Plain text and tool calls only: provider reasoning items cannot move between models.
            calls = [c for c in m.tool_calls if c["id"] in answered]  # drop calls left over from a crash
            if m.text or calls:
                out.append(AIMessage(content=m.text, tool_calls=calls))
        elif isinstance(m, ToolMessage) and i < current and len(m.content) > OLD_RESULT_CHARS:
            out.append(ToolMessage("[Old result removed. Call the tool again if needed.]", tool_call_id=m.tool_call_id))
        else:
            out.append(m)
    return out


def build(messages, order_id: str, memory: dict[str, str], version: str | None = None) -> list[AnyMessage]:
    return [system(version), facts(order_id, memory), *history(messages)]
