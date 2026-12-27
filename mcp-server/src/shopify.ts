import { type Action, type Order, RuleError, type ShopBackend, type Status } from "./types.js";

/**
 * Read-only adapter for the Shopify GraphQL Admin API.
 * Shopify knows payment and fulfillment, not the print queue, so production state, need-by date and
 * print limits come from "giftops" metafields that the production system must write.
 * Writes stay off until they have been tested on a dev store.
 */
const ITEM_FIELDS = `id title sku quantity originalUnitPriceSet { shopMoney { amount } }
  customAttributes { key value }
  variant { product { limits: metafield(namespace: "giftops", key: "print_limits") { value } } }`;
const ORDER_FIELDS = `name email createdAt cancelledAt note displayFulfillmentStatus
  customer { displayName } shippingAddress { countryCodeV2 } shippingLine { title }
  currentTotalPriceSet { shopMoney { amount currencyCode } } totalPriceSet { shopMoney { amount } }
  totalRefundedSet { shopMoney { amount } }
  production: metafield(namespace: "giftops", key: "production_status") { value }
  needBy: metafield(namespace: "giftops", key: "need_by") { value }
  fulfillments(first: 5) { createdAt deliveredAt trackingInfo { number } }
  lineItems(first: 50) { nodes { ${ITEM_FIELDS} } }`;

/* eslint-disable @typescript-eslint/no-explicit-any */
export function mapOrder(o: any): Order {
  const f = o.fulfillments?.[0];
  const status: Status = o.cancelledAt ? "cancelled" : f?.deliveredAt ? "delivered" : f ? "shipped"
    : o.production?.value === "queued" ? "queued" : "printing"; // unknown means locked, the safe side
  return {
    id: o.name, email: (o.email ?? "").toLowerCase(), customer_name: o.customer?.displayName ?? "",
    country: o.shippingAddress?.countryCodeV2 ?? "", currency: o.currentTotalPriceSet.shopMoney.currencyCode,
    total: Number(o.totalPriceSet.shopMoney.amount), refunded: Number(o.totalRefundedSet.shopMoney.amount),
    created_at: o.createdAt, status, shipping: /express/i.test(o.shippingLine?.title ?? "") ? "express" : "standard",
    tracking_number: f?.trackingInfo?.[0]?.number ?? null, shipped_at: f?.createdAt ?? null,
    delivered_at: f?.deliveredAt ?? null, need_by: o.needBy?.value ?? null, occasion: null, note: o.note ?? "",
    items: o.lineItems.nodes.map((i: any) => {
      const limits = JSON.parse(i.variant?.product?.limits?.value ?? "{}");
      return {
        id: i.id, sku: i.sku ?? "", title: i.title, qty: i.quantity,
        price: Number(i.originalUnitPriceSet.shopMoney.amount),
        // Shopify convention: a leading underscore marks a hidden, app-internal property.
        personalization: Object.fromEntries(i.customAttributes.filter((a: any) => !a.key.startsWith("_"))
          .map((a: any) => [a.key, a.value ?? ""])),
        replaced: false, max_chars: limits.max_chars ?? 20, charset: limits.charset ?? "ascii",
        print_method: limits.print_method ?? "", production_days: limits.production_days ?? 5,
      };
    }),
  };
}

export class ShopifyShop implements ShopBackend {
  constructor(private domain: string, private token: string, private version: string) {}

  private async gql(query: string, variables: object): Promise<any> {
    for (let attempt = 0; ; attempt++) {
      const res = await fetch(`https://${this.domain}/admin/api/${this.version}/graphql.json`, {
        method: "POST", signal: AbortSignal.timeout(15_000),
        headers: { "Content-Type": "application/json", "X-Shopify-Access-Token": this.token },
        body: JSON.stringify({ query, variables }),
      });
      const body: any = res.headers.get("content-type")?.includes("json") ? await res.json() : {};
      const throttled = res.status === 429 || body.errors?.[0]?.extensions?.code === "THROTTLED";
      if (throttled && attempt < 3) { await new Promise((r) => setTimeout(r, 1000 * 2 ** attempt)); continue; }
      if (!res.ok || body.errors) throw new Error(`Shopify request failed (${res.status})`);
      return body.data;
    }
  }

  async getOrder(id: string) {
    const d = await this.gql(`query($q: String!) { orders(first: 1, query: $q) { nodes { ${ORDER_FIELDS} } } }`,
      { q: `name:"${id}"` });
    const node = d.orders.nodes[0];
    return node?.name === id ? mapOrder(node) : null;
  }

  async listOpenOrders(limit: number) {
    const out: Order[] = [];
    let after: string | null = null;
    while (out.length < limit) {
      const d: any = await this.gql(`query($after: String) { orders(first: 25, after: $after, query: "status:open") {
        nodes { ${ORDER_FIELDS} } pageInfo { hasNextPage endCursor } } }`, { after });
      out.push(...d.orders.nodes.map(mapOrder).filter((o: Order) => !["delivered", "cancelled"].includes(o.status)));
      if (!d.orders.pageInfo.hasNextPage) break;
      after = d.orders.pageInfo.endCursor;
    }
    return out.slice(0, limit);
  }

  async checkAction(_: Action): Promise<void> { throw new RuleError("Writes are disabled for the live Shopify store"); }
  async executeAction(): Promise<never> { throw new RuleError("Writes are disabled for the live Shopify store"); }
}
