"""Check personalization before printing. Fixed workflow: free rules first, LLM only where rules cannot see."""

import hashlib
import json
import re
from datetime import date
from difflib import SequenceMatcher

from pydantic import BaseModel

PLACEHOLDER = re.compile(
    r"^(your|enter|insert|type|add)?\s*(name|text|date|title|message)\s*(here)?$|^(n/?a|none|null|test|tbd|x{2,}|\.+|-+|\?+)$", re.I)
INSTRUCTION = re.compile(
    r"\b(please|pls|same as|as (in|per) (the )?(photo|picture|note|last)|see note|in (red|blue|gold|white|black|pink)\b"
    r"|(font|colou?r) ?:|leave (it )?blank|no text|instead of|not sure|let me know)", re.I)
# Words that gifts often carry. Names are never checked against this list.
WORDS = """happy merry christmas birthday anniversary valentine mother father grandma grandpa mommy daddy family
forever always love loved friend friends sister brother graduation wedding married congratulations established
blessed beautiful daughter husband retirement memory remember together thanksgiving""".split()
BLOCK = {"empty", "placeholder", "too_long", "unprintable", "instruction", "bad_date"}


def _issue(code: str, field: str, vi: str, en: str, fix: str | None = None) -> dict:
    return {"code": code, "field": field, "detail": vi, "detail_en": en, "fix": fix}


def _misspelled(word: str) -> str | None:
    w = word.lower()
    if len(w) < 5 or w in WORDS or w.rstrip("s") in WORDS:
        return None
    for good in WORDS:
        same_letters = sorted(w) == sorted(good)
        close = abs(len(w) - len(good)) <= 1 and SequenceMatcher(None, w, good).ratio() >= 0.87
        if len(good) >= 5 and w[0] == good[0] and (same_letters or close):
            return good
    return None


def check_field(field: str, value: str, max_chars: int, charset: str) -> list[dict]:
    out = []
    text = re.sub(r"\s+", " ", value).strip()
    if not text:
        return [_issue("empty", field, "Chưa có nội dung", "No text entered")]
    if text != value:
        out.append(_issue("spacing", field, "Thừa khoảng trắng", "Extra spaces", text))
    if PLACEHOLDER.match(text):
        out.append(_issue("placeholder", field, f"“{text}” là chữ mẫu, khách chưa điền", f"“{text}” is sample text; the customer did not fill it in"))
    if INSTRUCTION.search(text):
        out.append(_issue("instruction", field, "Khách ghi yêu cầu vào ô nội dung in", "The customer typed an instruction instead of the text"))
    if len(text) > max_chars:
        out.append(_issue("too_long", field, f"{len(text)} ký tự, tối đa {max_chars}", f"{len(text)} characters, limit {max_chars}"))
    ok = r"\x20-\x7e" + ("\u00a0-\u024f\u2018\u2019" if charset == "latin" else "")
    if bad := sorted(set(re.findall(f"[^{ok}]", text))):
        out.append(_issue("unprintable", field, "Không in được: " + " ".join(bad), "Cannot be printed: " + " ".join(bad)))
    for a, b, y in re.findall(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b", text):
        valid = []
        for day, month in {(a, b), (b, a)}:
            try:
                valid.append(date(int(y), int(month), int(day)))
            except ValueError:
                pass
        if not valid:
            out.append(_issue("bad_date", field, f"Ngày {a}/{b}/{y} không tồn tại", f"The date {a}/{b}/{y} does not exist"))
    if re.search(r"([A-Za-z])\1\1", text) and not re.search(r"\b[IVX]+\b|x{2,}", text):
        out.append(_issue("repeated", field, "Một chữ cái lặp 3 lần", "One letter repeats 3 times"))
    if re.search(r"\b[a-z][A-Z]{2,}\b", text):
        out.append(_issue("caps", field, "Có thể quên tắt Caps Lock", "Caps Lock may have been on"))
    for word in re.findall(r"[A-Za-z]+", text):
        if good := _misspelled(word):
            out.append(_issue("spelling", field, f"“{word}” có thể là “{good}”", f"“{word}” may be “{good}”"))
    return out


def check_rules(item: dict) -> list[dict]:
    return [i for f, v in item["personalization"].items()
            for i in check_field(f, v or "", item["max_chars"], item["charset"])]


def verdict(issues: list[dict]) -> str:
    """hold = ask the customer; fix = safe automatic cleanup; pass = print."""
    if any(i["code"] != "spacing" for i in issues):
        return "hold"
    return "fix" if issues else "pass"


class NoteCheck(BaseModel):
    has_problem: bool
    detail_vi: str
    detail_en: str
    question: str


def content_hash(item: dict, note: str) -> str:
    return hashlib.sha256(json.dumps([item["personalization"], note, item["sku"]], sort_keys=True).encode()).hexdigest()


async def check_item(item: dict, note: str, llm=None) -> dict:
    issues, used = check_rules(item), False
    # Rules already block it, or there is no note to compare: the LLM would add cost, not information.
    if llm and note.strip() and not any(i["code"] in BLOCK for i in issues):
        from .config import prompt

        used = True
        r: NoteCheck = await llm.structured("preflight", "fast", NoteCheck, [
            ("system", prompt("preflight")),
            ("user", json.dumps({"print": item["personalization"], "note": note, "product": item["title"]},
                                ensure_ascii=False)),
        ], ref=item["id"])
        if r.has_problem:
            issues.append(_issue("note_conflict", "note", r.detail_vi, r.detail_en) | {"question": r.question})
    return {"verdict": verdict(issues), "issues": issues, "used_llm": used}
