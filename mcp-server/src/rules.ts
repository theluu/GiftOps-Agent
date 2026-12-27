import { type Action, type Item, type Order, RuleError } from "./types.js";

const DAY = 86_400_000;
export const CLAIM_DAYS = 30;
export const LOST_AFTER_DAYS = 20;

/** Highest share of the order total that each reason can refund. Mirrors kb/refunds.md. */
export const REFUND_CAP = {
  misprint: 1, damaged: 1, lost: 1, changed_mind: 1, customer_typo: 0.5, late: 0.2,
} as const;

const days = (from: string, now: Date) => (now.getTime() - new Date(from).getTime()) / DAY;
const cents = (n: number) => Math.round(n * 100);

function item(order: Order, id: string): Item {
  const found = order.items.find((i) => i.id === id);
  if (!found) throw new RuleError(`Item ${id} is not in order ${order.id}`);
  return found;
}

function requireDeliveredClaim(order: Order, now: Date) {
  if (order.status !== "delivered" || !order.delivered_at)
    throw new RuleError("This claim is only possible after delivery");
  if (days(order.delivered_at, now) > CLAIM_DAYS)
    throw new RuleError(`The ${CLAIM_DAYS}-day claim window has closed`);
}

function requireLost(order: Order, now: Date) {
  if (order.status !== "shipped" || !order.shipped_at || days(order.shipped_at, now) < LOST_AFTER_DAYS)
    throw new RuleError(`A parcel counts as lost ${LOST_AFTER_DAYS} days after shipping without delivery`);
}

export function maxRefund(order: Order, reason: keyof typeof REFUND_CAP): number {
  const cap = Math.floor(cents(order.total) * REFUND_CAP[reason]);
  return Math.max(0, Math.min(cap, cents(order.total)) - cents(order.refunded)) / 100;
}

/** Runs when the agent proposes AND again, on the locked row, when a person has approved. */
export function validate(order: Order, action: Action, now = new Date()): void {
  if (order.status === "cancelled") throw new RuleError("The order is cancelled");

  switch (action.type) {
    case "update_personalization": {
      if (order.status !== "queued")
        throw new RuleError(`Personalization is locked: the order is already ${order.status}`);
      const it = item(order, action.item_id);
      if (!(action.field in it.personalization))
        throw new RuleError(`Unknown field "${action.field}". Fields: ${Object.keys(it.personalization).join(", ")}`);
      if ([...action.value].length > it.max_chars)
        throw new RuleError(`Text is longer than the ${it.max_chars} characters this product can print`);
      const allowed = it.charset === "ascii" ? /^[\x20-\x7e]+$/ : /^[\x20-\x7e\u00a0-\u024f\u2018\u2019]+$/;
      if (!allowed.test(action.value)) throw new RuleError("Text has characters this product cannot print");
      return;
    }
    case "create_refund": {
      if (action.reason === "lost") requireLost(order, now);
      else if (action.reason === "changed_mind") {
        if (order.status !== "queued")
          throw new RuleError("Personalized items cannot be returned for a change of mind once printing has started");
      } else if (action.reason === "late") {
        const arrived = order.delivered_at ? new Date(order.delivered_at) : now;
        if (!order.need_by || arrived.getTime() < new Date(order.need_by).getTime() + DAY)
          throw new RuleError("The order has not missed its need-by date");
      } else requireDeliveredClaim(order, now);
      const max = maxRefund(order, action.reason);
      if (cents(action.amount) > cents(max))
        throw new RuleError(`Refund is above the limit of ${max.toFixed(2)} ${order.currency} for "${action.reason}"`);
      return;
    }
    case "create_replacement": {
      const it = item(order, action.item_id);
      if (it.replaced) throw new RuleError("This item already has a replacement");
      if (order.refunded > 0) throw new RuleError("The order already has a refund; a person must review a replacement");
      if (action.reason === "lost") requireLost(order, now);
      else requireDeliveredClaim(order, now);
    }
  }
}
