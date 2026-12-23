from __future__ import annotations

import asyncio

import pytest
from oculus.worker import RunQueueWorker


class FakeStore:
    def __init__(self, jobs):
        self.jobs = list(jobs)
        self.claims = []
        self.finished = []
        self.recovered = 0

    def recover_expired_jobs(self):
        self.recovered += 1
        return 0

    def claim_next_job(self, worker_id, lease_seconds):
        self.claims.append((worker_id, lease_seconds))
        return self.jobs.pop(0) if self.jobs else None

    def heartbeat_job(self, run_id, worker_id, lease_seconds):
        return True

    def finish_job(self, run_id, worker_id, status, error=None):
        self.finished.append((run_id, worker_id, status, error))
        return True


@pytest.mark.asyncio
async def test_worker_recovers_then_executes_and_finishes_claimed_job():
    store = FakeStore([{"run_id": "run-1", "payload": {"url": "https://app.test"}}])
    executed = []

    async def execute(job):
        executed.append(job["run_id"])

    worker = RunQueueWorker(store, execute, worker_id="worker-a", poll_interval_s=0.01)
    task = worker.start()
    for _ in range(100):
        if store.finished:
            break
        await asyncio.sleep(0.01)
    await worker.close()
    await task

    assert store.recovered == 1
    assert executed == ["run-1"]
    assert store.finished == [("run-1", "worker-a", "completed", None)]


@pytest.mark.asyncio
async def test_worker_persists_execution_failure_and_continues_polling():
    store = FakeStore([{"run_id": "run-2"}])

    async def execute(_job):
        raise ValueError("bad run")

    worker = RunQueueWorker(store, execute, worker_id="worker-b", poll_interval_s=0.01)
    task = worker.start()
    for _ in range(100):
        if store.finished:
            break
        await asyncio.sleep(0.01)
    await worker.close()
    await task

    assert store.finished == [("run-2", "worker-b", "failed", "ValueError: bad run")]


@pytest.mark.asyncio
async def test_worker_close_stops_idle_polling():
    store = FakeStore([])
    worker = RunQueueWorker(store, lambda _job: asyncio.sleep(0), poll_interval_s=0.01)
    task = worker.start()
    await asyncio.sleep(0.04)
    await worker.close()
    claims_after_close = len(store.claims)
    await asyncio.sleep(0.04)

    assert task.done()
    assert len(store.claims) == claims_after_close


def test_worker_rejects_invalid_timing():
    with pytest.raises(ValueError):
        RunQueueWorker(FakeStore([]), lambda _job: asyncio.sleep(0), poll_interval_s=0)
    with pytest.raises(ValueError):
        RunQueueWorker(FakeStore([]), lambda _job: asyncio.sleep(0), lease_seconds=2)
