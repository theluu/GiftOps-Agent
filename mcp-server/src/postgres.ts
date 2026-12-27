import pg from "pg";
import { validate } from "./rules.js";
import { type Action, type Order, RuleError, type ShopBackend } from "./types.js";

pg.types.setTypeParser(1700, Number); // numeric
pg.types.setTypeParser(1082, (v) => v); // keep dates as YYYY-MM-DD

const SELECT = `
  SELECT o.*, (SELECT coalesce(json_agg(json_build_object(
      'id', i.id, 'sku', i.sku, 'title', p.title, 'qty', i.qty, 'price', i.price,
      'personalization', i.personalization, 'replaced', i.replaced, 'max_chars', p.max_chars,
      'charset', p.charset, 'print_method', p.print_method, 'production_days', p.production_days)
      ORDER BY i.id), '[]') FROM shop.order_items i JOIN shop.products p USING (sku)
    WHERE i.order_id = o.id) AS items
  FROM shop.orders o`;

/** Key order must not matter when a retry is compared with the stored action. */
const canonical = (a: Record<string, unknown>) => JSON.stringify(Object.entries(a).sort(([x], [y]) => (x < y ? -1 : 1)));

/** Simulated shop: same interface as the Shopify adapter, data in Postgres. */
export class PostgresShop implements ShopBackend {
  constructor(private pool: pg.Pool) {}

  async getOrder(id: string, db: pg.Pool | pg.PoolClient = this.pool, lock = false): Promise<Order | null> {
    const { rows } = await db.query(`${SELECT} WHERE o.id = $1 ${lock ? "FOR UPDATE OF o" : ""}`, [id]);
    return rows[0] ?? null;
  }

  async listOpenOrders(limit: number): Promise<Order[]> {
    const { rows } = await this.pool.query(
      `${SELECT} WHERE o.status IN ('queued','printing','shipped') ORDER BY o.need_by NULLS LAST, o.id LIMIT $1`, [limit]);
    return rows;
  }

  async checkAction(action: Action): Promise<void> {
    const order = await this.getOrder(action.order_id);
    if (!order) throw new RuleError(`Order ${action.order_id} not found`);
    validate(order, action);
  }

  async executeAction(action: Action, key: string, approvedBy: string) {
    const db = await this.pool.connect();
    try {
      await db.query("BEGIN");
      // A concurrent call with the same key waits here until the first one commits.
      const claimed = await db.query(
        `INSERT INTO shop.actions (idempotency_key, order_id, action, approved_by)
         VALUES ($1,$2,$3,$4) ON CONFLICT DO NOTHING`, [key, action.order_id, action, approvedBy]);
      if (claimed.rowCount === 0) {
        const { rows } = await db.query("SELECT action, result FROM shop.actions WHERE idempotency_key=$1", [key]);
        if (canonical(rows[0].action) !== canonical(action))
          throw new RuleError("Idempotency key was already used for a different action");
        await db.query("COMMIT");
        return { ...rows[0].result, replayed: true };
      }
      const order = await this.getOrder(action.order_id, db, true);
      if (!order) throw new RuleError(`Order ${action.order_id} not found`);
      validate(order, action);

      const result: Record<string, unknown> = { ok: true, type: action.type, order_id: order.id };
      if (action.type === "update_personalization") {
        const before = order.items.find((i) => i.id === action.item_id)?.personalization[action.field];
        await db.query(
          "UPDATE shop.order_items SET personalization = jsonb_set(personalization, ARRAY[$2], to_jsonb($3::text)) WHERE id=$1",
          [action.item_id, action.field, action.value]);
        Object.assign(result, { before, after: action.value });
      } else if (action.type === "create_refund") {
        const cancel = action.reason === "changed_mind";
        await db.query(
          "UPDATE shop.orders SET refunded = refunded + $2, status = CASE WHEN $3 THEN 'cancelled' ELSE status END WHERE id=$1",
          [order.id, action.amount, cancel]);
        Object.assign(result, { refunded: action.amount, currency: order.currency, cancelled: cancel });
      } else {
        await db.query("UPDATE shop.order_items SET replaced = true WHERE id=$1", [action.item_id]);
        Object.assign(result, { item_id: action.item_id, replacement: "sent to production" });
      }
      await db.query("UPDATE shop.actions SET result=$2 WHERE idempotency_key=$1", [key, result]);
      await db.query("COMMIT");
      return result;
    } catch (e) {
      await db.query("ROLLBACK");
      throw e;
    } finally {
      db.release();
    }
  }
}
