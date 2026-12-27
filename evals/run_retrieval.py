"""uv run python -m evals.run_retrieval   Compare text, vector and hybrid search."""

import asyncio
import json

from evals import sandbox

mcp = sandbox.start("giftops_eval", 8093)
from app import db, rag  # noqa: E402
from app.config import settings  # noqa: E402
from app.llm import LLM  # noqa: E402


async def main():
    llm = LLM()
    cases = [json.loads(x) for x in (sandbox.ROOT / "evals/retrieval.jsonl").read_text().splitlines()]
    async with db.pool:
        await db.migrate()
        await rag.ingest(llm)
        modes = ["text", "vector", "hybrid"] if settings.openai_api_key.get_secret_value() else ["text"]
        for mode in modes:
            hit = rr = 0
            missed = []
            for c in cases:
                got = [r["id"] for r in await rag.search(llm, c["query"], mode=mode)]
                rank = next((i for i, g in enumerate(got, 1) if g in c["want"]), 0)
                hit += bool(rank)
                rr += 1 / rank if rank else 0
                if not rank:
                    missed.append(c["query"])
            print(f"{mode:7} recall@4 {hit / len(cases):.1%}  MRR {rr / len(cases):.2f}  trượt: {missed}")


try:
    asyncio.run(main())
finally:
    mcp.terminate()
