from __future__ import annotations

from typing import ClassVar

import pytest
from pydantic import ValidationError

from precedent.config import Settings, get_settings
from tests.fakes import test_settings


def test_defaults_are_offline_and_valid() -> None:
    settings = test_settings()
    assert settings.llm_provider == "offline"
    assert settings.model_prices() == {}


def test_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PRECEDENT_CHUNK_MAX_TOKENS", "500")
    monkeypatch.setenv("PRECEDENT_CORS_ORIGINS", '["https://a.example"]')
    settings = get_settings()
    assert settings.chunk_max_tokens == 500
    assert settings.cors_origins == ["https://a.example"]
    assert get_settings() is settings


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"chunk_max_tokens": 100, "chunk_overlap_tokens": 100}, "chunk_overlap_tokens"),
        ({"llm_provider": "openai"}, "OPENAI_API_KEY"),
        ({"reranker": "llm"}, "reranker=llm"),
        ({"model_prices_json": "[1]"}, "model_prices_json"),
        ({"model_prices_json": '{"m": [1]}'}, "model_prices_json"),
        ({"bootstrap_workspace": "has space"}, "bootstrap_workspace"),
    ],
)
def test_invalid_combinations(overrides: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        test_settings(**overrides)


def test_model_prices() -> None:
    settings = test_settings(model_prices_json='{"gpt-5-mini": [0.25, 2.0]}')
    assert settings.model_prices() == {"gpt-5-mini": (0.25, 2.0)}


class TestProduction:
    SAFE: ClassVar[dict[str, object]] = {
        "env": "production",
        "llm_provider": "openai",
        "openai_api_key": "sk-test",
        "database_url": "postgresql+asyncpg://app:secret@db:5432/precedent",
    }

    def test_safe_configuration_is_accepted(self) -> None:
        assert Settings(_env_file=None, **self.SAFE).env == "production"

    def test_offline_needs_explicit_opt_in(self) -> None:
        values = {**self.SAFE, "llm_provider": "offline"}
        with pytest.raises(ValidationError, match="ALLOW_OFFLINE_IN_PRODUCTION"):
            Settings(_env_file=None, **values)
        values["allow_offline_in_production"] = True
        assert Settings(_env_file=None, **values).llm_provider == "offline"

    @pytest.mark.parametrize("key", ["pk_dev_" + "x" * 40, "pk_short"])
    def test_rejects_example_or_weak_bootstrap_keys(self, key: str) -> None:
        with pytest.raises(ValidationError, match="bootstrap_api_key"):
            Settings(_env_file=None, **self.SAFE, bootstrap_api_key=key)

    def test_rejects_default_database_credentials(self) -> None:
        values = {**self.SAFE, "database_url": "postgresql+asyncpg://precedent:precedent@db/x"}
        with pytest.raises(ValidationError, match="default development credentials"):
            Settings(_env_file=None, **values)
