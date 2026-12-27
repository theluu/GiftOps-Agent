"""PHÂN QUYỀN. Who may call what. Anything not listed is denied."""

from typing import Literal

Decision = Literal["allow", "ask", "deny"]

POLICY: dict[str, dict[str, Decision]] = {
    "agent": {
        "get_order": "allow", "estimate_delivery": "allow", "search_policy": "allow", "research_policy": "allow",
        "load_skill": "allow", "remember": "allow", "handoff_to_human": "allow",
        "propose_action": "ask",  # a person decides
    },
    "researcher": {"search_policy": "allow"},  # the sub-agent never sees orders
}


def decide(role: str, tool: str) -> Decision:
    return POLICY.get(role, {}).get(tool, "deny")
