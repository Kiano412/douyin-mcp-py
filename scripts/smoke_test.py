"""Smoke test: connect over stdio, list tools, call check_login_status.

Headless is forced on and a hard timeout guards every step, so this
never hangs. On a fresh profile / blocked network the expected result
is "not logged in" or a navigation error dict — both are fine.
"""
import asyncio
import os
import sys
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main() -> int:
    env = dict(os.environ)
    env["DOUYIN_HEADLESS"] = "1"
    env["PYTHONPATH"] = str(ROOT / "src")
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "douyin_mcp"],
        env=env,
        cwd=str(ROOT),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await asyncio.wait_for(session.initialize(), timeout=30)
            tools = await asyncio.wait_for(session.list_tools(), timeout=30)
            names = [t.name for t in tools.tools]
            print("TOOLS:", ", ".join(names))
            result = await asyncio.wait_for(
                session.call_tool("check_login_status", {"surface": "creator"}),
                timeout=90,
            )
            for block in result.content:
                print("CHECK_LOGIN_STATUS:", getattr(block, "text", block))
            print("isError:", result.isError)
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
