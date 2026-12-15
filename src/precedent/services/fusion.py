"""Reciprocal Rank Fusion (Cormack, Clarke & Büttcher, SIGIR 2009).

RRF combines ranked lists without calibrating their scores against each other: a document's
fused score is the sum over channels of ``weight / (k + rank)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence
    from uuid import UUID

    from precedent.domain.models import ChannelHit


@dataclass(slots=True)
class FusedCandidate:
    chunk_id: UUID
    score: float = 0.0
    ranks: dict[str, int] = field(default_factory=dict)
    raw_scores: dict[str, float] = field(default_factory=dict)


def reciprocal_rank_fusion(
    channels: Mapping[str, Sequence[ChannelHit]],
    *,
    k: int = 60,
    weights: Mapping[str, float] | None = None,
) -> list[FusedCandidate]:
    """Fuses ranked channel results. Ties are broken by best individual rank, then chunk ID."""
    if k < 1:
        raise ValueError("k must be at least 1")
    fused: dict[UUID, FusedCandidate] = {}
    for channel, hits in channels.items():
        weight = 1.0 if weights is None else weights.get(channel, 1.0)
        seen: set[UUID] = set()
        rank = 0
        for hit in hits:
            if hit.chunk_id in seen:  # a channel may not vote twice for the same chunk
                continue
            seen.add(hit.chunk_id)
            rank += 1
            candidate = fused.setdefault(hit.chunk_id, FusedCandidate(hit.chunk_id))
            candidate.score += weight / (k + rank)
            candidate.ranks[channel] = rank
            candidate.raw_scores[channel] = hit.score
    return sorted(
        fused.values(),
        key=lambda c: (-c.score, min(c.ranks.values()), str(c.chunk_id)),
    )
