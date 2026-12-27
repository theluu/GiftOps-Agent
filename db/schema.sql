CREATE EXTENSION IF NOT EXISTS vector;
CREATE SCHEMA IF NOT EXISTS shop;   -- only the MCP server touches this schema
CREATE SCHEMA IF NOT EXISTS agent;  -- owned by the FastAPI service

CREATE TABLE IF NOT EXISTS shop.products (
  sku text PRIMARY KEY, title text NOT NULL, kind text NOT NULL,
  price numeric(10,2) NOT NULL, max_chars int NOT NULL,
  charset text NOT NULL CHECK (charset IN ('ascii','latin')),
  print_method text NOT NULL, production_days int NOT NULL);
CREATE TABLE IF NOT EXISTS shop.orders (
  id text PRIMARY KEY, email text NOT NULL, customer_name text NOT NULL,
  country text NOT NULL, currency text NOT NULL DEFAULT 'USD',
  total numeric(10,2) NOT NULL, refunded numeric(10,2) NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL,
  status text NOT NULL CHECK (status IN ('queued','printing','shipped','delivered','cancelled')),
  shipping text NOT NULL DEFAULT 'standard' CHECK (shipping IN ('standard','express')),
  tracking_number text, shipped_at timestamptz, delivered_at timestamptz,
  need_by date, occasion text, note text NOT NULL DEFAULT '');
CREATE TABLE IF NOT EXISTS shop.order_items (
  id text PRIMARY KEY, order_id text NOT NULL REFERENCES shop.orders(id) ON DELETE CASCADE,
  sku text NOT NULL REFERENCES shop.products(sku), qty int NOT NULL CHECK (qty > 0),
  price numeric(10,2) NOT NULL, personalization jsonb NOT NULL DEFAULT '{}',
  replaced boolean NOT NULL DEFAULT false);
CREATE INDEX IF NOT EXISTS order_items_order ON shop.order_items(order_id);
CREATE TABLE IF NOT EXISTS shop.actions (
  idempotency_key text PRIMARY KEY, order_id text NOT NULL, action jsonb NOT NULL,
  approved_by text NOT NULL, result jsonb, created_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE IF NOT EXISTS agent.chunks (
  id text PRIMARY KEY, title text NOT NULL, content text NOT NULL, hash text NOT NULL,
  embedding vector(1536),
  tsv tsvector GENERATED ALWAYS AS (to_tsvector('english', title || ' ' || content)) STORED);
CREATE INDEX IF NOT EXISTS chunks_tsv ON agent.chunks USING gin(tsv);
CREATE TABLE IF NOT EXISTS agent.embedding_cache (hash text PRIMARY KEY, embedding vector(1536) NOT NULL);
CREATE TABLE IF NOT EXISTS agent.threads (
  id text PRIMARY KEY, email text NOT NULL, order_id text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS agent.turns (
  id bigserial PRIMARY KEY, thread_id text NOT NULL, question text, answer text, status text NOT NULL,
  tier text, intent text, tools text[] NOT NULL DEFAULT '{}', citations text[] NOT NULL DEFAULT '{}',
  bad_citations int NOT NULL DEFAULT 0, latency_ms int NOT NULL, cost_usd numeric(12,6) NOT NULL DEFAULT 0,
  prompt_version text, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS agent.llm_calls (
  id bigserial PRIMARY KEY, ref text, purpose text NOT NULL, model text NOT NULL,
  input_tokens int NOT NULL, cached_tokens int NOT NULL, output_tokens int NOT NULL,
  latency_ms int NOT NULL, cost_usd numeric(12,6) NOT NULL, created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS agent.approvals (
  id text PRIMARY KEY, thread_id text NOT NULL, order_id text NOT NULL, action jsonb NOT NULL,
  summary text NOT NULL, status text NOT NULL DEFAULT 'pending'
    CHECK (status IN ('pending','executing','approved','rejected','failed')),
  decided_by text, note text, created_at timestamptz NOT NULL DEFAULT now(), decided_at timestamptz);
CREATE TABLE IF NOT EXISTS agent.handoffs (
  id bigserial PRIMARY KEY, thread_id text NOT NULL, reason text NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS agent.preflight (
  item_id text PRIMARY KEY, order_id text NOT NULL, verdict text NOT NULL, issues jsonb NOT NULL,
  used_llm boolean NOT NULL, content_hash text NOT NULL, checked_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS agent.memories (
  email text NOT NULL, kind text NOT NULL CHECK (kind IN ('language','name_spelling','preference')),
  fact text NOT NULL, updated_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (email, kind));
ALTER TABLE agent.preflight ADD COLUMN IF NOT EXISTS sku text;
ALTER TABLE agent.preflight ADD COLUMN IF NOT EXISTS content text;
ALTER TABLE agent.approvals ADD COLUMN IF NOT EXISTS facts jsonb NOT NULL DEFAULT '{}';
ALTER TABLE agent.handoffs ADD COLUMN IF NOT EXISTS reason_en text;
-- Cached results from an older layout are checked again.
DELETE FROM agent.preflight WHERE content IS NULL OR (issues <> '[]' AND NOT issues->0 ? 'detail_en');
ALTER TABLE agent.turns ADD COLUMN IF NOT EXISTS run text;
ALTER TABLE agent.turns ADD COLUMN IF NOT EXISTS trace jsonb NOT NULL DEFAULT '[]';
