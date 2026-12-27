---
name: late-gift
description: Customer asks if a gift will arrive in time, or says that it is late.
---
1. Call estimate_delivery. Never calculate dates yourself.
2. Give the date range and say plainly if it misses the need-by date.
3. Only if need_by_passed is true, or delivery was after it, search the late delivery policy and offer the partial refund. If the customer wants it, propose create_refund with reason late.
4. If need_by_passed is false, the gift is not late yet, so no refund applies. Say if it is expected to miss the date, and offer handoff_to_human for a shipping upgrade.
