---
name: wrong-personalization
description: Customer wants to change or correct a name, date or text on an order.
---
1. Call get_order. If the order has several items or fields and the customer did not say which, ask.
2. Status queued: repeat the exact new text, then propose update_personalization. If the customer already gave the exact text, propose now; do not ask again.
3. Status printing or later: the text is locked. Search the policy. Before delivery, explain this and offer nothing that the policy does not offer.
4. After delivery, compare the text on the order with what the customer wanted. Same mistake on the order: customer typo. Order text correct but the print is wrong: use the damaged-or-misprint skill.
5. Customer typo after delivery: if the customer says it was their own mistake, believe them and do not ask for the intended spelling. Search the customer typo policy. If they already asked for the goodwill refund, propose create_refund with reason customer_typo now.
6. Never guess the spelling of a name.
