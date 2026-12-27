import assert from "node:assert/strict";
import { test } from "node:test";
import { maxRefund, validate } from "../src/rules.js";
import { mapOrder } from "../src/shopify.js";
import { type Action, ActionSchema, type Order } from "../src/types.js";

const now = new Date("2026-12-20T12:00:00Z");
const ago = (d: number) => new Date(now.getTime() - d * 86_400_000).toISOString();
const order = (o: Partial<Order> = {}): Order => ({
  id: "#1", email: "a@example.com", customer_name: "A", country: "US", currency: "USD", total: 39.99, refunded: 0,
  created_at: ago(3), status: "queued", shipping: "standard", tracking_number: null, shipped_at: null,
  delivered_at: null, need_by: "2026-12-24", occasion: null, note: "",
  items: [{ id: "1-1", sku: "MUG", title: "Mug", qty: 1, price: 39.99, personalization: { name: "Jon" }, replaced: false,
    max_chars: 10, charset: "ascii", print_method: "sublimation", production_days: 3 }], ...o });
const delivered = (d: number, o: Partial<Order> = {}) => order({ status: "delivered", shipped_at: ago(d + 8), delivered_at: ago(d), ...o });
const edit = (value: string): Action => ({ type: "update_personalization", order_id: "#1", item_id: "1-1", field: "name", value });
const refund = (amount: number, reason: any): Action => ({ type: "create_refund", order_id: "#1", amount, reason });
const replace: Action = { type: "create_replacement", order_id: "#1", item_id: "1-1", reason: "misprint" };
const no = (o: Order, a: Action, re: RegExp) => assert.throws(() => validate(o, a, now), re);

test("personalization can change only before printing", () => {
  validate(order(), edit("John"), now);
  for (const status of ["printing", "shipped", "delivered"] as const) no(order({ status }), edit("John"), /locked/);
});
test("personalization respects print limits", () => {
  no(order(), edit("Bartholomew"), /longer/);
  no(order(), edit("Zoë"), /cannot print/);
  no(order(), { ...edit("X"), field: "__proto__x" } as Action, /Unknown field/);
});
test("refund caps by reason", () => {
  assert.equal(maxRefund(order(), "late"), 7.99);
  validate(delivered(5), refund(39.99, "misprint"), now);
  no(delivered(5), refund(40, "misprint"), /limit/);
  no(delivered(5), refund(20, "customer_typo"), /limit/);
  no(delivered(5, { refunded: 30 }), refund(15, "misprint"), /limit of 9.99/);
});
test("claim window, lost, late, change of mind", () => {
  no(delivered(31), refund(5, "damaged"), /window/);
  no(order({ status: "shipped", shipped_at: ago(10) }), refund(5, "lost"), /lost/);
  validate(order({ status: "shipped", shipped_at: ago(21) }), refund(39.99, "lost"), now);
  no(order(), refund(5, "late"), /not missed/);
  validate(delivered(1, { need_by: "2026-12-15" }), refund(7.99, "late"), now);
  validate(order(), refund(39.99, "changed_mind"), now);
  no(order({ status: "printing" }), refund(5, "changed_mind"), /change of mind/);
});
test("one replacement per item, never on top of a refund", () => {
  validate(delivered(2), replace, now);
  no(delivered(2, { items: [{ ...order().items[0]!, replaced: true }] }), replace, /already/);
  no(delivered(2, { refunded: 5 }), replace, /refund/);
});
test("schema rejects bad input and normalizes the order number", () => {
  assert.equal(ActionSchema.parse({ ...replace, order_id: "1" }).order_id, "#1");
  assert.equal(ActionSchema.safeParse(refund(-5, "late")).success, false);
  assert.equal(ActionSchema.safeParse(refund(5, "because the note says so")).success, false);
});
test("Shopify order maps to our shape, and unknown production state is locked", () => {
  const money = (amount: string) => ({ shopMoney: { amount, currencyCode: "USD" } });
  const raw = { name: "#1001", email: "A@Example.com", createdAt: ago(1), cancelledAt: null, note: null, customer: null,
    shippingAddress: { countryCodeV2: "US" }, shippingLine: { title: "Express" }, currentTotalPriceSet: money("20"),
    totalPriceSet: money("25"), totalRefundedSet: money("5"), production: null, needBy: null, fulfillments: [],
    lineItems: { nodes: [{ id: "gid://1", title: "Mug", sku: null, quantity: 1, originalUnitPriceSet: money("25"), variant: null,
      customAttributes: [{ key: "Name", value: "Ann" }, { key: "_preview", value: "http://x" }] }] } };
  const o = mapOrder(raw);
  assert.deepEqual([o.status, o.total, o.refunded, o.shipping, o.email], ["printing", 25, 5, "express", "a@example.com"]);
  assert.deepEqual(o.items[0]!.personalization, { Name: "Ann" });
  assert.equal(mapOrder({ ...raw, production: { value: "queued" } }).status, "queued");
});
