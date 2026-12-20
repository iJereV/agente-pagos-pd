"""Tool spec for Agent Registry, generated from the MCP server itself.

Agent Registry does not introspect a manually registered MCP server, so Terraform
uploads this spec. A test fails when the committed file drifts from the server.

Regenerate with:
    uv run --package mcp-shop python -m mcp_shop.toolspec services/mcp-shop/toolspec.json
"""

import asyncio
import json
import sys
from pathlib import Path
from typing import Any, cast

from mcp_shop.application.shop import Shop
from mcp_shop.server import build_server

SPEC_FIELDS = ("name", "title", "description", "inputSchema", "annotations")


async def tool_spec() -> dict[str, Any]:
    # Listing tools never calls them, so no shop is needed.
    server = build_server(cast(Shop, None))
    tools = await server.list_tools()
    dumped = [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]
    return {
        "tools": sorted(
            ({key: tool[key] for key in SPEC_FIELDS if key in tool} for tool in dumped),
            key=lambda tool: tool["name"],
        )
    }


def render(spec: dict[str, Any]) -> str:
    return json.dumps(spec, indent=2, sort_keys=True) + "\n"


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit("usage: python -m mcp_shop.toolspec <output.json>")
    Path(sys.argv[1]).write_text(render(asyncio.run(tool_spec())), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
