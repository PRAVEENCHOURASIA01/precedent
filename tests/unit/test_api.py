"""The REST API over an in-memory container."""

from __future__ import annotations

import uuid

import httpx
import pytest

from precedent.api.app import create_app
from tests.fakes import fake_container, test_settings

DOC = {
    "source_uri": "test://runbooks/pool",
    "kind": "runbook",
    "title": "Pool exhaustion",
    "content": "# Pool\n\n## Mitigation\n\nRaise default_pool_size in pgbouncer and reload it.\n\n"
    "ERROR QueuePool limit of size 20 overflow 10 reached, connection timed out",
    "services": ["Payments-Gateway"],
    "severity": "SEV2",
    "occurred_at": "2024-03-12T14:00:00Z",
    "attributes": {"owner": "payments"},
}


async def ingest(api: httpx.AsyncClient, container, document: dict | None = None) -> dict:
    response = await api.post("/v1/documents", json=document or DOC)
    assert response.status_code == 202, response.text
    await container.queue.drain()
    return response.json()


class TestHealth:
    async def test_liveness_and_readiness(self, api: httpx.AsyncClient) -> None:
        assert (await api.get("/healthz")).json()["status"] == "ok"
        ready = await api.get("/readyz")
        assert ready.status_code == 200
        assert ready.json()["checks"] == {"memory": "ok"}

    async def test_readiness_reports_failures(self, api: httpx.AsyncClient, container) -> None:
        async def broken() -> None:
            raise ConnectionError

        container.probes["database"] = broken
        response = await api.get("/readyz")
        assert response.status_code == 503
        assert response.json()["checks"]["database"] == "error: ConnectionError"

    async def test_metrics_and_request_ids(self, api: httpx.AsyncClient) -> None:
        response = await api.get("/healthz", headers={"X-Request-ID": "abc-123"})
        assert response.headers["X-Request-ID"] == "abc-123"
        assert len((await api.get("/healthz")).headers["X-Request-ID"]) >= 16
        metrics = await api.get("/metrics")
        assert "precedent_http_requests_total" in metrics.text


class TestAuth:
    async def test_missing_and_invalid_keys(self, api: httpx.AsyncClient) -> None:
        anonymous = await api.get("/v1/documents", headers={"Authorization": ""})
        assert anonymous.status_code == 401
        assert anonymous.headers["content-type"] == "application/problem+json"
        assert anonymous.headers["WWW-Authenticate"].startswith("Bearer")
        invalid = await api.get("/v1/documents", headers={"Authorization": "Bearer pk_nope"})
        assert invalid.status_code == 401
        assert invalid.json()["type"] == "urn:precedent:problem:unauthenticated"

    async def test_x_api_key_header(self, api: httpx.AsyncClient, keys) -> None:
        response = await api.get(
            "/v1/documents", headers={"Authorization": "", "X-API-Key": keys.reader}
        )
        assert response.status_code == 200

    async def test_scopes(self, api: httpx.AsyncClient, keys) -> None:
        reader = {"Authorization": f"Bearer {keys.reader}"}
        writer = {"Authorization": f"Bearer {keys.writer}"}
        assert (await api.post("/v1/documents", json=DOC, headers=reader)).status_code == 403
        assert (await api.post("/v1/documents", json=DOC, headers=writer)).status_code == 202
        denied = await api.post("/v1/api-keys", json={"name": "x"}, headers=writer)
        assert denied.status_code == 403
        assert denied.json()["title"] == "Forbidden"


class TestDocuments:
    async def test_ingest_lifecycle(self, api: httpx.AsyncClient, container) -> None:
        body = await ingest(api, container)
        document, job = body["document"], body["job"]
        assert document["services"] == ["payments-gateway"]  # labels are normalised
        assert document["status"] == "pending"
        assert job["status"] == "queued"

        finished = (await api.get(f"/v1/jobs/{job['id']}")).json()
        assert finished["status"] == "succeeded"
        assert finished["attempts"] == 1

        fetched = (await api.get(f"/v1/documents/{document['id']}")).json()
        assert fetched["status"] == "indexed"
        assert fetched["chunk_count"] >= 1
        assert fetched["content"] is None
        with_content = await api.get(
            f"/v1/documents/{document['id']}", params={"include_content": "true"}
        )
        assert with_content.json()["content"] == DOC["content"]

        again = await api.post("/v1/documents", json=DOC)
        assert again.status_code == 200
        assert again.json()["unchanged"] is True

    async def test_list_and_delete(self, api: httpx.AsyncClient, container) -> None:
        await ingest(api, container)
        await ingest(api, container, {**DOC, "source_uri": "test://2", "kind": "incident"})
        page = (await api.get("/v1/documents", params={"limit": 1})).json()
        assert page["total"] == 2
        assert len(page["items"]) == 1
        incidents = (await api.get("/v1/documents", params={"kind": "incident"})).json()
        assert [d["source_uri"] for d in incidents["items"]] == ["test://2"]

        doc_id = incidents["items"][0]["id"]
        assert (await api.delete(f"/v1/documents/{doc_id}")).status_code == 204
        assert (await api.delete(f"/v1/documents/{doc_id}")).status_code == 404
        missing = await api.get(f"/v1/documents/{doc_id}")
        assert missing.status_code == 404
        assert missing.json()["status"] == 404
        assert (await api.get(f"/v1/jobs/{uuid.uuid4()}")).status_code == 404

    @pytest.mark.parametrize(
        "change",
        [
            {"kind": "spreadsheet"},
            {"title": ""},
            {"occurred_at": "2024-03-12T14:00:00"},  # naive datetimes are ambiguous
            {"services": ["has space"]},
            {"content": ""},
        ],
    )
    async def test_validation_errors(self, api: httpx.AsyncClient, change: dict) -> None:
        response = await api.post("/v1/documents", json={**DOC, **change})
        assert response.status_code == 422
        problem = response.json()
        assert problem["type"] == "urn:precedent:problem:validation_error"
        assert problem["errors"]

    async def test_domain_validation_errors(self, api: httpx.AsyncClient) -> None:
        response = await api.post("/v1/documents", json={**DOC, "content": "   "})
        assert response.status_code == 422
        assert "content must not be empty" in response.json()["detail"]


class TestRetrieval:
    async def test_search_answer_and_similar(self, api: httpx.AsyncClient, container) -> None:
        await ingest(api, container)
        await ingest(
            api,
            container,
            {
                **DOC,
                "source_uri": "test://incidents/1",
                "kind": "incident",
                "title": "INC-1",
                "content": "ERROR QueuePool limit of size 20 overflow 10 reached, connection "
                "timed out\n\nResolved by rolling back.",
            },
        )
        search = await api.post(
            "/v1/search", json={"query": "pgbouncer pool size", "kinds": ["runbook"], "limit": 3}
        )
        assert search.status_code == 200
        hits = search.json()["hits"]
        assert hits
        assert all(h["chunk"]["kind"] == "runbook" for h in hits)
        assert search.json()["reranker"] == "bm25"

        answer = (
            await api.post("/v1/answers", json={"question": "How do I resize the pool?"})
        ).json()
        assert answer["grounded"] is True
        assert answer["citations"][0]["source_uri"] == "test://runbooks/pool"
        assert answer["model"] == "offline-extractive"

        similar = await api.post(
            "/v1/incidents/similar",
            json={
                "error_text": "ERROR QueuePool limit of size 5 overflow 0 reached, connection "
                "timed out"
            },
        )
        incidents = similar.json()["incidents"]
        assert incidents[0]["source_uri"] == "test://incidents/1"
        assert incidents[0]["matched_signatures"]

    async def test_search_requires_input(self, api: httpx.AsyncClient) -> None:
        response = await api.post("/v1/search", json={"query": " "})
        assert response.status_code == 422


class TestAdmin:
    async def test_create_key_in_own_workspace(self, api: httpx.AsyncClient) -> None:
        response = await api.post("/v1/api-keys", json={"name": "ci", "scopes": ["read"]})
        assert response.status_code == 201
        created = response.json()
        assert created["workspace"] == "unit"
        assert created["key"].startswith("pk_")
        listed = await api.get(
            "/v1/documents", headers={"Authorization": f"Bearer {created['key']}"}
        )
        assert listed.status_code == 200

    async def test_usage(self, api: httpx.AsyncClient) -> None:
        response = await api.get("/v1/usage", params={"days": 7})
        assert response.status_code == 200
        assert response.json()["days"] == 7


async def test_rate_limiting() -> None:
    settings = test_settings(rate_limit_per_minute=2)
    container, _ = fake_container(settings)
    created = await container.api_keys.create(
        "w", "k", frozenset({__import__("precedent").domain.models.Scope.READ})
    )
    app = create_app(settings, container=container)
    app.state.container = container
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test",
        headers={"Authorization": f"Bearer {created.secret}"},
    ) as client:
        first = await client.get("/v1/documents")
        assert first.headers["X-RateLimit-Limit"] == "2"
        assert first.headers["X-RateLimit-Remaining"] == "1"
        await client.get("/v1/documents")
        limited = await client.get("/v1/documents")
        assert limited.status_code == 429
        assert int(limited.headers["Retry-After"]) >= 1


async def test_request_body_limit() -> None:
    settings = test_settings(max_request_bytes=2_000)
    container, _ = fake_container(settings)
    app = create_app(settings, container=container)
    app.state.container = container
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
        response = await c.post("/v1/documents", content=b"x" * 5_000)
        assert response.status_code == 413
        assert response.json()["type"] == "urn:precedent:problem:payload_too_large"


async def test_openapi_and_docs_toggle() -> None:
    container, _ = fake_container()
    app = create_app(test_settings(), container=container)
    paths = app.openapi()["paths"]
    assert {"/v1/documents", "/v1/search", "/v1/answers", "/v1/incidents/similar"} <= set(paths)
    hidden = create_app(test_settings(expose_docs=False), container=container)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=hidden), base_url="http://t"
    ) as c:
        assert (await c.get("/openapi.json")).status_code == 404


async def test_lifespan_builds_and_closes_the_container(monkeypatch: pytest.MonkeyPatch) -> None:
    import precedent.api.app as app_module  # noqa: PLC0415

    container, _ = fake_container()
    closed = []

    async def build(_settings):
        return container

    async def close() -> None:
        closed.append(True)

    container.closers.append(close)
    monkeypatch.setattr(app_module, "build_container", build)
    app = create_app(test_settings())
    async with app.router.lifespan_context(app):
        assert app.state.container is container
    assert closed == [True]
