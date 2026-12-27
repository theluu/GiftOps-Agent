"""uv run python -m evals.run_preflight [--llm]   Without --llm: free, rules only, cases without a note."""

import asyncio
import json
import sys

from evals.sandbox import ROOT


async def main(use_llm: bool):
    from app import db, preflight

    cases = [json.loads(x) for x in (ROOT / "evals/preflight.jsonl").read_text().splitlines()]
    llm = None
    if use_llm:
        from app.llm import LLM

        llm = LLM()
    else:
        cases = [c for c in cases if not c["note"]]
    gate = asyncio.Semaphore(5)

    async def one(c):
        item = {"id": "eval", "title": "Gift", "personalization": {"name": c["text"]}, "max_chars": c["max_chars"], "charset": c["charset"]}
        async with gate:
            return c, (await preflight.check_item(item, c["note"], llm))["verdict"]

    if use_llm:
        async with db.pool:
            await db.migrate()
            done = await asyncio.gather(*map(one, cases))
    else:
        done = await asyncio.gather(*map(one, cases))
    tp = sum(c["want"] == "hold" and v == "hold" for c, v in done)
    fp = sum(c["want"] != "hold" and v == "hold" for c, v in done)
    fn = sum(c["want"] == "hold" and v != "hold" for c, v in done)
    print(f"{len(done)} ca | đúng {sum(c['want'] == v for c, v in done)} | bắt lỗi: precision {tp / max(1, tp + fp):.1%}, recall {tp / max(1, tp + fn):.1%}")
    for c, v in done:
        if c["want"] != v:
            print(f"  SAI: {c['text']!r} ghi chú={c['note']!r} cần={c['want']} ra={v}")


asyncio.run(main("--llm" in sys.argv))
