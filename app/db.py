from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool

from .config import ROOT, settings

pool = AsyncConnectionPool(
    settings.dsn, min_size=1, max_size=15, open=False, kwargs={"autocommit": True, "row_factory": dict_row}
)


async def rows(sql: str, *args) -> list[dict]:
    async with pool.connection() as c:
        cur = await c.execute(sql, args or None)
        return await cur.fetchall() if cur.description else []


async def one(sql: str, *args) -> dict | None:
    found = await rows(sql, *args)
    return found[0] if found else None


async def migrate() -> None:
    async with pool.connection() as c:
        await c.execute((ROOT / "db" / "schema.sql").read_text())
