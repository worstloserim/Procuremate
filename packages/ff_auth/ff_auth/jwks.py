"""Identity ke JWKS board se public keys lana aur yaad rakhna."""
import asyncio
import logging
import time
from typing import Any

import httpx
import jwt

log = logging.getLogger("ff.auth")


class UnknownKey(Exception):
    """Token ka kid board pe hai hi nahi: nakli ya bahut purani key."""


class KeysUnavailable(Exception):
    """Identity se keys nahi mili aur yaad bhi purani ho gayi."""


class JwksClient:
    def __init__(
        self,
        url: str,
        *,
        cache_seconds: float = 3600,       # design: 1 ghanta
        min_refresh_seconds: float = 10,   # anjaan kid pe har request Identity ko na maare
        timeout_seconds: float = 3,
        transport: httpx.AsyncBaseTransport | None = None,  # tests ke liye nakli Identity
    ) -> None:
        self._url = url
        self._cache_seconds = cache_seconds
        self._min_refresh = min_refresh_seconds
        self._timeout = timeout_seconds
        self._transport = transport
        self._keys: dict[str, Any] = {}
        self._fetched_at: float | None = None
        self._lock = asyncio.Lock()

    def _age(self) -> float:
        return float("inf") if self._fetched_at is None else time.monotonic() - self._fetched_at

    async def _fetch(self) -> None:
        async with httpx.AsyncClient(timeout=self._timeout, transport=self._transport) as client:
            response = await client.get(self._url)
            response.raise_for_status()
        self._keys = {k["kid"]: jwt.PyJWK(k).key for k in response.json()["keys"]}
        self._fetched_at = time.monotonic()

    async def get_key(self, kid: str) -> Any:
        if kid in self._keys and self._age() < self._cache_seconds:
            return self._keys[kid]
        async with self._lock:
            if self._age() >= self._min_refresh:
                try:
                    await self._fetch()
                except (httpx.HTTPError, KeyError, ValueError) as error:
                    log.warning("jwks_fetch_failed", extra={"error_type": type(error).__name__})
                    if kid in self._keys and self._age() < self._cache_seconds:
                        return self._keys[kid]  # Identity band, par yaad abhi taazi hai
                    raise KeysUnavailable() from error
        if kid in self._keys:
            return self._keys[kid]
        raise UnknownKey()
