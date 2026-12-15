"""The Postgres adapters honour the same contracts as the in-memory fakes."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from precedent import _core
from precedent.domain.errors import NotFoundError, SupersededError
from precedent.domain.models import (
    EMBEDDING_DIM,
    ChunkDraft,
    DocumentInput,
    DocumentKind,
    DocumentStatus,
    JobStatus,
    Scope,
    SearchFilters,
    TokenUsage,
)
from precedent.services.keys import hash_key
from tests.unit.corpus import DOCUMENTS, POOL_ERROR

DOC = DocumentInput(
    source_uri="test://pg/doc",
    kind=DocumentKind.RUNBOOK,
    title="Pool runbook",
    content="# Pool\n\nRaise default_pool_size in pgbouncer.",
    services=("payments-gateway",),
    tags=("database",),
    severity="SEV2",
    occurred_at=datetime(2024, 3, 12, 14, tzinfo=UTC),
    attributes={"owner": "payments"},
)


def draft(ordinal: int, text: str, signatures: tuple[str, ...] = ()) -> ChunkDraft:
    return ChunkDraft(
        ordinal=ordinal,
        text=text,
        heading_path=("Pool",),
        start_line=1,
        end_line=2,
        token_estimate=_core.estimate_tokens(text),
        signatures=signatures,
        flagged=False,
    )


def vector(text: str) -> list[float]:
    return _core.hash_embed([text], EMBEDDING_DIM)[0]


class TestDocuments:
    async def test_upsert_is_idempotent_per_content(self, pg, workspace) -> None:
        first, changed = await pg.documents.upsert(workspace, DOC, DOC.content_hash())
        assert changed
        assert first.attributes == {"owner": "payments"}
        assert first.occurred_at == DOC.occurred_at
        same, changed = await pg.documents.upsert(workspace, DOC, DOC.content_hash())
        assert not changed
        assert same.id == first.id
        edited = replace(DOC, content=DOC.content + " Then reload.")
        updated, changed = await pg.documents.upsert(workspace, edited, edited.content_hash())
        assert changed
        assert updated.id == first.id
        assert updated.content_hash != first.content_hash

    async def test_replace_chunks_and_status(self, pg, workspace) -> None:
        doc, _ = await pg.documents.upsert(workspace, DOC, DOC.content_hash())
        texts = ["Raise default_pool_size in pgbouncer.", "Reload pgbouncer."]
        drafts = [draft(i, t) for i, t in enumerate(texts)]
        before = (await pg.workspaces.get(workspace)).corpus_version
        await pg.documents.replace_chunks(
            doc.id, doc.content_hash, drafts, [vector(t) for t in texts]
        )
        indexed = await pg.documents.get(workspace, doc.id)
        assert indexed.status is DocumentStatus.INDEXED
        assert indexed.chunk_count == 2
        assert indexed.indexed_at is not None
        assert (await pg.workspaces.get(workspace)).corpus_version == before + 1

        with pytest.raises(SupersededError):
            await pg.documents.replace_chunks(doc.id, "stale", drafts, [vector("x")] * 2)
        with pytest.raises(NotFoundError):
            await pg.documents.replace_chunks(uuid.uuid4(), "h", [], [])
        with pytest.raises(ValueError, match="same length"):
            await pg.documents.replace_chunks(doc.id, doc.content_hash, drafts, [])

        await pg.documents.mark_failed(doc.id, "boom")
        assert (await pg.documents.get(workspace, doc.id)).status is DocumentStatus.FAILED
        assert await pg.documents.ids_for_reindex(workspace, pending_only=True) == [doc.id]

    async def test_list_get_delete(self, pg, workspace) -> None:
        a, _ = await pg.documents.upsert(workspace, DOC, DOC.content_hash())
        incident = replace(DOC, source_uri="test://pg/inc", kind=DocumentKind.INCIDENT)
        b, _ = await pg.documents.upsert(workspace, incident, incident.content_hash())
        items, total = await pg.documents.list_documents(workspace, kind=None, limit=1, offset=0)
        assert total == 2
        assert [d.id for d in items] == [b.id]  # most recently updated first
        items, total = await pg.documents.list_documents(
            workspace, kind=DocumentKind.RUNBOOK, limit=10, offset=0
        )
        assert [d.id for d in items] == [a.id]
        assert await pg.documents.get_by_id(a.id) is not None
        assert await pg.documents.get(uuid.uuid4(), a.id) is None  # other workspace
        assert await pg.documents.delete(workspace, a.id)
        assert not await pg.documents.delete(workspace, a.id)


class TestSearchIndex:
    async def _index(self, pg, workspace) -> dict[str, uuid.UUID]:
        ids = {}
        for document in DOCUMENTS:
            result = await pg.ingestion.ingest_now(workspace, document)
            ids[document.source_uri] = result.document.id
        return ids

    async def test_channels(self, pg, workspace) -> None:
        ids = await self._index(pg, workspace)
        filters = SearchFilters()
        dense = await pg.index.dense(workspace, vector("pgbouncer pool size"), filters, 3)
        assert len(dense) == 3
        assert dense[0].score >= dense[-1].score

        lexical = await pg.index.lexical(workspace, ["pgbouncer", "pool"], filters, 10)
        records = await pg.index.fetch(workspace, [h.chunk_id for h in lexical])
        assert {r.source_uri for r in records} >= {"test://runbooks/pool"}
        assert await pg.index.lexical(workspace, [], filters, 10) == []

        fingerprint = _core.extract_signatures(POOL_ERROR)[0].fingerprint
        signature = await pg.index.signature(workspace, [fingerprint], filters, 10)
        found = {
            r.document_id for r in await pg.index.fetch(workspace, [h.chunk_id for h in signature])
        }
        assert found == {ids["test://runbooks/pool"], ids["test://incidents/INC-1"]}
        assert await pg.index.signature(workspace, [], filters, 10) == []
        assert await pg.index.fetch(workspace, []) == []

    async def test_filters_and_isolation(self, pg, workspace) -> None:
        await self._index(pg, workspace)
        only_incidents = SearchFilters(kinds=(DocumentKind.INCIDENT,))
        hits = await pg.index.dense(workspace, vector("pool"), only_incidents, 10)
        records = await pg.index.fetch(workspace, [h.chunk_id for h in hits])
        assert {r.document_kind for r in records} == {DocumentKind.INCIDENT}
        by_service = SearchFilters(services=("edge-proxy",))
        hits = await pg.index.lexical(workspace, ["certificate"], by_service, 10)
        assert len(hits) == 1
        other = uuid.uuid4()
        assert await pg.index.dense(other, vector("pool"), SearchFilters(), 10) == []

    async def test_services_end_to_end(self, pg, workspace) -> None:
        await self._index(pg, workspace)
        answer = await pg.answers.ask(workspace, "How do I resize the pgbouncer pool?", limit=5)
        assert answer.grounded
        assert answer.citations[0].source_uri == "test://runbooks/pool"
        assert any("prompt-injection" in w for w in answer.warnings)
        similar = await pg.incidents.similar(
            workspace, f"2025-01-01T00:00:00Z {POOL_ERROR}", limit=3
        )
        assert similar.incidents[0].source_uri == "test://incidents/INC-1"


class TestJobs:
    async def test_lifecycle(self, pg, workspace) -> None:
        doc, _ = await pg.documents.upsert(workspace, DOC, DOC.content_hash())
        job = await pg.jobs.create(workspace, doc.id, doc.content_hash)
        assert job.status is JobStatus.QUEUED
        assert await pg.jobs.active_for_document(doc.id, doc.content_hash) == job
        assert await pg.jobs.active_for_document(doc.id, "other") is None

        started = await pg.jobs.start(job.id)
        assert started.status is JobStatus.RUNNING
        assert started.attempts == 1
        await pg.jobs.requeue(job.id, "retry me")
        assert (await pg.jobs.get(job.id)).status is JobStatus.QUEUED
        assert (await pg.jobs.start(job.id)).attempts == 2

        finished = await pg.jobs.finish(job.id, JobStatus.SUCCEEDED)
        assert finished.finished_at is not None
        # Starting a finished job does not restart it (duplicate delivery).
        assert (await pg.jobs.start(job.id)).status is JobStatus.SUCCEEDED
        assert await pg.jobs.start(uuid.uuid4()) is None
        assert await pg.jobs.get(uuid.uuid4()) is None


class TestKeysAndUsage:
    async def test_api_keys(self, pg) -> None:
        slug = f"keys-{uuid.uuid4().hex[:8]}"
        created = await pg.api_keys.create(slug, "ci", frozenset({Scope.WRITE}))
        principal = await pg.api_keys.authenticate(created.secret)
        assert principal.workspace_slug == slug
        assert principal.scopes == frozenset({Scope.WRITE})
        assert await pg.api_keys.bootstrap(slug, created.secret) is False

        repo = pg.api_keys._keys
        assert await repo.exists(hash_key(created.secret))
        assert await repo.authenticate(hash_key("pk_unknown")) is None
        ws = await pg.workspaces.get_by_slug(slug)
        await pg.workspaces.delete(ws.id)

    async def test_usage_summary(self, pg, workspace) -> None:
        repo = pg.usage._usage
        await repo.record(workspace, "answer", "gpt-5-mini", TokenUsage(100, 10))
        await repo.record(workspace, "answer", "gpt-5-mini", TokenUsage(50, 5))
        rows = await repo.summary(workspace, datetime.now(UTC) - timedelta(hours=1))
        assert len(rows) == 1
        assert (rows[0].requests, rows[0].prompt_tokens, rows[0].completion_tokens) == (2, 150, 15)
        assert await repo.summary(workspace, datetime.now(UTC) + timedelta(hours=1)) == []


async def test_workspace_delete_cascades(pg) -> None:
    ws = await pg.workspaces.ensure(f"cascade-{uuid.uuid4().hex[:8]}")
    assert (await pg.workspaces.ensure(ws.slug)).id == ws.id
    result = await pg.ingestion.ingest_now(ws.id, DOC)
    await pg.workspaces.delete(ws.id)
    assert await pg.workspaces.get(ws.id) is None
    assert await pg.documents.get_by_id(result.document.id) is None


async def test_readiness(pg) -> None:
    assert await pg.check_readiness() == {"database": "ok"}
