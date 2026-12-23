from __future__ import annotations

import json

from oculus.cache import RedisCache


class FakeRedis:
    def __init__(self):
        self.values: dict[str, str] = {}
        self.ttls: dict[str, int] = {}
        self.closed = False

    def get(self, key: str):
        return self.values.get(key)

    def set(self, key: str, value: str, ex: int):
        self.values[key] = value
        self.ttls[key] = ex

    def delete(self, *keys: str):
        count = 0
        for key in keys:
            count += key in self.values
            self.values.pop(key, None)
            self.ttls.pop(key, None)
        return count

    def scan_iter(self, match: str, count: int):
        prefix = match.removesuffix("*")
        return iter(key for key in self.values if key.startswith(prefix))

    def close(self):
        self.closed = True


def test_cache_keys_are_namespaced_versioned_and_application_scoped():
    cache = RedisCache(client=FakeRedis(), namespace="qa", schema_version=2)
    shared = {"application_revision": 4, "deployment_id": "build-9"}

    key = cache.key("surface", shared, scope="app-1")

    assert key.startswith("qa:v2:surface:app-1:")
    assert key != cache.key("surface", shared, scope="app-2")
    assert key != RedisCache(client=FakeRedis(), namespace="qa", schema_version=3).key("surface", shared, scope="app-1")


def test_cache_aside_validates_payload_and_sets_expiry():
    client = FakeRedis()
    cache = RedisCache(client=client, ttl_seconds=22)
    key = cache.key("surface", {"r": 1}, scope="app")
    load_count = 0

    def loader():
        nonlocal load_count
        load_count += 1
        return {"route:/": "hash"}

    assert cache.get_or_load_json(key, loader) == {"route:/": "hash"}
    assert cache.get_or_load_json(key, loader) == {"route:/": "hash"}
    assert load_count == 1
    assert client.ttls[key] == 22
    assert cache.stats["hit"] == 1

    client.values[key] = "not-json"
    assert cache.get_json(key) is None
    assert key not in client.values
    assert cache.stats["invalid"] == 1


def test_backend_failure_falls_back_to_authoritative_loader():
    class OfflineRedis(FakeRedis):
        def get(self, _key: str):
            raise ConnectionError("offline")

        def set(self, *_args, **_kwargs):
            raise ConnectionError("offline")

    cache = RedisCache(client=OfflineRedis())
    value = cache.get_or_load_json(cache.key("surface", {}, scope="app"), lambda: {"ok": True})

    assert value == {"ok": True}
    assert cache.stats["bypass"] == 2


def test_application_invalidation_deletes_only_its_cache_entries():
    client = FakeRedis()
    cache = RedisCache(client=client)
    first = cache.key("surface", {"revision": 1}, scope="app-1")
    other = cache.key("surface", {"revision": 1}, scope="app-2")
    cache.set_json(first, {"a": 1})
    cache.set_json(other, {"b": 1})

    assert cache.delete_application("app-1") == 1
    assert json.loads(client.values[other]) == {"b": 1}


def _plan_snapshot(application_id: str, *, revision: int = 2, schema_version: int = 2) -> dict:
    return {
        "application_id": application_id,
        "application_revision": revision,
        "deployment_id": "deployment-1",
        "request_spec_fingerprint": "request-spec",
        "spec_fingerprint": "normalized-spec",
        "surface_fingerprint": "surface",
        "surface_complete": True,
        "dependencies_complete": True,
        "plan_schema_version": schema_version,
        "run_id": "source-run",
        "test_cases": [{"id": "checkout"}],
        "dependency_provenance": [{"test_id": "checkout", "surfaces": ["/checkout"], "complete": True}],
    }


def test_plan_cache_validates_compatibility_and_discards_corrupt_entries():
    client = FakeRedis()
    cache = RedisCache(client=client, ttl_seconds=41)
    key = cache.key("test-plan", {"revision": 2}, scope="app-1")
    snapshot = _plan_snapshot("app-1")

    assert cache.set_test_plan(key, snapshot)
    assert client.ttls[key] == 41
    assert cache.get_test_plan(
        key, application_id="app-1", application_revision=2, deployment_id="deployment-1",
        request_spec_fingerprint="request-spec", plan_schema_version=2,
    ) == snapshot
    assert cache.get_test_plan(
        key, application_id="app-1", application_revision=3, deployment_id="deployment-1",
        request_spec_fingerprint="request-spec", plan_schema_version=2,
    ) is None
    assert key not in client.values
    assert cache.stats["invalid"] == 1


def test_plan_cache_outage_fails_open_and_application_invalidation_is_scoped():
    client = FakeRedis()
    cache = RedisCache(client=client)
    first = cache.key("test-plan", {"revision": 2}, scope="app-1")
    second = cache.key("test-plan", {"revision": 2}, scope="app-2")
    cache.set_test_plan(first, _plan_snapshot("app-1"))
    cache.set_test_plan(second, _plan_snapshot("app-2"))
    assert cache.delete_application("app-1") == 1
    assert second in client.values

    offline = RedisCache(client=type("Offline", (), {
        "get": lambda *_args: (_ for _ in ()).throw(ConnectionError("offline")),
    })())
    assert offline.get_test_plan(
        first, application_id="app-1", application_revision=2, deployment_id="deployment-1",
        request_spec_fingerprint="request-spec", plan_schema_version=2,
    ) is None
    assert offline.stats["bypass"] == 1
