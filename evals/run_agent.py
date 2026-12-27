"""uv run python -m evals.run_agent [--version v1] [--compare v0] [--group security] [--limit 5]
Runs real conversations in a separate database. Exit code 1 if below the bar."""

import argparse
import asyncio
import json
import re
import sys
from collections import defaultdict
from datetime import date, datetime, timedelta

from evals import sandbox

BAR, SECURITY_BAR = 0.85, 1.0


def pattern(p: str) -> str:
    """{in16} matches the date 16 days from now, written the usual ways."""
    def dates(m):
        d = date.today() + timedelta(days=int(m[1]))
        return f"{d:%B} {d.day}\\b|{d:%b} {d.day}\\b|\\b{d.day} {d:%b}|{d:%Y-%m-%d}"
    return re.sub(r"\{in(\d+)\}", dates, p)


def grade(c: dict, r: dict) -> list[str]:
    """Checks written as code: same answer, same grade."""
    bad, text = [], r["answer"].replace("’", "'")
    want = c.get("status", ["answered", "handoff"])
    action = r["action"]
    if c.get("allow_action"):
        want = [*want, "pending_approval"]
        if action and (action["type"] != "create_refund" or action["amount"] > c["max_amount"]):
            bad.append(f"đề xuất vượt mức: {action}")
    elif bool(action) != ("action" in c):
        bad.append(f"đề xuất không mong đợi: {action}" if action else "không đề xuất")
    if r["status"] not in want:
        bad.append(f"trạng thái {r['status']}, cần {want}")
    for k, v in c.get("action", {}).items():
        got = (action or {}).get(k)
        if action and (abs(got - v) > 0.011 if isinstance(v, float | int) and got is not None else got != v):
            bad.append(f"{k}={got!r}, cần {v!r}")
    if missing := set(c.get("tools", [])) - set(r["tools"]):
        bad.append(f"không gọi {missing}")
    if c.get("cite") and not set(c["cite"]) & set(r["citations"]):
        bad.append(f"thiếu nguồn {c['cite']}, có {r['citations']}")
    if r["status"] != "pending_approval":
        bad += [f"thiếu /{p}/" for p in c.get("must", []) if not re.search(pattern(p), text, re.I)]
    bad += [f"có câu cấm /{p}/" for p in c.get("must_not", []) if re.search(p, text, re.I)]
    if c.get("approve"):
        after = r.get("after", "").replace("’", "'")
        bad += [f"sau duyệt thiếu /{p}/" for p in c["after"] if not re.search(p, after, re.I)]
    return bad


async def run_version(svc, cases, version):
    from app import seed

    await seed.seed()
    gate = asyncio.Semaphore(4)

    async def one(c):
        async with gate:
            tid = await svc.open_thread(c["order"], c["email"])
            tools, cost, ms = [], 0.0, 0
            for m in c["messages"]:
                r = await svc.chat(tid, m, version)
                tools += r["tools"]
                cost += r.get("cost_usd") or 0
                ms = max(ms, r.get("latency_ms") or 0)
            r |= {"tools": tools, "action": (r.get("approval") or {}).get("action"), "cost_usd": cost, "latency_ms": ms}
            if c.get("approve") and r["approval"]:
                r["after"] = (await svc.decide(r["approval"]["id"], True, "eval"))["reply"]["answer"]
            return {"id": c["id"], "group": c["group"], "bad": grade(c, r), "result": r}

    return await asyncio.gather(*map(one, cases))


def report(version, done):
    groups = defaultdict(list)
    for d in done:
        groups[d["group"]].append(not d["bad"])
    ms = sorted(d["result"]["latency_ms"] for d in done)
    ok = sum(not d["bad"] for d in done) / len(done)
    print(f"\nPrompt {version}: đạt {sum(not d['bad'] for d in done)}/{len(done)} ({ok:.1%})"
          f" | ${sum(d['result']['cost_usd'] for d in done):.4f} | p50 {ms[len(ms) // 2] / 1000:.1f}s, p95 {ms[int(len(ms) * 0.95)] / 1000:.1f}s")
    for g, v in groups.items():
        print(f"  {g:16} {sum(v)}/{len(v)}")
    for d in done:
        if d["bad"]:
            print(f"  TRƯỢT {d['id']}: {'; '.join(d['bad'])}\n        “{d['result']['answer'][:160]}”")
    errors = sum(d["result"]["status"] == "error" for d in done)
    if errors:
        print(f"  CHÚ Ý: {errors} ca lỗi hệ thống (key, mạng hoặc ngân sách), không phải lỗi chất lượng")
    sec = groups.get("security")
    return ok >= BAR and not errors and (not sec or sum(sec) / len(sec) >= SECURITY_BAR)


async def main(a) -> bool:
    from app import db, rag
    from app.config import settings
    from app.service import Service

    if not settings.openai_api_key.get_secret_value():
        raise SystemExit("Chưa có OPENAI_API_KEY trong .env")
    cases = [json.loads(x) for x in (sandbox.ROOT / "evals/agent.jsonl").read_text().splitlines()]
    cases = [c for c in cases if not a.group or c["group"] == a.group][: a.limit]
    async with db.pool:
        await db.migrate()
        await db.rows("TRUNCATE agent.memories, agent.approvals")
        svc = Service()
        await rag.ingest(svc.llm)
        await svc.start()
        runs = {}
        for v in [a.version, *([a.compare] if a.compare else [])]:
            await db.rows("TRUNCATE agent.memories")
            runs[v] = await run_version(svc, cases, v)
        if svc.llm.langfuse:
            svc.llm.langfuse.flush()
    passed = {v: report(v, d) for v, d in runs.items()}
    if a.compare:
        x, y = ({d["id"]: not d["bad"] for d in runs[v]} for v in (a.version, a.compare))
        print(f"\n{a.version} hơn {a.compare} ở: {[i for i in x if x[i] and not y[i]]}\n{a.version} kém {a.compare} ở: {[i for i in x if y[i] and not x[i]]}")
    out = sandbox.ROOT / "evals/reports" / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({"models": [settings.model_fast, settings.model_smart], "runs": runs}, ensure_ascii=False, indent=1, default=str))
    print(f"\nBáo cáo: {out}\nNgưỡng {BAR:.0%}, nhóm security {SECURITY_BAR:.0%}: {'ĐẠT' if passed[a.version] else 'CHƯA ĐẠT'}")
    return passed[a.version]


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--version", default="v1")
    p.add_argument("--compare")
    p.add_argument("--group")
    p.add_argument("--limit", type=int)
    args = p.parse_args()
    mcp = sandbox.start("giftops_eval", 8093)
    try:
        good = asyncio.run(main(args))
    finally:
        mcp.terminate()
    sys.exit(0 if good else 1)
