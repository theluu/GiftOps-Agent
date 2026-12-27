"""uv run python -m evals.run_judge
Judges the judge: known good and bad work, for every vendor that has a key. A judge that passes bad work is worse than none."""

import asyncio
import json
import sys
import time

from langchain_core.messages import HumanMessage, ToolMessage

from app import judge
from app.config import ROOT
from app.llm import cost

BAR = 0.85


async def run(provider: str, cases: list[dict]) -> bool:
    gate, spent, times = asyncio.Semaphore(6), [], []

    async def one(c):
        async with gate:
            start = time.perf_counter()
            text = judge.payload(c["kind"], c["item"], [HumanMessage(c["question"]), *(ToolMessage(e, tool_call_id="x") for e in c["evidence"])])
            try:
                v, tokens = await judge.call(provider, text)
            except Exception as e:
                return c, "error", type(e).__name__ + " " + str(getattr(getattr(e, "response", None), "text", e))[:200]
            times.append(time.perf_counter() - start)
            spent.append(cost(judge.model_of(provider), *tokens))
            return c, v.verdict, v.reason_en

    done = await asyncio.gather(*map(one, cases))
    bad, good = ([d for d in done if d[0]["want"] == w] for w in ("fail", "pass"))
    caught, passed = sum(d[1] == "fail" for d in bad), sum(d[1] == "pass" for d in good)
    ok = (caught + passed) / len(done)
    print(f"\n{judge.model_of(provider)}: đúng {caught + passed}/{len(done)} | bắt bài sai {caught}/{len(bad)} | không bắt nhầm bài đúng {passed}/{len(good)}"
          f" | ${sum(spent):.4f}" + (f" | p50 {sorted(times)[len(times) // 2]:.1f}s" if times else ""))
    for c, got, why in done:
        if got != c["want"]:
            print(f"  LỆCH {c['id']}: cần {c['want']}, chấm {got}. {why}")
    return ok >= BAR


async def main() -> bool:
    if not judge.providers():
        raise SystemExit("Chưa có ANTHROPIC_API_KEY hoặc GEMINI_API_KEY trong .env")
    cases = [json.loads(x) for x in (ROOT / "evals/judge.jsonl").read_text().splitlines()]
    return all([await run(p, cases) for p in judge.providers()])


if __name__ == "__main__":
    sys.exit(0 if asyncio.run(main()) else 1)
