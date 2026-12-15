"""Fixtures shared by every test layer."""

from __future__ import annotations

import os
from typing import TYPE_CHECKING

import pytest

from precedent.config import get_settings

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Tests never read the developer's PRECEDENT_* environment."""
    for name in list(os.environ):
        if name.startswith("PRECEDENT_"):
            monkeypatch.delenv(name)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
