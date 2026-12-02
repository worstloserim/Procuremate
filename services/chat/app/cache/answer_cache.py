"""Answer cache (design: read-through, shared per role group, 2000 answers, 7 days unused).

Behind one interface: RedisAnswerCache (Memurai on Windows) or NoopCache.
A cache problem is never an error for the user: it is treated as a miss.
"""
import hashlib
import json
import logging
import re
import time
from typing import Protocol

import redis.asyncio as redis

log = logging.getLogger("chat.cache")


def normalize(question: str) -> str:
    """Same question, same key: lower case, single spaces, no trailing punctuation."""
    text = re.sub(r"\s+", " ", question.strip().lower())
    return text.rstrip(" ?.!")


def cache_key(scope_hash: str, prompt_version: str, question: str, *, language: str) -> str:
    """Owner decision 2 Dec: the reply language is part of the key, so a Hinglish answer is never served to an
    English question (and the other way round)."""
    return hashlib.sha256(f"{scope_hash}|{prompt_version}|{language}|{normalize(question)}".encode()).hexdigest()


class AnswerCache(Protocol):
    async def get(self, scope: str, key: str) -> dict | None: ...
    async def store(self, scope: str, key: str, value: dict) -> None: ...
    async def delete(self, scope: str, key: str) -> None: ...


class NoopCache:
    async def get(self, scope: str, key: str) -> dict | None:
        return None

    async def store(self, scope: str, key: str, value: dict) -> None:
        return None

    async def delete(self, scope: str, key: str) -> None:
        return None


class RedisAnswerCache:
    """ans:{key} holds the answer; ans:lru:{scope} is a sorted set of keys by last use."""

    def __init__(self, url: str, *, max_entries: int, idle_days: int) -> None:
        self._redis = redis.from_url(url, socket_timeout=1.0, socket_connect_timeout=1.0)
        self._max = max_entries
        self._idle = idle_days * 24 * 3600

    async def get(self, scope: str, key: str) -> dict | None:
        try:
            raw = await self._redis.get(f"ans:{key}")
            if raw is None:
                return None
            pipe = self._redis.pipeline()
            pipe.expire(f"ans:{key}", self._idle)                   # used again: 7 days start again
            pipe.zadd(f"ans:lru:{scope}", {key: time.time()})
            await pipe.execute()
            return json.loads(raw)
        except Exception as error:
            log.warning("cache_get_failed", extra={"error_type": type(error).__name__})
            return None

    async def store(self, scope: str, key: str, value: dict) -> None:
        lru = f"ans:lru:{scope}"
        now = time.time()
        try:
            pipe = self._redis.pipeline()
            pipe.set(f"ans:{key}", json.dumps(value), ex=self._idle)
            pipe.zadd(lru, {key: now})
            pipe.zremrangebyscore(lru, 0, now - self._idle)          # forget keys that already expired
            await pipe.execute()
            extra = await self._redis.zcard(lru) - self._max
            if extra > 0:                                            # group full: drop least recently used
                oldest = await self._redis.zrange(lru, 0, extra - 1)
                if oldest:
                    names = [o.decode() if isinstance(o, bytes) else o for o in oldest]
                    await self._redis.delete(*[f"ans:{n}" for n in names])
                    await self._redis.zrem(lru, *names)
        except Exception as error:
            log.warning("cache_store_failed", extra={"error_type": type(error).__name__})

    async def delete(self, scope: str, key: str) -> None:
        try:
            await self._redis.delete(f"ans:{key}")
            await self._redis.zrem(f"ans:lru:{scope}", key)
        except Exception as error:
            log.warning("cache_delete_failed", extra={"error_type": type(error).__name__})

    async def ping(self) -> None:
        await self._redis.ping()
