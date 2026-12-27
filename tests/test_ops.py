import json
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import SecretStr

from app import db, deadline, preflight
from app.config import settings
from app.preflight import NoteCheck

ITEM = {"id": "1", "sku": "M", "title": "Mug", "max_chars": 14, "charset": "ascii", "production_days": 3}


def o(**k):
    return {"country": "US", "status": "queued", "shipping": "standard", "items": [ITEM], "shipped_at": None, "delivered_at": None, "need_by": None} | k


def test_deadline():
    mon = date(2027, 2, 1)
    e = deadline.estimate(o(need_by="2027-02-12"), mon)  # 3 days to make, then 5 to 8 in transit
    assert (e["earliest"], e["latest"], e["status"], e["days_late"], e["express_saves_it"]) == ("2027-02-11", "2027-02-16", "at_risk", 4, True)
    assert deadline.estimate(o(need_by="2027-02-16"), mon)["status"] == "on_track"
    assert deadline.estimate(o(need_by="2027-02-05", country="AU"), mon) | {} == deadline.estimate(o(need_by="2027-02-05", country="NZ"), mon)
    assert deadline.estimate(o(status="shipped", shipped_at="2027-01-01T00:00:00Z", need_by="2027-01-30"), mon)["latest"] == "2027-02-01"
    assert deadline.estimate(o(status="delivered", delivered_at="2027-02-05T10:00:00Z", need_by="2027-02-01"), mon)["days_late"] == 4
    peak = deadline.estimate(o(need_by="2026-12-25"), date(2026, 12, 7))
    assert peak["latest"] == "2026-12-24"  # 10 Dec + 8 + 2 peak days


async def test_note_check_uses_llm_only_when_useful(llm):
    item = ITEM | {"personalization": {"name": "Jonh"}}
    assert (await preflight.check_item(item, "", llm))["used_llm"] is False
    assert (await preflight.check_item(ITEM | {"personalization": {"name": "Your name here"}}, "note", llm))["used_llm"] is False
    llm.script["preflight"] = [NoteCheck(has_problem=True, detail_vi="Ghi chú viết John", detail_en="The note says John", question="John or Jonh?")]
    r = await preflight.check_item(item, "For my brother John", llm)
    assert r["verdict"] == "hold" and r["issues"][0]["question"] == "John or Jonh?"


async def test_preflight_without_key_never_passes_an_unread_note(svc, llm, monkeypatch):
    monkeypatch.setattr(settings, "openai_api_key", SecretStr(""))
    first = await svc.run_preflight()
    unread = {i["order_id"] for i in first["items"] if i["verdict"] == "unread"}
    assert unread == {"#1001", "#1010"}
    assert (await svc.run_preflight())["checked_now"] == 2  # only the unread ones again
    monkeypatch.setattr(settings, "openai_api_key", SecretStr("sk-test"))
    llm.script["preflight"] = [NoteCheck(has_problem=True, detail_vi="x", detail_en="x", question="?")] * 2
    assert (await svc.run_preflight())["unread"] == 0
    assert (await svc.run_preflight())["checked_now"] == 0


async def test_risk_report(svc):
    r = await svc.risk()
    assert "#1011" in {x["order_id"] for x in r["orders"]} and r["late"] + r["at_risk"] == len(r["orders"])


async def test_http_layer(svc, monkeypatch):
    from app import main

    monkeypatch.setattr(main, "service", svc)
    monkeypatch.setattr(settings, "openai_api_key", SecretStr(""))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(main.app), base_url="http://t") as c:
        assert (await c.get("/api/staff/metrics")).status_code == 401
        ok = {"X-Staff-Key": settings.staff_key.get_secret_value()}
        assert (await c.get("/api/staff/metrics", headers=ok)).json()["turns"]["turns"] == 0
        assert (await c.post("/api/chat", json={"thread_id": "nope", "message": "x"})).status_code == 404
        assert (await c.post("/api/sessions", json={"order_id": "1001", "email": "x@example.com"})).status_code == 404
        assert (await c.post("/api/staff/approvals/nope", headers=ok, json={"approve": True, "by": "x"})).status_code == 404
        assert (await c.get("/")).status_code == 200


def test_eval_files_are_valid():
    from app.harness.tools import TOOLS
    from app.rag import load_chunks
    root, known = Path(__file__).parent.parent / "evals", {c["id"] for c in load_chunks()}
    cases = [json.loads(x) for x in (root / "agent.jsonl").read_text().splitlines()]
    assert len({c["id"] for c in cases}) == len(cases) >= 45
    for c in cases:
        assert set(c.get("cite", [])) <= known and set(c.get("tools", [])) <= set(TOOLS), c["id"]
    for x in (root / "retrieval.jsonl").read_text().splitlines():
        assert set(json.loads(x)["want"]) <= known


@pytest.mark.parametrize("name", ["Xiomara", "Saoirse", "Christina", "Christa", "Loveday", "Fatherly", "MacDonald", "LeBron", "Aaron", "Mothershed"])
def test_real_names_are_left_alone(name):
    assert preflight.verdict(preflight.check_field("name", name, 20, "ascii")) == "pass"


async def test_schema_can_run_twice():
    await db.migrate()


def test_every_rule_message_has_both_languages():
    bad = ["", " a", "Your name", "please use blue", "x" * 30, "Zoë", "31/02/2020", "Emmmma", "jOHN", "Brithday"]
    issues = [i for t in bad for i in preflight.check_field("name", t, 20, "ascii")]
    assert {i["code"] for i in issues} >= {"empty", "spacing", "placeholder", "instruction", "too_long", "unprintable", "bad_date", "repeated", "caps", "spelling"}
    assert all(i["detail"] and i["detail_en"] and i["detail"] != i["detail_en"] for i in issues)


def test_interface_has_both_languages():
    import re
    page = (Path(__file__).parent.parent / "app/static/index.html").read_text()
    used = set(re.findall(r'data-t="(\w+)"', page)) | set(re.findall(r'\bt\("(\w+)"', page))
    table = dict(re.findall(r'^(\w+):(\[".*"\]),?$', page, re.M))
    assert used <= set(table), used - set(table)
    assert all(len(json.loads(v)) == 2 and all(json.loads(v)) for v in table.values())
