"""MEMORY. Short term: the LangGraph checkpoint of a conversation. Long term: a few facts per customer."""

from .. import db

KINDS = ("language", "name_spelling", "preference")
KEEP_DAYS = 180


async def recall(email: str) -> dict[str, str]:
    found = await db.rows(
        "SELECT kind, fact FROM agent.memories WHERE email=%s AND updated_at > now() - make_interval(days => %s)", email, KEEP_DAYS)
    return {r["kind"]: r["fact"] for r in found}


async def remember(email: str, kind: str, fact: str) -> str:
    fact = " ".join(fact.split())
    if kind not in KINDS or not 0 < len(fact) <= 120:
        return f"Not saved. kind must be one of {', '.join(KINDS)}; fact at most 120 characters."
    await db.rows(
        "INSERT INTO agent.memories (email,kind,fact) VALUES (%s,%s,%s) ON CONFLICT (email,kind)"
        " DO UPDATE SET fact=excluded.fact, updated_at=now()", email, kind, fact)
    return "Saved."


async def forget(email: str) -> None:
    await db.rows("DELETE FROM agent.memories WHERE email=%s", email)
