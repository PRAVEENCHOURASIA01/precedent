from __future__ import annotations

import uuid

import pytest

from precedent.domain.models import ChannelHit
from precedent.services.fusion import reciprocal_rank_fusion

A, B, C = (uuid.UUID(int=i) for i in (1, 2, 3))


def hits(*ids: uuid.UUID) -> list[ChannelHit]:
    return [ChannelHit(chunk_id=i, score=1.0) for i in ids]


def test_documents_found_by_several_channels_win() -> None:
    fused = reciprocal_rank_fusion({"dense": hits(A, B), "lexical": hits(B, C)}, k=60)
    assert [c.chunk_id for c in fused] == [B, A, C]
    assert fused[0].ranks == {"dense": 2, "lexical": 1}
    assert fused[0].score == pytest.approx(1 / 62 + 1 / 61)


def test_weights_change_the_order() -> None:
    channels = {"dense": hits(A), "signature": hits(B)}
    assert reciprocal_rank_fusion(channels, weights={"signature": 2.0})[0].chunk_id == B
    assert reciprocal_rank_fusion(channels, weights={"dense": 2.0})[0].chunk_id == A


def test_duplicates_within_a_channel_vote_once() -> None:
    fused = reciprocal_rank_fusion({"dense": hits(A, A, B)})
    assert [c.ranks["dense"] for c in fused] == [1, 2]


def test_ties_are_deterministic() -> None:
    fused = reciprocal_rank_fusion({"x": hits(B), "y": hits(A)})
    assert [c.chunk_id for c in fused] == [A, B]


def test_rejects_invalid_k() -> None:
    with pytest.raises(ValueError, match="k must"):
        reciprocal_rank_fusion({}, k=0)
