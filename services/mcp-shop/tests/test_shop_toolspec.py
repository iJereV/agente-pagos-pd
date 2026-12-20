"""The Agent Registry tool spec committed for Terraform matches the server."""

import json
from pathlib import Path

from mcp_shop.toolspec import tool_spec

SPEC_FILE = Path(__file__).resolve().parents[1] / "toolspec.json"


async def test_committed_spec_matches_the_server() -> None:
    committed = json.loads(SPEC_FILE.read_text(encoding="utf-8"))
    assert committed == await tool_spec(), (
        "toolspec.json is stale; regenerate it with "
        "`uv run --package mcp-shop python -m mcp_shop.toolspec services/mcp-shop/toolspec.json`"
    )


async def test_spec_lists_every_tool_with_annotations() -> None:
    spec = await tool_spec()
    names = [tool["name"] for tool in spec["tools"]]
    assert names == ["create_order", "get_balance", "get_order_status", "verify_receipt"]
    assert all("annotations" in tool for tool in spec["tools"])
