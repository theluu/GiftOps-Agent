import pg from "pg";
import { PostgresShop } from "./postgres.js";
import { buildApp } from "./server.js";
import { ShopifyShop } from "./shopify.js";

const need = (k: string) => { const v = process.env[k]; if (!v) throw new Error(`${k} is required`); return v; };
const shop = process.env.SHOP_BACKEND === "shopify"
  ? new ShopifyShop(need("SHOPIFY_DOMAIN"), need("SHOPIFY_TOKEN"), process.env.SHOPIFY_API_VERSION || "2026-10")
  : new PostgresShop(new pg.Pool({ connectionString: need("DATABASE_URL"), max: 10 }));
const tokens = { read: need("MCP_READ_TOKEN"), write: need("MCP_WRITE_TOKEN") };
if (tokens.read === tokens.write) throw new Error("Read and write tokens must differ");
const port = Number(process.env.PORT ?? 8091);
buildApp(shop, tokens).listen(port, () => console.log(`mcp on :${port}`));
