"""Optional Redis cache for versioned, derived data (PostgreSQL stays authoritative)."""

from __future__ import annotations

import hashlib
import json
import logging
from collections.abc import Callable, Mapping
from threading import Lock
from typing import Any

from oculus.config import settings

logger = logging.getLogger(__name__)


class RedisCache:
    """Small cache-aside adapter with namespaced keys and fail-open behavior."""

    def __init__(
        self,
        url: str = "",
        *,
        namespace: str = "oculus",
        schema_version: int = 1,
        ttl_seconds: int = 300,
        client: Any | None = None,
    ) -> None:
        self.namespace = namespace.strip() or "oculus"
        self.schema_version = max(1, int(schema_version))
        self.ttl_seconds = max(1, int(ttl_seconds))
        self._client = client
        if self._client is None and url:
            try:
                from redis import Redis

                self._client = Redis.from_url(url, decode_responses=True, socket_timeout=1.0)
            except (ImportError, ValueError) as exc:
                logger.warning("Redis cache disabled: %s", type(exc).__name__)
        self._lock = Lock()
        self.stats = {"hit": 0, "miss": 0, "invalid": 0, "bypass": 0}

    @property
    def enabled(self) -> bool:
        return self._client is not None

    def key(self, kind: str, parts: Mapping[str, Any], *, scope: str | None = None) -> str:
        encoded = json.dumps(parts, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
        digest = hashlib.sha256(encoded).hexdigest()
        safe_kind = "".join(char for char in kind.lower() if char.isalnum() or char in "-_")
        if not safe_kind:
            raise ValueError("cache key kind must contain a letter or number")
        safe_scope = "".join(char for char in (scope or "global") if char.isalnum() or char in "-_.")
        if not safe_scope:
            raise ValueError("cache key scope must contain a letter or number")
        return f"{self.namespace}:v{self.schema_version}:{safe_kind}:{safe_scope}:{digest}"

    def get_json(self, key: str, *, expected: type | tuple[type, ...] = dict) -> Any | None:
        if self._client is None:
            self._bump("bypass")
            return None
        try:
            raw = self._client.get(key)
            if raw is None:
                self._bump("miss")
                return None
            try:
                value = json.loads(raw)
            except (TypeError, json.JSONDecodeError):
                self._bump("invalid")
                self._client.delete(key)
                return None
            if not isinstance(value, expected):
                self._bump("invalid")
                self._client.delete(key)
                return None
            self._bump("hit")
            return value
        except Exception as exc:  # noqa: BLE001 - cache outages must not block QA
            self._bump("bypass")
            logger.debug("Redis cache read bypassed (%s)", type(exc).__name__)
            return None

    def set_json(self, key: str, value: Any, *, ttl_seconds: int | None = None) -> bool:
        if self._client is None:
            self._bump("bypass")
            return False
        try:
            payload = json.dumps(value, separators=(",", ":"), ensure_ascii=True)
            self._client.set(key, payload, ex=max(1, ttl_seconds or self.ttl_seconds))
            return True
        except (TypeError, ValueError):
            self._bump("invalid")
            return False
        except Exception as exc:  # noqa: BLE001 - cache outages must not block QA
            self._bump("bypass")
            logger.debug("Redis cache write bypassed (%s)", type(exc).__name__)
            return False

    def get_or_load_json(
        self, key: str, loader: Callable[[], Any], *, expected: type | tuple[type, ...] = dict,
    ) -> Any:
        cached = self.get_json(key, expected=expected)
        if cached is not None:
            return cached
        value = loader()
        self.set_json(key, value)
        return value

    def delete_prefix(self, prefix: str) -> int:
        if self._client is None:
            return 0
        try:
            keys = list(self._client.scan_iter(match=f"{prefix}*", count=100))
            return int(self._client.delete(*keys)) if keys else 0
        except Exception as exc:  # noqa: BLE001 - invalidation failure is logged and TTL bounds staleness
            self._bump("bypass")
            logger.warning("Redis cache invalidation failed (%s)", type(exc).__name__)
            return 0

    def delete_key(self, key: str) -> bool:
        if self._client is None:
            return False
        try:
            return bool(self._client.delete(key))
        except Exception as exc:  # noqa: BLE001 - invalidation failure is bounded by TTL
            self._bump("bypass")
            logger.debug("Redis cache key invalidation failed (%s)", type(exc).__name__)
            return False

    def delete_application(self, application_id: str) -> int:
        safe_id = "".join(char for char in application_id if char.isalnum() or char in "-_.")
        return sum(self.delete_prefix(f"{self.namespace}:v{self.schema_version}:{kind}:{safe_id}:")
                   for kind in ("surface", "test-plan"))

    def get_test_plan(
        self,
        key: str,
        *,
        application_id: str,
        application_revision: int,
        deployment_id: str | None,
        request_spec_fingerprint: str,
        plan_schema_version: int,
    ) -> dict[str, Any] | None:
        """Read a structurally valid candidate cache entry or discard it safely."""
        value = self.get_json(key, expected=dict)
        if value is None:
            return None
        valid = (
            value.get("application_id") == application_id
            and value.get("application_revision") == application_revision
            and value.get("deployment_id") == deployment_id
            and value.get("request_spec_fingerprint") == request_spec_fingerprint
            and value.get("plan_schema_version") == plan_schema_version
            and value.get("surface_complete") is True
            and value.get("dependencies_complete") is True
            and isinstance(value.get("test_cases"), list)
            and isinstance(value.get("dependency_provenance"), list)
            and isinstance(value.get("surface_fingerprint"), str)
            and isinstance(value.get("spec_fingerprint"), str)
        )
        if not valid:
            try:
                if self._client is not None:
                    self._client.delete(key)
            except Exception as exc:  # noqa: BLE001 - invalidation is best effort
                logger.debug("Invalid test-plan cache entry could not be removed (%s)", type(exc).__name__)
            self._bump("invalid")
            return None
        return value

    def set_test_plan(self, key: str, snapshot: Mapping[str, Any]) -> bool:
        """Store a bounded candidate snapshot as derived Redis data."""
        try:
            payload = json.dumps(snapshot, separators=(",", ":"), ensure_ascii=True)
        except (TypeError, ValueError):
            self._bump("invalid")
            return False
        if len(payload.encode("utf-8")) > 1_000_000:
            self._bump("invalid")
            return False
        return self.set_json(key, snapshot)

    def _bump(self, name: str) -> None:
        with self._lock:
            self.stats[name] += 1

    def close(self) -> None:
        if self._client is None:
            return
        try:
            self._client.close()
        except Exception as exc:  # noqa: BLE001 - shutdown should not be blocked by optional cache
            logger.debug("Redis cache close failed (%s)", type(exc).__name__)


cache = RedisCache(
    settings.redis_url,
    namespace=settings.cache_namespace,
    schema_version=settings.cache_schema_version,
    ttl_seconds=settings.cache_ttl_seconds,
)
