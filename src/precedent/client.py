"""Typed async client for the Precedent REST API (used by the MCP server and the CLI)."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Sequence
from typing import Any, Self

import httpx

from precedent import __version__

JSON = dict[str, Any]

DEFAULT_TIMEOUT_S = 60.0


class PrecedentAPIError(Exception):
    def __init__(self, status: int, title: str, detail: str, request_id: str | None = None) -> None:
        super().__init__(f"{status} {title}: {detail}")
        self.status = status
        self.title = title
        self.detail = detail
        self.request_id = request_id


class PrecedentClient:
    def __init__(
        self,
        base_url: str,
        api_key: str | None,
        *,
        timeout_s: float = DEFAULT_TIMEOUT_S,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        headers = {"User-Agent": f"precedent-client/{__version__}"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        self._http = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout_s, transport=transport
        )

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: JSON | None = None,
        params: dict[str, str | int] | None = None,
    ) -> JSON:
        response = await self._http.request(method, path, json=json, params=params)
        if response.status_code >= 400:
            try:
                body = response.json()
            except ValueError:
                body = {}
            raise PrecedentAPIError(
                response.status_code,
                str(body.get("title", response.reason_phrase)),
                str(body.get("detail", response.text[:500])),
                body.get("request_id"),
            )
        if response.status_code == 204:
            return {}
        result: JSON = response.json()
        return result

    # ------------------------------------------------------------------ endpoints

    async def health(self) -> JSON:
        return await self._request("GET", "/healthz")

    async def submit_document(self, document: JSON) -> JSON:
        return await self._request("POST", "/v1/documents", json=document)

    async def get_job(self, job_id: str) -> JSON:
        return await self._request("GET", f"/v1/jobs/{job_id}")

    async def wait_for_job(
        self, job_id: str, *, timeout_s: float = 300.0, poll_s: float = 0.5
    ) -> JSON:
        deadline = time.monotonic() + timeout_s
        while True:
            job = await self.get_job(job_id)
            if job["status"] in {"succeeded", "failed", "superseded"}:
                return job
            if time.monotonic() > deadline:
                raise TimeoutError(f"job {job_id} did not finish within {timeout_s}s")
            await asyncio.sleep(poll_s)

    async def list_documents(
        self, *, kind: str | None = None, limit: int = 50, offset: int = 0
    ) -> JSON:
        params: dict[str, str | int] = {"limit": limit, "offset": offset}
        if kind:
            params["kind"] = kind
        return await self._request("GET", "/v1/documents", params=params)

    async def get_document(self, document_id: str, *, include_content: bool = True) -> JSON:
        return await self._request(
            "GET",
            f"/v1/documents/{document_id}",
            params={"include_content": str(include_content).lower()},
        )

    async def search(
        self,
        *,
        query: str = "",
        error_text: str | None = None,
        kinds: Sequence[str] | None = None,
        services: Sequence[str] | None = None,
        limit: int = 8,
    ) -> JSON:
        body = _compact(
            {
                "query": query,
                "error_text": error_text,
                "kinds": kinds,
                "services": services,
                "limit": limit,
            }
        )
        return await self._request("POST", "/v1/search", json=body)

    async def answer(
        self,
        *,
        question: str,
        kinds: Sequence[str] | None = None,
        services: Sequence[str] | None = None,
        limit: int | None = None,
        use_cache: bool | None = None,
    ) -> JSON:
        body = _compact(
            {
                "question": question,
                "kinds": kinds,
                "services": services,
                "limit": limit,
                "use_cache": use_cache,
            }
        )
        return await self._request("POST", "/v1/answers", json=body)

    async def similar_incidents(
        self, *, error_text: str, services: Sequence[str] | None = None, limit: int = 5
    ) -> JSON:
        body = _compact({"error_text": error_text, "services": services, "limit": limit})
        return await self._request("POST", "/v1/incidents/similar", json=body)

    async def usage(self, *, days: int = 30) -> JSON:
        return await self._request("GET", "/v1/usage", params={"days": days})


def _compact(body: JSON) -> JSON:
    """Drops unset fields and turns sequences into JSON arrays."""
    return {
        k: list(v) if isinstance(v, Sequence) and not isinstance(v, str) else v
        for k, v in body.items()
        if v is not None
    }
