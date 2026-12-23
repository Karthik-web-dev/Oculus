"""Durable PostgreSQL-backed run queue poller."""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)
ExecuteJob = Callable[[Mapping[str, Any]], Awaitable[None]]


class RunQueueWorker:
    """Claim jobs under a renewable lease and execute them at least once.

    Store methods are synchronous SQL operations, so they run in a worker thread and
    do not block the API event loop. If the process stops mid-job, the job remains
    leased until expiry and can then be reclaimed by another worker.
    """

    def __init__(
        self,
        store: Any,
        execute: ExecuteJob,
        *,
        worker_id: str | None = None,
        poll_interval_s: float = 1.0,
        lease_seconds: int = 60,
    ) -> None:
        if poll_interval_s <= 0:
            raise ValueError("poll_interval_s must be greater than zero")
        if lease_seconds < 3:
            raise ValueError("lease_seconds must be at least three seconds")
        self.store = store
        self.execute = execute
        self.worker_id = worker_id or f"{socket.gethostname()}-{id(self):x}"
        self.poll_interval_s = poll_interval_s
        self.lease_seconds = lease_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> asyncio.Task[None]:
        if self._task is not None and not self._task.done():
            raise RuntimeError("Run queue worker is already running")
        self._stop.clear()
        self._task = asyncio.create_task(self.run_forever(), name=f"oculus-worker-{self.worker_id}")
        return self._task

    async def run_forever(self) -> None:
        self._task = asyncio.current_task()
        await asyncio.to_thread(self.store.recover_expired_jobs)
        while not self._stop.is_set():
            try:
                job = await asyncio.to_thread(
                    self.store.claim_next_job, self.worker_id, self.lease_seconds,
                )
            except Exception:
                logger.exception("Run worker could not claim a job")
                job = None
            if job is None:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval_s)
                except TimeoutError:
                    pass
                continue
            run_id = str(job.get("run_id") or "")
            if not run_id:
                logger.error("Claimed run job has no run_id; job cannot be executed")
                continue
            await self._execute_claimed(run_id, job)

    async def _execute_claimed(self, run_id: str, job: Mapping[str, Any]) -> None:
        heartbeat = asyncio.create_task(self._heartbeat(run_id), name=f"lease-{run_id}")
        try:
            await self.execute(job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            safe_error = f"{type(exc).__name__}: {str(exc)[:1000]}"
            logger.exception("Run job %s failed", run_id)
            await asyncio.to_thread(
                self.store.finish_job, run_id, self.worker_id, "failed", safe_error,
            )
        else:
            await asyncio.to_thread(
                self.store.finish_job, run_id, self.worker_id, "completed", None,
            )
        finally:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass

    async def _heartbeat(self, run_id: str) -> None:
        interval = max(1.0, self.lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            try:
                renewed = await asyncio.to_thread(
                    self.store.heartbeat_job, run_id, self.worker_id, self.lease_seconds,
                )
            except Exception:
                logger.exception("Run worker could not renew lease for %s", run_id)
                continue
            if not renewed:
                logger.warning("Run worker lost lease for %s", run_id)
                return

    async def close(self) -> None:
        self._stop.set()
        task = self._task
        if task is not None and task is not asyncio.current_task():
            await task
