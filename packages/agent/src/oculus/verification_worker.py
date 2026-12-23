"""PostgreSQL-leased worker for external issue fix-verification requests."""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)
ExecuteVerification = Callable[[Mapping[str, Any]], Awaitable[None]]


class VerificationQueueWorker:
    def __init__(
        self, store: Any, execute: ExecuteVerification, *, worker_id: str | None = None,
        poll_interval_s: float = 1.0, lease_seconds: int = 180,
    ) -> None:
        if poll_interval_s <= 0 or lease_seconds < 10:
            raise ValueError("Verification worker timing values are invalid")
        self.store = store
        self.execute = execute
        self.worker_id = worker_id or f"{socket.gethostname()}-verification-{id(self):x}"
        self.poll_interval_s = poll_interval_s
        self.lease_seconds = lease_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> asyncio.Task[None]:
        if self._task is not None and not self._task.done():
            raise RuntimeError("Verification worker is already running")
        self._stop.clear()
        self._task = asyncio.create_task(self.run_forever(), name=f"oculus-verification-{self.worker_id}")
        return self._task

    async def run_forever(self) -> None:
        self._task = asyncio.current_task()
        while not self._stop.is_set():
            try:
                job = await asyncio.to_thread(self.store.claim_next_verification_job, self.worker_id,
                                              self.lease_seconds)
            except Exception:
                logger.exception("Verification worker could not claim a job")
                job = None
            if job is None:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval_s)
                except TimeoutError:
                    pass
                continue
            await self._execute_claimed(job)

    async def _execute_claimed(self, job: Mapping[str, Any]) -> None:
        job_id = str(job["id"])
        heartbeat = asyncio.create_task(self._heartbeat(job_id), name=f"verification-lease-{job_id}")
        try:
            await self.execute(job)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("External fix verification failed")
            await asyncio.to_thread(
                self.store.finish_verification_job, job_id, self.worker_id,
                error=f"{type(exc).__name__}: {str(exc)[:400]}",
            )
        else:
            await asyncio.to_thread(self.store.finish_verification_job, job_id, self.worker_id)
        finally:
            heartbeat.cancel()
            try:
                await heartbeat
            except asyncio.CancelledError:
                pass

    async def _heartbeat(self, job_id: str) -> None:
        interval = max(3.0, self.lease_seconds / 3)
        while True:
            await asyncio.sleep(interval)
            try:
                renewed = await asyncio.to_thread(
                    self.store.heartbeat_verification_job, job_id, self.worker_id, self.lease_seconds,
                )
            except Exception:
                logger.exception("Verification worker could not renew a job lease")
                continue
            if not renewed:
                return

    async def close(self) -> None:
        self._stop.set()
        task = self._task
        if task is not None and task is not asyncio.current_task():
            await task
