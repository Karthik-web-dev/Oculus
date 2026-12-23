"""Durable, leased delivery loop for integration outbox records."""

from __future__ import annotations

import asyncio
import logging
import socket
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

logger = logging.getLogger(__name__)
Deliver = Callable[[Mapping[str, Any]], Awaitable[None]]


class OutboxWorker:
    def __init__(
        self,
        store: Any,
        deliver: Deliver,
        *,
        worker_id: str | None = None,
        poll_interval_s: float = 1.0,
        lease_seconds: int = 60,
        provider: str = "slack",
    ) -> None:
        if poll_interval_s <= 0 or lease_seconds < 3:
            raise ValueError("Outbox worker timing values are invalid")
        self.store = store
        self.deliver = deliver
        self.provider = provider
        self.worker_id = worker_id or f"{socket.gethostname()}-{provider}-{id(self):x}"
        self.poll_interval_s = poll_interval_s
        self.lease_seconds = lease_seconds
        self._stop = asyncio.Event()
        self._task: asyncio.Task[None] | None = None

    def start(self) -> asyncio.Task[None]:
        if self._task is not None and not self._task.done():
            raise RuntimeError("Outbox worker is already running")
        self._stop.clear()
        self._task = asyncio.create_task(self.run_forever(), name=f"oculus-outbox-{self.worker_id}")
        return self._task

    async def run_forever(self) -> None:
        self._task = asyncio.current_task()
        while not self._stop.is_set():
            try:
                job = await asyncio.to_thread(
                    self.store.claim_next_outbox_job, self.worker_id, self.lease_seconds, self.provider,
                )
            except Exception:
                logger.exception("%s outbox worker could not claim a notification", self.provider)
                job = None
            if job is None:
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.poll_interval_s)
                except TimeoutError:
                    pass
                continue
            try:
                await self.deliver(job["payload"])
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # adapter exception carries safe retry metadata  # noqa: BLE001
                permanent = bool(getattr(exc, "permanent", False))
                retry_after = int(getattr(exc, "retry_after_seconds", 0) or 0)
                safe_error = str(getattr(exc, "safe_message", f"{self.provider} delivery failed"))[:500]
                logger.warning("%s outbox delivery failed (%s)", self.provider, type(exc).__name__)
                await asyncio.to_thread(
                    self.store.fail_outbox_job, str(job["id"]), self.worker_id, safe_error,
                    retry_after_seconds=retry_after, permanent=permanent,
                )
            else:
                await asyncio.to_thread(self.store.finish_outbox_job, str(job["id"]), self.worker_id)

    async def close(self) -> None:
        self._stop.set()
        task = self._task
        if task is not None and task is not asyncio.current_task():
            await task
