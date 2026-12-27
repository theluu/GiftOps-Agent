"""SUB-AGENT. Reads policy in its own context and returns a short answer, so long texts never fill the main one."""

import json

from langchain_core.messages import HumanMessage, SystemMessage, ToolMessage

from .. import rag
from ..config import prompt
from . import hooks
from .context import data_block

MAX_STEPS = 3
SEARCH_TOOL = {"type": "function", "function": {
    "name": "search_policy", "description": "Search shop policy. Write the query in English.",
    "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}}


async def research(llm, question: str, ref: str) -> tuple[str, list[str], int]:
    """Returns the answer, its sources and how many searches it took."""
    messages = [SystemMessage(prompt("research")), HumanMessage(question)]
    sources: list[str] = []
    seen: list[str] = []
    for step in range(MAX_STEPS + 1):
        # The last step has no tools, so it must answer.
        reply = await llm.chat("research", "fast", messages, tools=[SEARCH_TOOL] if step < MAX_STEPS else None, ref=ref)
        if not reply.tool_calls:
            return hooks.clean(reply.text, sources), [s for s in dict.fromkeys(hooks.CITATION.findall(reply.text)) if s in sources], len(seen)
        messages.append(type(reply)(content=reply.text, tool_calls=reply.tool_calls))
        for tc in reply.tool_calls:
            if not (result := hooks.pre_tool("researcher", tc["name"], tc["args"], seen)):
                found = await rag.search(llm, str(tc["args"].get("query", "")))
                sources += [c["id"] for c in found]
                result = data_block("policy", json.dumps(found))
            messages.append(ToolMessage(result, tool_call_id=tc["id"]))
    return "Not covered", [], len(seen)
