"""MCP client. The service reaches orders only through here."""

import json

from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from .config import settings


class ShopRule(Exception):
    """A business rule refused the request."""


class ShopDown(Exception):
    pass


async def call(tool: str, write: bool = False, **args):
    token = settings.mcp_write_token if write else settings.mcp_read_token
    headers = {"Authorization": f"Bearer {token.get_secret_value()}"}
    try:
        async with streamablehttp_client(settings.mcp_url, headers=headers, timeout=15) as (r, w, _):
            async with ClientSession(r, w) as s:
                await s.initialize()
                result = await s.call_tool(tool, args)
    except Exception as e:
        raise ShopDown("Shop system is unavailable") from e
    text = result.content[0].text if result.content else ""
    try:
        data = json.loads(text)
    except ValueError:  # The SDK reports schema errors as plain text.
        raise ShopRule("Invalid input: " + text[:300]) from None
    if result.isError:
        raise ShopRule(data["error"]) if data.get("rule") else ShopDown(data.get("error", "failed"))
    return data
