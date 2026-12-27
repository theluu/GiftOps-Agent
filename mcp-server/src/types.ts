import { z } from "zod";

export type Status = "queued" | "printing" | "shipped" | "delivered" | "cancelled";

export interface Item {
  id: string; sku: string; title: string; qty: number; price: number;
  personalization: Record<string, string>; replaced: boolean;
  max_chars: number; charset: "ascii" | "latin"; print_method: string; production_days: number;
}
export interface Order {
  id: string; email: string; customer_name: string; country: string; currency: string;
  total: number; refunded: number; created_at: string; status: Status;
  shipping: "standard" | "express"; tracking_number: string | null;
  shipped_at: string | null; delivered_at: string | null; need_by: string | null;
  occasion: string | null; note: string; items: Item[];
}

const orderId = z.string().regex(/^#?\d{1,10}$/).transform((s) => (s.startsWith("#") ? s : `#${s}`));

export const ActionSchema = z.discriminatedUnion("type", [
  z.object({
    type: z.literal("update_personalization"), order_id: orderId, item_id: z.string(),
    field: z.string(), value: z.string().trim().min(1).max(200),
  }),
  z.object({
    type: z.literal("create_refund"), order_id: orderId, amount: z.number().positive().max(100000),
    reason: z.enum(["misprint", "damaged", "lost", "late", "customer_typo", "changed_mind"]),
  }),
  z.object({
    type: z.literal("create_replacement"), order_id: orderId, item_id: z.string(),
    reason: z.enum(["misprint", "damaged", "lost"]),
  }),
]);
export type Action = z.infer<typeof ActionSchema>;
export const OrderId = orderId;

/** A business rule said no. The message is safe to show to the agent. */
export class RuleError extends Error {}

export interface ShopBackend {
  getOrder(id: string): Promise<Order | null>;
  listOpenOrders(limit: number): Promise<Order[]>;
  checkAction(action: Action): Promise<void>;
  executeAction(action: Action, key: string, approvedBy: string): Promise<Record<string, unknown>>;
}
