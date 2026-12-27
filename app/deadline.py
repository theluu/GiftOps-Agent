"""Will the gift arrive in time? Pure date arithmetic, so no LLM is involved."""

from datetime import date, datetime, timedelta

EUROPE = set("AT BE BG CH CY CZ DE DK EE ES FI FR GB GR HR HU IE IT LT LU LV MT NL NO PL PT RO SE SI SK".split())
# Business days in transit (min, max). Mirrors kb/shipping.md.
TRANSIT = {
    "US": {"standard": (5, 8), "express": (2, 3)},
    "EU": {"standard": (7, 12), "express": (3, 5)},
    "OTHER": {"standard": (10, 18), "express": (6, 9)},
}
PEAK_EXTRA = 2


def add_business_days(start: date, n: int) -> date:
    d = start
    while n > 0:
        d += timedelta(days=1)
        n -= d.weekday() < 5
    return d


def is_peak(d: date) -> bool:
    return (11, 20) <= (d.month, d.day) <= (12, 24)


def _date(value) -> date | None:
    if value is None or type(value) is date:
        return value
    if isinstance(value, datetime):
        return value.date()
    return datetime.fromisoformat(value.replace("Z", "+00:00")).date()


def _eta(order: dict, today: date, shipping: str) -> tuple[date, date]:
    region = "US" if order["country"] == "US" else "EU" if order["country"] in EUROPE else "OTHER"
    low, high = TRANSIT[region][shipping]
    if order["status"] == "shipped":
        ship = _date(order["shipped_at"])
    else:
        making = max((i["production_days"] for i in order["items"]), default=0)
        ship = add_business_days(today, making if order["status"] == "queued" else (making + 1) // 2)
    latest = add_business_days(ship, high + (PEAK_EXTRA if is_peak(ship) else 0))
    # An overdue parcel cannot arrive in the past.
    return max(add_business_days(ship, low), today), max(latest, today)


def estimate(order: dict, today: date | None = None) -> dict:
    today = today or date.today()
    need_by = _date(order.get("need_by"))
    if order["status"] == "cancelled":
        return {"status": "cancelled"}
    if order["status"] == "delivered":
        got = _date(order["delivered_at"])
        late = max(0, (got - need_by).days) if need_by else 0
        return {"status": "delivered", "delivered_on": str(got), "need_by": str(need_by or ""), "days_late": late}

    first, last = _eta(order, today, order["shipping"])
    out = {"earliest": str(first), "latest": str(last), "need_by": str(need_by or ""),
           "need_by_passed": bool(need_by and today > need_by)}
    if not need_by:
        return out | {"status": "no_deadline", "days_late": 0}
    status = "on_track" if last <= need_by else "at_risk" if first <= need_by else "late"
    out |= {"status": status, "days_late": max(0, (last - need_by).days)}
    if order["status"] == "shipped":
        out["days_in_transit"] = (today - _date(order["shipped_at"])).days
    elif status != "on_track" and order["shipping"] == "standard":
        out["express_saves_it"] = _eta(order, today, "express")[1] <= need_by
    return out
