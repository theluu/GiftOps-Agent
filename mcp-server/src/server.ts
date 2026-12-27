import { timingSafeEqual } from "node:crypto";
import { McpServer } from "@modelcontextprotocol/sdk/server/mcp.js";
import { StreamableHTTPServerTransport } from "@modelcontextprotocol/sdk/server/streamableHttp.js";
import express from "express";
import { z } from "zod";
import { ActionSchema, OrderId, RuleError, type ShopBackend } from "./types.js";

export type Scope = "read" | "write";

const ok = (data: unknown) => ({ content: [{ type: "text" as const, text: JSON.stringify(data) }] });
const fail = (e: unknown) => {
  if (!(e instanceof RuleError)) console.error("tool failed", e);
  const error = e instanceof RuleError ? e.message : "Shop system is unavailable";
  return { isError: true, content: [{ type: "text" as const, text: JSON.stringify({ error, rule: e instanceof RuleError }) }] };
};

export function buildServer(shop: ShopBackend, scope: Scope): McpServer {
  const s = new McpServer({ name: "giftops-shop", version: "1.0.0" });

  s.registerTool("get_order", {
    description: "Read one order. Returns it only when the email matches the order.",
    inputSchema: { order_id: OrderId, email: z.string().email() }, annotations: { readOnlyHint: true },
  }, async ({ order_id, email }) => {
    try {
      const o = await shop.getOrder(order_id);
      // Same answer for "missing" and "not yours", so order numbers cannot be probed.
      if (!o || o.email.toLowerCase() !== email.toLowerCase()) throw new RuleError("No order matches this number and email");
      return ok(o);
    } catch (e) { return fail(e); }
  });

  s.registerTool("list_open_orders", {
    description: "List orders not yet delivered. For back-office jobs.",
    inputSchema: { limit: z.number().int().min(1).max(1000).default(500) }, annotations: { readOnlyHint: true },
  }, async ({ limit }) => { try { return ok(await shop.listOpenOrders(limit)); } catch (e) { return fail(e); } });

  s.registerTool("check_action", {
    description: "Check an action against the business rules without changing anything.",
    inputSchema: { action: ActionSchema }, annotations: { readOnlyHint: true },
  }, async ({ action }) => { try { await shop.checkAction(action); return ok({ ok: true }); } catch (e) { return fail(e); } });

  if (scope === "write") {
    s.registerTool("execute_action", {
      description: "Apply an action that a person has approved. Safe to retry with the same key.",
      inputSchema: { action: ActionSchema, idempotency_key: z.string().min(16), approved_by: z.string().min(1) },
      annotations: { destructiveHint: true, idempotentHint: true },
    }, async ({ action, idempotency_key, approved_by }) => {
      try { return ok(await shop.executeAction(action, idempotency_key, approved_by)); } catch (e) { return fail(e); }
    });
  }
  return s;
}

const same = (a: string, b: string) => a.length === b.length && timingSafeEqual(Buffer.from(a), Buffer.from(b));

export function buildApp(shop: ShopBackend, tokens: Record<Scope, string>) {
  const app = express();
  app.use(express.json({ limit: "200kb" }));
  app.get("/health", (_req, res) => { res.json({ ok: true }); });
  app.post("/mcp", async (req, res) => {
    const token = (req.headers.authorization ?? "").replace(/^Bearer /, "");
    const scope = (["read", "write"] as const).find((s) => same(token, tokens[s]));
    if (!scope) { res.status(401).json({ error: "unauthorized" }); return; }
    // Stateless: one server per request, so instances can scale out.
    const transport = new StreamableHTTPServerTransport({ sessionIdGenerator: undefined, enableJsonResponse: true });
    const server = buildServer(shop, scope);
    res.on("close", () => { void transport.close(); void server.close(); });
    await server.connect(transport);
    await transport.handleRequest(req, res, req.body);
  });
  app.all("/mcp", (_req, res) => { res.status(405).end(); });
  return app;
}
