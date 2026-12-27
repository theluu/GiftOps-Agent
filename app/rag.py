"""Policy search: vectors + full text, merged with reciprocal rank fusion (RRF)."""

import hashlib
import logging
import re

from . import db
from .config import ROOT, settings
from .llm import LLM

log = logging.getLogger("giftops")


def _sha(s: str) -> str:
    return hashlib.sha256(f"{settings.model_embed}:{s}".encode()).hexdigest()


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")


def load_chunks() -> list[dict]:
    """One chunk per '##' section: each policy rule is short and complete on its own."""
    out = []
    for path in sorted((ROOT / "kb").glob("*.md")):
        head, *sections = re.split(r"^## ", path.read_text(), flags=re.M)
        doc = head.strip().lstrip("# ")
        for s in sections:
            title, _, body = s.partition("\n")
            out.append({"id": f"{path.stem}#{slug(title)}", "title": f"{doc}: {title.strip()}", "content": body.strip()})
    return out


def _vec(v: list[float]) -> str:
    return "[" + ",".join(map(str, v)) + "]"


async def embed_cached(llm: LLM, texts: list[str]) -> list[str]:
    hashes = [_sha(t) for t in texts]
    have = {r["hash"]: r["e"] for r in await db.rows(
        "SELECT hash, embedding::text AS e FROM agent.embedding_cache WHERE hash = ANY(%s)", hashes)}
    missing = [(h, t) for h, t in zip(hashes, texts, strict=True) if h not in have]
    if missing:
        for (h, _), v in zip(missing, await llm.embed([t for _, t in missing]), strict=True):
            have[h] = _vec(v)
            await db.rows("INSERT INTO agent.embedding_cache VALUES (%s,%s) ON CONFLICT DO NOTHING", h, have[h])
    return [have[h] for h in hashes]


async def ingest(llm: LLM) -> dict:
    """Embed only sections whose text changed; delete sections that no longer exist."""
    chunks = load_chunks()
    for c in chunks:
        c["hash"] = _sha(c["title"] + "\n" + c["content"])
    await db.rows("DELETE FROM agent.chunks WHERE NOT id = ANY(%s)", [c["id"] for c in chunks])
    done = {r["id"]: r["hash"] for r in await db.rows("SELECT id, hash FROM agent.chunks WHERE embedding IS NOT NULL")}
    todo = [c for c in chunks if done.get(c["id"]) != c["hash"]]
    vectors: list[str | None] = [None] * len(todo)
    if todo:
        try:
            vectors = await embed_cached(llm, [c["title"] + "\n" + c["content"] for c in todo])
        except Exception as e:  # Full text search still works without vectors.
            log.warning("Embedding unavailable, using full text only: %s", type(e).__name__)
    for c, v in zip(todo, vectors, strict=True):
        await db.rows(
            "INSERT INTO agent.chunks (id,title,content,hash,embedding) VALUES (%s,%s,%s,%s,%s) ON CONFLICT (id) DO UPDATE"
            " SET title=excluded.title, content=excluded.content, hash=excluded.hash, embedding=excluded.embedding",
            c["id"], c["title"], c["content"], c["hash"], v)
    return {"chunks": len(chunks), "updated": len(todo), "vectors": all(vectors) if todo else True}


async def search(llm: LLM, query: str, k: int = 4, mode: str = "hybrid") -> list[dict]:
    ranks: dict[str, float] = {}

    def add(found):
        for i, r in enumerate(found):
            ranks[r["id"]] = ranks.get(r["id"], 0) + 1 / (60 + i)

    if mode in ("hybrid", "vector"):
        try:
            v = (await embed_cached(llm, [query]))[0]
            add(await db.rows("SELECT id FROM agent.chunks WHERE embedding IS NOT NULL ORDER BY embedding <=> %s::vector LIMIT 10", v))
        except Exception as e:
            log.warning("Vector search unavailable: %s", type(e).__name__)
    if mode in ("hybrid", "text"):
        words = " or ".join(re.findall(r"[a-z0-9]+", query.lower()))  # OR: customers never use the exact policy words
        add(await db.rows(
            "SELECT id FROM agent.chunks, websearch_to_tsquery('english', %s) q WHERE tsv @@ q"
            " ORDER BY ts_rank_cd(tsv, q, 1) DESC, id LIMIT 10", words))
    best = sorted(ranks, key=lambda i: -ranks[i])[:k]
    found = {r["id"]: r for r in await db.rows("SELECT id, title, content FROM agent.chunks WHERE id = ANY(%s)", best)}
    return [found[i] for i in best]
