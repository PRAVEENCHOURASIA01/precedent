"""The MCP server, driven by the official MCP client over an in-process transport."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

import pytest
from mcp import Client

from precedent.mcp.server import build_server
from tests.fakes import test_settings

if TYPE_CHECKING:
    from precedent.client import PrecedentClient

INCIDENT = {
    "source_uri": "test://incidents/INC-9",
    "kind": "incident",
    "title": "INC-9: login failures",
    "content": "# INC-9\n\n## Errors\n\n2024-12-05T11:21:07Z ERROR jwt validation failed: "
    "ImmatureSignatureError: The token is not yet valid (iat)\n\n## Resolution\n\n"
    "Restarted chronyd on the nodes with clock skew.",
    "services": ["auth-service"],
    "severity": "SEV2",
}


def payload(result: Any) -> dict[str, Any]:
    if result.structured_content is not None:
        return result.structured_content
    return json.loads(result.content[0].text)


@pytest.fixture
async def indexed(client: PrecedentClient) -> dict[str, Any]:
    submitted = await client.submit_document(INCIDENT)
    await client.wait_for_job(submitted["job"]["id"], poll_s=0.01)
    return submitted["document"]


async def test_tools_prompts_and_resources_are_listed(client: PrecedentClient) -> None:
    async with Client(build_server(test_settings(), client=client)) as mcp:
        tools = {t.name: t for t in (await mcp.list_tools()).tools}
        assert set(tools) == {"find_similar_incidents", "ask", "search_knowledge", "get_document"}
        assert all(t.annotations and t.annotations.read_only_hint for t in tools.values())
        assert "error_text" in tools["find_similar_incidents"].input_schema["properties"]
        prompts = (await mcp.list_prompts()).prompts
        assert [p.name for p in prompts] == ["triage_incident"]
        templates = (await mcp.list_resource_templates()).resource_templates
        assert templates[0].uri_template == "precedent://documents/{document_id}"


async def test_tool_calls(client: PrecedentClient, indexed: dict[str, Any]) -> None:
    async with Client(build_server(test_settings(), client=client)) as mcp:
        similar = payload(
            await mcp.call_tool(
                "find_similar_incidents",
                {
                    "error_text": "ERROR jwt validation failed: ImmatureSignatureError: The token "
                    "is not yet valid (iat)"
                },
            )
        )
        assert similar["incidents"][0]["title"] == "INC-9: login failures"

        answer = payload(await mcp.call_tool("ask", {"question": "How was the clock skew fixed?"}))
        assert answer["grounded"]
        assert "chronyd" in answer["answer"]

        search = payload(await mcp.call_tool("search_knowledge", {"query": "chronyd", "limit": 2}))
        assert search["hits"]

        document = payload(await mcp.call_tool("get_document", {"document_id": indexed["id"]}))
        assert document["content"] == INCIDENT["content"]

        resource = await mcp.read_resource(f"precedent://documents/{indexed['id']}")
        assert resource.contents[0].text.startswith("# INC-9: login failures")

        prompt = await mcp.get_prompt(
            "triage_incident", {"error_text": "boom", "service": "auth-service"}
        )
        assert "find_similar_incidents" in prompt.messages[0].content.text


async def test_errors_are_reported_as_tool_errors(client: PrecedentClient) -> None:
    async with Client(build_server(test_settings(), client=client)) as mcp:
        empty = await mcp.call_tool("search_knowledge", {"query": " "})
        assert empty.is_error
        missing = await mcp.call_tool(
            "get_document", {"document_id": "00000000-0000-0000-0000-000000000000"}
        )
        assert missing.is_error
        assert "404" in missing.content[0].text
        assert "[request " in missing.content[0].text  # lets an operator find it in the logs


async def test_writes_are_opt_in(client: PrecedentClient) -> None:
    settings = test_settings(mcp_allow_writes=True)
    async with Client(build_server(settings, client=client)) as mcp:
        tools = {t.name: t for t in (await mcp.list_tools()).tools}
        assert tools["ingest_document"].annotations.read_only_hint is False
        result = payload(
            await mcp.call_tool(
                "ingest_document",
                {k: INCIDENT[k] for k in ("source_uri", "kind", "title", "content", "services")},
            )
        )
        assert result["document"]["source_uri"] == INCIDENT["source_uri"]


async def test_server_builds_its_own_client_from_settings() -> None:
    server = build_server(test_settings(url="http://precedent.test", api_key="pk_x"))
    async with Client(server) as mcp:
        assert (await mcp.list_tools()).tools
