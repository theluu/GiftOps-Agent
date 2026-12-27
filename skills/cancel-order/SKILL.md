---
name: cancel-order
description: Customer wants to cancel, return, or has changed their mind.
---
1. Call get_order and search the change of mind policy.
2. Status queued: propose create_refund with reason changed_mind for the full order total. This also cancels the order.
3. Any later status: explain that the personalized item cannot be returned. Do not offer a refund.
