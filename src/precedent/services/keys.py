"""API key issuance and authentication.

Keys look like ``pk_<43 url-safe characters>``. Only a SHA-256 hash is stored; the key itself
is shown once at creation. Successful lookups are cached briefly in-process to keep the database
off the hot path; revocation therefore takes effect within ``cache_ttl_s``.
"""

from __future__ import annotations

import hashlib
import secrets
import time
from typing import TYPE_CHECKING

from precedent.domain.errors import AuthenticationError, ValidationError
from precedent.domain.models import CreatedApiKey, Principal, Scope

if TYPE_CHECKING:
    from precedent.domain.ports import ApiKeyRepository, WorkspaceRepository

KEY_PREFIX = "pk_"
MAX_KEY_LENGTH = 256
_CACHE_MAX_ENTRIES = 10_000


def hash_key(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def generate_key() -> str:
    return f"{KEY_PREFIX}{secrets.token_urlsafe(32)}"


class ApiKeyService:
    def __init__(
        self,
        keys: ApiKeyRepository,
        workspaces: WorkspaceRepository,
        *,
        cache_ttl_s: float = 30.0,
    ) -> None:
        self._keys = keys
        self._workspaces = workspaces
        self._cache_ttl_s = cache_ttl_s
        self._cache: dict[str, tuple[float, Principal]] = {}

    async def authenticate(self, secret: str | None) -> Principal:
        if not secret or len(secret) > MAX_KEY_LENGTH:
            raise AuthenticationError("missing or malformed API key")
        digest = hash_key(secret)
        now = time.monotonic()
        cached = self._cache.get(digest)
        if cached is not None and cached[0] > now:
            return cached[1]
        principal = await self._keys.authenticate(digest)
        if principal is None:
            raise AuthenticationError("invalid or revoked API key")
        if len(self._cache) >= _CACHE_MAX_ENTRIES:
            self._cache.clear()
        self._cache[digest] = (now + self._cache_ttl_s, principal)
        return principal

    async def create(
        self, workspace_slug: str, name: str, scopes: frozenset[Scope]
    ) -> CreatedApiKey:
        if not scopes:
            raise ValidationError("at least one scope is required")
        if not name.strip() or len(name) > 100:
            raise ValidationError("name must be 1-100 characters")
        workspace = await self._workspaces.ensure(workspace_slug)
        secret = generate_key()
        return await self._keys.create(
            workspace, name.strip(), scopes, hash_key(secret), secret[:10], secret
        )

    async def bootstrap(self, workspace_slug: str, secret: str) -> bool:
        """Ensures the configured bootstrap admin key exists. Returns True if it was created."""
        digest = hash_key(secret)
        if await self._keys.exists(digest):
            return False
        workspace = await self._workspaces.ensure(workspace_slug)
        await self._keys.create(
            workspace, "bootstrap", frozenset({Scope.ADMIN}), digest, secret[:10], secret
        )
        return True
