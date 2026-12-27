"""A separate database and MCP server, so tests and evals never touch the demo data. Import this before app.*"""

import os
import subprocess
import time
import urllib.request
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent


def start(name: str, port: int) -> subprocess.Popen:
    from app.config import settings

    base = settings.dsn.rsplit("/", 1)[0]
    with psycopg.connect(settings.dsn, autocommit=True) as c:
        if not c.execute("SELECT 1 FROM pg_database WHERE datname=%s", (name,)).fetchone():
            c.execute(f'CREATE DATABASE "{name}"')
    settings.database_url = f"{base}/{name}"
    settings.mcp_url = f"http://127.0.0.1:{port}/mcp"
    env = os.environ | {
        "DATABASE_URL": settings.database_url, "PORT": str(port), "SHOP_BACKEND": "postgres",
        "MCP_READ_TOKEN": settings.mcp_read_token.get_secret_value(),
        "MCP_WRITE_TOKEN": settings.mcp_write_token.get_secret_value()}
    if not (ROOT / "mcp-server/dist/index.js").exists():
        raise SystemExit("Chạy trước: cd mcp-server && npm ci && npm run build")
    p = subprocess.Popen(["node", "dist/index.js"], cwd=ROOT / "mcp-server", env=env, stdout=subprocess.DEVNULL)
    for _ in range(50):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            if p.poll() is not None:
                break
            return p
        except OSError:
            time.sleep(0.2)
    p.terminate()
    raise SystemExit(f"MCP server không chạy được trên cổng {port}")
