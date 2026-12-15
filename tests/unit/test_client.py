from __future__ import annotations

import httpx
import pytest

from precedent.client import PrecedentAPIError, PrecedentClient

DOC = {
    "source_uri": "test://runbooks/tls",
    "kind": "runbook",
    "title": "TLS rotation",
    "content": "# TLS\n\n## Renewal\n\nRun cmctl renew to renew the edge certificate.",
    "services": ["edge-proxy"],
}


async def test_round_trip(client: PrecedentClient) -> None:
    assert (await client.health())["status"] == "ok"
    submitted = await client.submit_document(DOC)
    job = await client.wait_for_job(submitted["job"]["id"], poll_s=0.01)
    assert job["status"] == "succeeded"

    page = await client.list_documents(kind="runbook")
    assert page["total"] == 1
    document = await client.get_document(submitted["document"]["id"])
    assert document["content"] == DOC["content"]

    search = await client.search(query="renew certificate", kinds=["runbook"], limit=3)
    assert search["hits"][0]["chunk"]["title"] == "TLS rotation"
    answer = await client.answer(
        question="How do I renew the certificate?", services=["edge-proxy"]
    )
    assert answer["grounded"]
    similar = await client.similar_incidents(error_text="ERROR certificate expired", limit=3)
    assert similar["incidents"] == []
    assert (await client.usage(days=1))["days"] == 1


async def test_errors_carry_problem_details(client: PrecedentClient) -> None:
    with pytest.raises(PrecedentAPIError) as raised:
        await client.get_document("00000000-0000-0000-0000-000000000000")
    assert raised.value.status == 404
    assert raised.value.title == "Not found"
    assert raised.value.request_id
    assert "404" in str(raised.value)


async def test_non_json_errors_and_auth_header() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(502, text="bad gateway")

    async with PrecedentClient(
        "http://x", "pk_secret", transport=httpx.MockTransport(handler)
    ) as client:
        with pytest.raises(PrecedentAPIError) as raised:
            await client.health()
    assert raised.value.status == 502
    assert raised.value.detail == "bad gateway"
    assert seen[0].headers["Authorization"] == "Bearer pk_secret"
    assert seen[0].headers["User-Agent"].startswith("precedent-client/")


async def test_wait_for_job_times_out() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": "running"})

    async with PrecedentClient("http://x", None, transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(TimeoutError):
            await client.wait_for_job("j", timeout_s=0.05, poll_s=0.01)
