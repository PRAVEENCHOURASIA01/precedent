"""Application settings, loaded from ``PRECEDENT_*`` environment variables (and ``.env``).

Settings are validated once at start-up; an invalid production configuration fails fast with a
readable error instead of misbehaving at request time.
"""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Literal, Self

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

Environment = Literal["development", "test", "production"]
LLMProvider = Literal["openai", "offline"]
RerankerName = Literal["bm25", "llm", "none"]

_EXAMPLE_KEY_PREFIX = "pk_dev_"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="PRECEDENT_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # ----------------------------------------------------------------- runtime
    env: Environment = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    log_json: bool = True
    service_name: str = "precedent"

    # ----------------------------------------------------------------- storage
    database_url: str = "postgresql+asyncpg://precedent:precedent@localhost:5432/precedent"
    database_pool_size: int = Field(default=10, ge=1, le=200)
    database_max_overflow: int = Field(default=10, ge=0, le=200)
    database_statement_timeout_ms: int = Field(default=15_000, ge=100)
    redis_url: str | None = "redis://localhost:6379/0"

    # ----------------------------------------------------------------- providers
    llm_provider: LLMProvider = "offline"
    allow_offline_in_production: bool = False
    openai_api_key: SecretStr | None = None
    openai_base_url: str | None = None
    openai_chat_model: str = "gpt-5-mini"
    openai_embedding_model: str = "text-embedding-3-small"
    openai_timeout_s: float = Field(default=30.0, gt=0)
    openai_max_retries: int = Field(default=3, ge=0, le=10)
    openai_max_completion_tokens: int = Field(default=900, ge=64)
    openai_temperature: float | None = Field(default=None, ge=0, le=2)
    """Leave unset for reasoning models, which only accept the default temperature."""
    embedding_batch_size: int = Field(default=128, ge=1, le=2048)
    model_prices_json: str = "{}"
    """JSON map of model -> [usd_per_1m_prompt_tokens, usd_per_1m_completion_tokens]."""

    # ----------------------------------------------------------------- ingestion
    chunk_max_tokens: int = Field(default=350, ge=32, le=4000)
    chunk_overlap_tokens: int = Field(default=40, ge=0, le=1000)
    max_document_bytes: int = Field(default=2_000_000, ge=1_000)
    max_signatures_per_chunk: int = Field(default=16, ge=0, le=256)
    worker_max_tries: int = Field(default=5, ge=1, le=20)
    worker_concurrency: int = Field(default=8, ge=1, le=256)
    worker_job_timeout_s: int = Field(default=600, ge=10)
    worker_metrics_port: int | None = 9100

    # ----------------------------------------------------------------- retrieval
    reranker: RerankerName = "bm25"
    candidate_pool: int = Field(default=40, ge=5, le=500)
    rrf_k: int = Field(default=60, ge=1)
    rrf_weight_dense: float = Field(default=1.0, ge=0)
    rrf_weight_lexical: float = Field(default=1.0, ge=0)
    rrf_weight_signature: float = Field(default=1.5, ge=0)
    bm25_blend: float = Field(default=0.35, ge=0, le=1)
    hnsw_ef_search: int = Field(default=100, ge=10, le=1000)
    default_search_limit: int = Field(default=8, ge=1, le=50)
    context_token_budget: int = Field(default=3_000, ge=200)

    # ----------------------------------------------------------------- caching
    embedding_cache_ttl_s: int = Field(default=30 * 24 * 3600, ge=0)
    answer_cache_ttl_s: int = Field(default=600, ge=0)

    # ----------------------------------------------------------------- API and security
    api_host: str = "0.0.0.0"  # noqa: S104 - container default; bind address is configurable
    api_port: int = Field(default=8000, ge=1, le=65535)
    api_root_path: str = ""
    cors_origins: list[str] = Field(default_factory=list)
    rate_limit_per_minute: int = Field(default=120, ge=0)
    """Requests per API key per minute; 0 disables rate limiting."""
    max_request_bytes: int = Field(default=4_000_000, ge=1_000)
    bootstrap_workspace: str = "default"
    bootstrap_api_key: SecretStr | None = None
    expose_docs: bool = True

    # ----------------------------------------------------------------- observability
    tracing_enabled: bool = False
    otlp_endpoint: str | None = None
    metrics_enabled: bool = True

    # ----------------------------------------------------------------- MCP
    url: str = "http://localhost:8000"
    """Base URL of the Precedent API, used by the CLI and the MCP server."""
    api_key: SecretStr | None = None
    """API key used by the CLI and the MCP server."""
    mcp_allow_writes: bool = False

    @field_validator("bootstrap_workspace")
    @classmethod
    def _slug(cls, value: str) -> str:
        if not value or not all(c.isalnum() or c in "-_" for c in value) or len(value) > 64:
            raise ValueError("bootstrap_workspace must be 1-64 characters of [A-Za-z0-9_-]")
        return value

    @model_validator(mode="after")
    def _validate(self) -> Self:
        if self.chunk_overlap_tokens >= self.chunk_max_tokens:
            raise ValueError("chunk_overlap_tokens must be smaller than chunk_max_tokens")
        if self.llm_provider == "openai" and self.openai_api_key is None:
            raise ValueError("PRECEDENT_OPENAI_API_KEY is required when llm_provider=openai")
        if self.reranker == "llm" and self.llm_provider != "openai":
            raise ValueError("reranker=llm requires llm_provider=openai")
        try:
            self.model_prices()
        except (ValueError, TypeError) as exc:
            raise ValueError(f"model_prices_json is invalid: {exc}") from exc
        if self.env == "production":
            self._validate_production()
        return self

    def _validate_production(self) -> None:
        if self.llm_provider == "offline" and not self.allow_offline_in_production:
            raise ValueError(
                "llm_provider=offline in production; set "
                "PRECEDENT_ALLOW_OFFLINE_IN_PRODUCTION=true if that is intended"
            )
        key = self.bootstrap_api_key.get_secret_value() if self.bootstrap_api_key else None
        if key is not None and (key.startswith(_EXAMPLE_KEY_PREFIX) or len(key) < 32):
            raise ValueError(
                "bootstrap_api_key looks like the development example; generate a real key "
                "(at least 32 characters, not starting with 'pk_dev_')"
            )
        if "precedent:precedent@" in self.database_url:
            raise ValueError("database_url uses the default development credentials")

    def model_prices(self) -> dict[str, tuple[float, float]]:
        raw = json.loads(self.model_prices_json)
        if not isinstance(raw, dict):
            raise TypeError("expected a JSON object")
        prices: dict[str, tuple[float, float]] = {}
        for model, pair in raw.items():
            if not (isinstance(pair, list) and len(pair) == 2):
                raise ValueError(f"price for {model!r} must be [prompt, completion]")
            prices[str(model)] = (float(pair[0]), float(pair[1]))
        return prices


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings singleton (cleared in tests with ``get_settings.cache_clear()``)."""
    return Settings()
