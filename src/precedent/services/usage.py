"""Token usage reporting with optional cost estimates."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Mapping
    from uuid import UUID

    from precedent.domain.models import UsageSummary
    from precedent.domain.ports import UsageRepository


class UsageService:
    def __init__(self, usage: UsageRepository, prices: Mapping[str, tuple[float, float]]) -> None:
        self._usage = usage
        self._prices = prices

    async def summary(self, workspace_id: UUID, *, days: int) -> list[UsageSummary]:
        since = datetime.now(UTC) - timedelta(days=days)
        rows = await self._usage.summary(workspace_id, since)
        return [replace(row, estimated_cost_usd=self._cost(row)) for row in rows]

    def _cost(self, row: UsageSummary) -> float | None:
        price = self._prices.get(row.model)
        if price is None:
            return None
        prompt_per_m, completion_per_m = price
        return round(
            row.prompt_tokens / 1e6 * prompt_per_m + row.completion_tokens / 1e6 * completion_per_m,
            6,
        )
