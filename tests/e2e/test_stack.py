"""The full system as a user runs it: CLI, HTTP API, background worker and MCP over stdio."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from mcp import Client, StdioServerParameters

from tests.e2e.conftest import BIN

if TYPE_CHECKING:
    from tests.e2e.conftest import Stack


def test_ingest_and_query_with_the_cli(stack: Stack) -> None:
    ingested = stack.run("ingest", "examples/corpus")
    assert ingested.returncode == 0, ingested.stderr
    assert ingested.stdout.count("succeeded") + ingested.stdout.count("unchanged") == 16

    asked = stack.run(
        "ask", "--json", "How do I mitigate Kafka consumer lag on notification-worker?"
    )
    answer = json.loads(asked.stdout)
    assert answer["grounded"]
    assert any("kafka" in c["source_uri"] for c in answer["citations"])

    similar = stack.run(
        "similar",
        "--json",
        "-",
        input_text="2026-01-02T03:04:05Z ERROR sqlalchemy.exc.TimeoutError: QueuePool limit of "
        "size 20 overflow 10 reached, connection timed out, timeout 30.00",
    )
    incidents = json.loads(similar.stdout)["incidents"]
    assert incidents[0]["source_uri"] == "file://incidents/INC-2041.json"


async def test_mcp_server_over_stdio(stack: Stack) -> None:
    assert stack.run("ingest", "examples/corpus").returncode == 0
    params = StdioServerParameters(command=str(BIN / "precedent-mcp"), env=stack.env)
    async with Client(params) as mcp:
        tools = {tool.name for tool in (await mcp.list_tools()).tools}
        assert "find_similar_incidents" in tools
        assert "ingest_document" not in tools  # writes are off by default

        result = await mcp.call_tool(
            "find_similar_incidents",
            {
                "error_text": "ERROR jwt validation failed: ImmatureSignatureError: The token is "
                "not yet valid (iat) for user 42"
            },
        )
        assert not result.is_error
        payload = result.structured_content or json.loads(result.content[0].text)
        assert payload["incidents"][0]["title"].startswith("INC-2133")

        answer = await mcp.call_tool("ask", {"question": "Why did the TLS certificate expire?"})
        body = answer.structured_content or json.loads(answer.content[0].text)
        assert body["grounded"]
