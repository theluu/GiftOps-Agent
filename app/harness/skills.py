"""SKILL CÓ SẴN. The prompt lists only names; the full steps load when needed (progressive disclosure)."""

import re
from functools import lru_cache

from ..config import ROOT


@lru_cache
def all_skills() -> dict[str, dict]:
    out = {}
    for path in sorted((ROOT / "skills").glob("*/SKILL.md")):
        name, desc, body = re.match(r"---\nname: (.+)\ndescription: (.+)\n---\n(.+)", path.read_text(), re.S).groups()
        out[name] = {"description": desc, "body": body.strip()}
    return out


def catalog() -> str:
    return "\n".join(f"- {n}: {s['description']}" for n, s in all_skills().items())


def load(name: str) -> str:
    s = all_skills().get(name)
    return s["body"] if s else f"Unknown skill. Available: {', '.join(all_skills())}"
