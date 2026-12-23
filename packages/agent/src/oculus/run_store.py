"""Durable application, run and bug metadata with disk-backed evidence references."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import create_engine, event, func, select, update
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.pool import StaticPool

from oculus.persistence import (
    application_deployments,
    applications,
    bug_events,
    bug_occurrences,
    bug_verifications,
    bugs,
    integration_outbox,
    integration_webhook_events,
    jira_issue_mappings,
    metadata,
    run_jobs,
    runs,
    schedules,
    surface_snapshots,
    test_plan_snapshots,
    verification_jobs,
)

_SAFE_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}
_FINGERPRINT_VERSION = 1


class RunStore:
    """Persist searchable platform records and keep large run artifacts on disk.

    SQLite remains the zero-service local/test backend. Set ``OCULUS_DATABASE_URL`` to
    PostgreSQL for deployment. PostgreSQL schema changes are managed by Alembic. Existing
    ``runs.sqlite3`` indexes and completed artifact directories are imported without
    removing or rewriting their evidence.
    """

    def __init__(self, artifact_root: str | Path, database_url: str | None = None):
        self.artifact_root = Path(artifact_root).resolve()
        self.runs_root = self.artifact_root / "runs"
        self.artifact_root.mkdir(parents=True, exist_ok=True)
        configured_url = database_url or os.getenv("OCULUS_DATABASE_URL", "").strip()
        self.slack_enabled = bool(os.getenv("OCULUS_SLACK_WEBHOOK_URL", "").strip())
        self.jira_enabled = all(os.getenv(name, "").strip() for name in (
            "OCULUS_JIRA_BASE_URL", "OCULUS_JIRA_EMAIL", "OCULUS_JIRA_API_TOKEN", "OCULUS_JIRA_PROJECT_KEY",
        ))
        self.jira_project_key = os.getenv("OCULUS_JIRA_PROJECT_KEY", "").strip()
        self.linear_enabled = bool(os.getenv("OCULUS_LINEAR_API_KEY", "").strip()
                                   and os.getenv("OCULUS_LINEAR_TEAM_ID", "").strip())
        if configured_url:
            self.database_url = configured_url
        else:
            self.database_url = f"sqlite+pysqlite:///{(self.artifact_root / 'platform.sqlite3').as_posix()}"
        self.database_path = (
            Path(urlsplit(self.database_url).path.lstrip("/"))
            if self.database_url.startswith("sqlite")
            else None
        )
        connect_args = {"check_same_thread": False, "timeout": 15} if self.database_url.startswith("sqlite") else {}
        engine_options: dict[str, Any] = {"future": True, "connect_args": connect_args}
        if self.database_url in {"sqlite://", "sqlite+pysqlite://"}:
            engine_options["poolclass"] = StaticPool
        self.engine: Engine = create_engine(self.database_url, **engine_options)
        if self.database_url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _enable_sqlite_constraints(dbapi_connection, _connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.execute("PRAGMA journal_mode=WAL")
                cursor.close()

            metadata.create_all(self.engine)
        self._import_legacy_sqlite_index()
        self._index_existing_runs()

    @staticmethod
    def _now() -> datetime:
        return datetime.now(UTC)

    @staticmethod
    def _date_values(row: Mapping[str, Any]) -> dict[str, Any]:
        result = dict(row)
        for key, value in result.items():
            if isinstance(value, datetime):
                result[key] = value.replace(tzinfo=UTC).isoformat() if value.tzinfo is None else value.isoformat()
        return result

    @staticmethod
    def _serialize_spec(value: Any) -> str:
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    @staticmethod
    def _canonical_url(value: str) -> str:
        parsed = urlsplit(str(value))
        path = parsed.path.rstrip("/")
        return urlunsplit((parsed.scheme.lower(), parsed.netloc.lower(), path, "", ""))

    def _import_legacy_sqlite_index(self) -> None:
        legacy_path = self.artifact_root / "runs.sqlite3"
        if not legacy_path.is_file() or legacy_path.resolve() == (self.artifact_root / "platform.sqlite3").resolve():
            return
        try:
            with sqlite3.connect(legacy_path) as legacy:
                legacy.row_factory = sqlite3.Row
                tables = legacy.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='runs'").fetchone()
                if not tables:
                    return
                rows = legacy.execute("SELECT * FROM runs").fetchall()
        except sqlite3.Error:
            return
        for row in rows:
            target = str(row["target_url"] or "")
            if not target:
                continue
            created = _parse_date(row["created_at"]) or self._now()
            updated = _parse_date(row["updated_at"]) or created
            application_id = self.ensure_application_for_target(target, self._serialize_spec(row["spec"] or ""))
            with self.engine.begin() as connection:
                connection.execute(_conflict_safe_insert(connection, runs).values(
                    run_id=row["run_id"], application_id=application_id,
                    target_url=target, spec=row["spec"] or "", mode="legacy",
                    status=row["status"] or "completed", error=row["error"],
                    created_at=created, updated_at=updated,
                ))

    def _index_existing_runs(self) -> None:
        """Index CLI/fixture artifacts while preserving their actual timestamps."""
        if not self.runs_root.is_dir():
            return
        for run_dir in self.runs_root.iterdir():
            state_path = run_dir / "state.json"
            if not run_dir.is_dir() or not _SAFE_RUN_ID.fullmatch(run_dir.name) or not state_path.is_file():
                continue
            try:
                state = json.loads(state_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            target = str(state.get("target_url") or "")
            if not target:
                continue
            spec = self._serialize_spec(state.get("spec", ""))
            created = datetime.fromtimestamp(state_path.stat().st_mtime, UTC)
            events_path = run_dir / "events.ndjson"
            if events_path.is_file():
                try:
                    first_line = events_path.read_text(encoding="utf-8").splitlines()[0]
                    created = _parse_date(json.loads(first_line).get("ts")) or created
                except (OSError, IndexError, json.JSONDecodeError):
                    pass
            application_id = self.ensure_application_for_target(target, spec)
            with self.engine.begin() as connection:
                connection.execute(_conflict_safe_insert(connection, runs).values(
                    run_id=run_dir.name, application_id=application_id,
                    target_url=target, spec=spec, mode="legacy", status="completed",
                    error=None, created_at=created, updated_at=created,
                ))

    def create_application(
        self,
        name: str,
        target_url: str,
        spec: str,
        *,
        environment: str = "staging",
        critical_paths: list[str] | None = None,
        application_id: str | None = None,
    ) -> dict[str, Any]:
        now = self._now()
        application_id = application_id or uuid4().hex
        record = {
            "id": application_id,
            "name": name.strip(),
            "target_url": self._canonical_url(target_url),
            "environment": environment.strip(),
            "spec": spec,
            "critical_paths": list(dict.fromkeys(critical_paths or [])),
            "revision": 1,
            "created_at": now,
            "updated_at": now,
        }
        with self.engine.begin() as connection:
            connection.execute(applications.insert().values(**record))
        return self.get_application(application_id) or record

    def ensure_application_for_target(self, target_url: str, spec: str) -> str:
        canonical = self._canonical_url(target_url)
        with self.engine.begin() as connection:
            row = connection.execute(select(applications).where(
                applications.c.target_url == canonical,
                applications.c.environment == "default",
            ).order_by(applications.c.created_at)).first()
            if row:
                return str(row.id)
            host = urlsplit(canonical).hostname or "Application"
            application_id = uuid4().hex
            now = self._now()
            connection.execute(applications.insert().values(
                id=application_id, name=host, target_url=canonical,
                environment="default", spec=spec, critical_paths=[], revision=1,
                created_at=now, updated_at=now,
            ))
            return application_id

    def update_application(self, application_id: str, changes: Mapping[str, Any]) -> dict[str, Any] | None:
        """Apply a validated application patch and advance its revision on effective change."""
        allowed = {"name", "url", "environment", "spec", "critical_paths"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Unsupported application fields: {', '.join(sorted(unknown))}")
        values: dict[str, Any] = {}
        for key, value in changes.items():
            if value is None and key != "critical_paths":
                continue
            column = "target_url" if key == "url" else key
            if key == "url":
                value = self._canonical_url(str(value))
            elif key == "name" or key == "environment":
                value = str(value).strip()
            elif key == "critical_paths":
                value = list(dict.fromkeys(value or []))
            values[column] = value
        with self.engine.begin() as connection:
            row = connection.execute(
                select(applications).where(applications.c.id == application_id).with_for_update()
            ).mappings().first()
            if row is None:
                return None
            changed = any(row[key] != value for key, value in values.items())
            if changed:
                values.update(revision=int(row["revision"]) + 1, updated_at=self._now())
                connection.execute(applications.update().where(
                    applications.c.id == application_id
                ).values(**values))
        return self.get_application(application_id)

    def record_deployment(
        self,
        application_id: str,
        *,
        deployment_key: str,
        target_url: str,
        environment: str,
        source_revision: str | None = None,
    ) -> dict[str, Any] | None:
        """Insert an immutable deployment, accepting identical retries idempotently."""
        canonical = self._canonical_url(target_url)
        key = deployment_key.strip()
        now = self._now()
        with self.engine.begin() as connection:
            app = connection.execute(select(applications.c.id).where(
                applications.c.id == application_id
            )).first()
            if app is None:
                return None
            existing = connection.execute(select(application_deployments).where(
                application_deployments.c.application_id == application_id,
                application_deployments.c.deployment_key == key,
            ).with_for_update()).mappings().first()
            if existing:
                expected = (canonical, environment.strip(), source_revision)
                actual = (existing["target_url"], existing["environment"], existing["source_revision"])
                if actual != expected:
                    raise ValueError("Deployment key already exists with different deployment data")
                return self._date_values(existing)
            record = {
                "id": uuid4().hex,
                "application_id": application_id,
                "deployment_key": key,
                "target_url": canonical,
                "environment": environment.strip(),
                "source_revision": source_revision,
                "created_at": now,
            }
            connection.execute(application_deployments.insert().values(**record))
        return self.get_deployment(application_id, key)

    def get_deployment(self, application_id: str, deployment_key: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(application_deployments).where(
                application_deployments.c.application_id == application_id,
                application_deployments.c.deployment_key == deployment_key,
            )).mappings().first()
        return self._date_values(row) if row else None

    def list_deployments(self, application_id: str) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(application_deployments).where(
                application_deployments.c.application_id == application_id,
            ).order_by(application_deployments.c.created_at.desc(), application_deployments.c.id.desc())).mappings().all()
        return [self._date_values(row) for row in rows]

    def current_deployment(self, application_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(application_deployments).where(
                application_deployments.c.application_id == application_id,
            ).order_by(application_deployments.c.created_at.desc(), application_deployments.c.id.desc()).limit(1)).mappings().first()
        return self._date_values(row) if row else None

    def get_application(self, application_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(applications).where(applications.c.id == application_id)).mappings().first()
            if row is None:
                return None
            result = self._date_values(row)
            result["url"] = result.pop("target_url")
            deployment = connection.execute(select(application_deployments.c.id).where(
                application_deployments.c.application_id == application_id,
            ).order_by(application_deployments.c.created_at.desc(), application_deployments.c.id.desc()).limit(1)).first()
            result["current_deployment_id"] = deployment.id if deployment else None
            run_stats = connection.execute(select(
                runs.c.created_at,
            ).where(runs.c.application_id == application_id).order_by(runs.c.created_at.desc())).all()
            result["run_count"] = len(run_stats)
            result["last_run_at"] = self._date_values({"last_run_at": run_stats[0].created_at}).get("last_run_at") if run_stats else None
            result["open_bug_count"] = len(connection.execute(select(bugs.c.id).where(
                bugs.c.application_id == application_id,
                bugs.c.status.in_(("OPEN", "REOPENED", "IN_PROGRESS", "PENDING_VERIFICATION")),
            )).all())
            return result

    def list_applications(self, *, limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        with self.engine.connect() as connection:
            total = int(connection.scalar(select(func.count()).select_from(applications)) or 0)
            ids = connection.execute(select(applications.c.id).order_by(
                applications.c.updated_at.desc(), applications.c.id,
            ).limit(limit).offset(offset)).scalars().all()
        return [self.get_application(application_id) for application_id in ids], total

    def create(self, run_id: str, target_url: str, spec: str, *, application_id: str | None = None,
               deployment_id: str | None = None,
               mode: str = "real", scan_mode: str = "full") -> None:
        now = self._now()
        application_id = application_id or self.ensure_application_for_target(target_url, spec)
        with self.engine.begin() as connection:
            connection.execute(runs.insert().values(
                run_id=run_id, application_id=application_id,
                deployment_id=deployment_id,
                target_url=target_url, spec=spec, mode=mode, scan_mode=scan_mode, status="queued",
                error=None, created_at=now, updated_at=now,
            ))

    def enqueue_run(
        self,
        run_id: str,
        target_url: str,
        spec: str,
        *,
        application_id: str | None,
        deployment_id: str | None,
        mode: str,
        scan_mode: str,
        payload: Mapping[str, Any],
        trigger_key: str | None = None,
        max_attempts: int = 3,
    ) -> tuple[str, bool]:
        """Create run history and its durable job atomically; dedupe triggered runs."""
        now = self._now()
        application_id = application_id or self.ensure_application_for_target(target_url, spec)
        with self.engine.begin() as connection:
            if trigger_key:
                existing_id = connection.execute(select(run_jobs.c.run_id).where(
                    run_jobs.c.trigger_key == trigger_key,
                )).scalar_one_or_none()
                if existing_id:
                    return str(existing_id), False
            connection.execute(runs.insert().values(
                run_id=run_id, application_id=application_id, deployment_id=deployment_id,
                target_url=target_url, spec=spec, mode=mode, scan_mode=scan_mode,
                status="queued", error=None, created_at=now, updated_at=now,
            ))
            inserted_run_id = connection.execute(_conflict_safe_insert(connection, run_jobs).values(
                run_id=run_id, payload=dict(payload), status="queued", attempts=0,
                max_attempts=max_attempts, available_at=now, locked_by=None,
                locked_until=None, trigger_key=trigger_key, last_error=None,
                created_at=now, updated_at=now,
            ).returning(run_jobs.c.run_id)).scalar_one_or_none()
            if inserted_run_id is None and trigger_key:
                connection.execute(runs.delete().where(runs.c.run_id == run_id))
                existing_id = connection.execute(select(run_jobs.c.run_id).where(
                    run_jobs.c.trigger_key == trigger_key,
                )).scalar_one()
                return str(existing_id), False
        return run_id, True

    def claim_next_job(self, worker_id: str, lease_seconds: int) -> dict[str, Any] | None:
        now = self._now()
        with self.engine.begin() as connection:
            terminal = connection.execute(
                select(run_jobs.c.run_id, runs.c.status)
                .select_from(run_jobs.join(runs, run_jobs.c.run_id == runs.c.run_id))
                .where(
                    run_jobs.c.status == "running", run_jobs.c.locked_until <= now,
                    runs.c.status.in_(_TERMINAL_STATUSES),
                ).with_for_update(skip_locked=True)
            ).all()
            for terminal_job in terminal:
                connection.execute(run_jobs.update().where(run_jobs.c.run_id == terminal_job.run_id).values(
                    status=terminal_job.status, locked_by=None, locked_until=None, updated_at=now,
                ))
            query = select(run_jobs).where(
                run_jobs.c.available_at <= now,
                (run_jobs.c.status == "queued")
                | ((run_jobs.c.status == "running") & (run_jobs.c.locked_until <= now)),
            ).where(
                run_jobs.c.run_id.in_(select(runs.c.run_id).where(runs.c.status.in_(("queued", "running"))))
            ).order_by(run_jobs.c.available_at, run_jobs.c.created_at).limit(1).with_for_update(skip_locked=True)
            row = connection.execute(query).mappings().first()
            if row is None:
                return None
            updated = connection.execute(run_jobs.update().where(
                run_jobs.c.run_id == row["run_id"],
            ).values(
                status="running", attempts=run_jobs.c.attempts + 1,
                locked_by=worker_id, locked_until=now + timedelta(seconds=lease_seconds), updated_at=now,
            ))
            if not updated.rowcount:
                return None
            connection.execute(runs.update().where(
                runs.c.run_id == row["run_id"], runs.c.status == "queued",
            ).values(status="running", updated_at=now))
            result = dict(row)
            result.update(status="running", attempts=int(row["attempts"]) + 1, locked_by=worker_id)
            return result

    def heartbeat_job(self, run_id: str, worker_id: str, lease_seconds: int) -> bool:
        now = self._now()
        with self.engine.begin() as connection:
            result = connection.execute(run_jobs.update().where(
                run_jobs.c.run_id == run_id,
                run_jobs.c.status == "running",
                run_jobs.c.locked_by == worker_id,
                run_jobs.c.locked_until > now,
            ).values(locked_until=now + timedelta(seconds=lease_seconds), updated_at=now))
        return bool(result.rowcount)

    def finish_job(self, run_id: str, worker_id: str, status: str, error: str | None = None) -> bool:
        if status not in {"completed", "failed"}:
            raise ValueError("job status must be completed or failed")
        now = self._now()
        with self.engine.begin() as connection:
            row = connection.execute(select(run_jobs).where(
                run_jobs.c.run_id == run_id,
                run_jobs.c.locked_by == worker_id,
                run_jobs.c.status == "running",
            ).with_for_update()).mappings().first()
            if row is None:
                return False
            retry = status == "failed" and int(row["attempts"]) < int(row["max_attempts"])
            job_status = "queued" if retry else status
            retry_delay = min(2 ** max(1, int(row["attempts"])), 60)
            connection.execute(run_jobs.update().where(run_jobs.c.run_id == run_id).values(
                status=job_status,
                available_at=now + timedelta(seconds=retry_delay) if retry else now,
                locked_by=None, locked_until=None, last_error=(error or "")[:2000] or None, updated_at=now,
            ))
            if retry:
                connection.execute(runs.update().where(runs.c.run_id == run_id).values(
                    status="queued", error=(error or "")[:2000] or None, updated_at=now,
                ))
            elif status == "failed":
                connection.execute(runs.update().where(runs.c.run_id == run_id).values(
                    status="failed", error=(error or "Run worker failed")[:2000], updated_at=now,
                ))
        return True

    def cancel_queued_job(self, run_id: str) -> bool:
        """Cancel a run that has not been claimed by a worker yet."""
        now = self._now()
        with self.engine.begin() as connection:
            result = connection.execute(run_jobs.update().where(
                run_jobs.c.run_id == run_id, run_jobs.c.status == "queued",
            ).values(status="cancelled", updated_at=now, last_error="Cancelled before execution"))
            if result.rowcount:
                connection.execute(runs.update().where(runs.c.run_id == run_id).values(
                    status="cancelled", error="Cancelled before execution", updated_at=now,
                ))
            else:
                has_durable_job = connection.execute(select(run_jobs.c.run_id).where(
                    run_jobs.c.run_id == run_id,
                )).first()
                if has_durable_job is None:
                    # A running row without a queue job predates durable worker ownership.
                    result = connection.execute(runs.update().where(
                        runs.c.run_id == run_id, runs.c.status.in_(("queued", "running")),
                    ).values(status="cancelled", error="Cancelled after worker restart", updated_at=now))
        return bool(result.rowcount)

    def recover_expired_jobs(self) -> int:
        now = self._now()
        with self.engine.begin() as connection:
            expired = connection.execute(select(run_jobs).where(
                run_jobs.c.status == "running", run_jobs.c.locked_until <= now,
            ).with_for_update(skip_locked=True)).mappings().all()
            for row in expired:
                current_status = connection.execute(select(runs.c.status).where(
                    runs.c.run_id == row["run_id"],
                )).scalar_one_or_none()
                if current_status in _TERMINAL_STATUSES:
                    connection.execute(run_jobs.update().where(run_jobs.c.run_id == row["run_id"]).values(
                        status=current_status, locked_by=None, locked_until=None, updated_at=now,
                    ))
                    continue
                retry = int(row["attempts"]) < int(row["max_attempts"])
                job_status = "queued" if retry else "failed"
                safe_error = "Worker lease expired during execution"
                connection.execute(run_jobs.update().where(run_jobs.c.run_id == row["run_id"]).values(
                    status=job_status, available_at=now, locked_by=None, locked_until=None,
                    last_error=safe_error, updated_at=now,
                ))
                connection.execute(runs.update().where(runs.c.run_id == row["run_id"]).values(
                    status="queued" if retry else "failed", error=None if retry else safe_error, updated_at=now,
                ))
        return len(expired)

    def create_schedule(self, application_id: str, interval_seconds: int, timezone: str) -> dict[str, Any] | None:
        _validate_schedule_values(interval_seconds, timezone)
        now = self._now()
        record = {
            "id": uuid4().hex, "application_id": application_id,
            "interval_seconds": interval_seconds, "timezone": timezone,
            "enabled": True, "next_run_at": now + timedelta(seconds=interval_seconds),
            "created_at": now, "updated_at": now,
        }
        with self.engine.begin() as connection:
            if connection.execute(select(applications.c.id).where(applications.c.id == application_id)).first() is None:
                return None
            connection.execute(schedules.insert().values(**record))
        return self.get_schedule(record["id"])

    def get_schedule(self, schedule_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(schedules).where(schedules.c.id == schedule_id)).mappings().first()
        return self._date_values(row) if row else None

    def update_schedule(
        self,
        schedule_id: str,
        *,
        interval_seconds: int | None = None,
        timezone: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any] | None:
        """Update an interval schedule under the same row lock used by the dispatcher."""
        if interval_seconds is None and timezone is None and enabled is None:
            raise ValueError("At least one schedule field must be provided")
        if interval_seconds is not None or timezone is not None:
            current = self.get_schedule(schedule_id)
            if current is None:
                return None
            _validate_schedule_values(
                interval_seconds if interval_seconds is not None else int(current["interval_seconds"]),
                timezone if timezone is not None else str(current["timezone"]),
            )
        now = self._now()
        with self.engine.begin() as connection:
            row = connection.execute(select(schedules).where(
                schedules.c.id == schedule_id,
            ).with_for_update()).mappings().first()
            if row is None:
                return None
            values: dict[str, Any] = {}
            if interval_seconds is not None and interval_seconds != row["interval_seconds"]:
                values["interval_seconds"] = interval_seconds
                values["next_run_at"] = now + timedelta(seconds=interval_seconds)
            if timezone is not None and timezone != row["timezone"]:
                values["timezone"] = timezone
            if enabled is not None and enabled != row["enabled"]:
                values["enabled"] = enabled
                if enabled:
                    effective_interval = interval_seconds if interval_seconds is not None else int(row["interval_seconds"])
                    values["next_run_at"] = now + timedelta(seconds=effective_interval)
            if values:
                values["updated_at"] = now
                connection.execute(schedules.update().where(
                    schedules.c.id == schedule_id,
                ).values(**values))
        return self.get_schedule(schedule_id)

    def set_schedule_enabled(self, schedule_id: str, enabled: bool) -> dict[str, Any] | None:
        return self.update_schedule(schedule_id, enabled=enabled)

    def list_schedules(self, application_id: str | None = None) -> list[dict[str, Any]]:
        query = select(schedules).order_by(schedules.c.created_at.desc())
        if application_id:
            query = query.where(schedules.c.application_id == application_id)
        with self.engine.connect() as connection:
            rows = connection.execute(query).mappings().all()
        return [self._date_values(row) for row in rows]

    def delete_schedule(self, schedule_id: str) -> bool:
        with self.engine.begin() as connection:
            result = connection.execute(schedules.delete().where(schedules.c.id == schedule_id))
        return bool(result.rowcount)

    def enqueue_due_schedules(self, *, limit: int = 20) -> int:
        """Atomically advance due schedules and create one idempotent run per tick."""
        now = self._now()
        enqueued = 0
        with self.engine.begin() as connection:
            due = connection.execute(
                select(schedules, applications.c.target_url, applications.c.spec, applications.c.revision)
                .join(applications, applications.c.id == schedules.c.application_id)
                .where(schedules.c.enabled.is_(True), schedules.c.next_run_at <= now)
                .order_by(schedules.c.next_run_at).limit(limit).with_for_update(skip_locked=True)
            ).mappings().all()
            for schedule in due:
                due_at = schedule["next_run_at"]
                if due_at.tzinfo is None:
                    due_at = due_at.replace(tzinfo=UTC)
                trigger_key = f"schedule:{schedule['id']}:{due_at.isoformat()}"
                run_id = uuid4().hex
                app_id = schedule["application_id"]
                deployment = connection.execute(select(application_deployments).where(
                    application_deployments.c.application_id == app_id,
                ).order_by(application_deployments.c.created_at.desc(), application_deployments.c.id.desc()).limit(1)).mappings().first()
                deployment_id = deployment["id"] if deployment and self._canonical_url(deployment["target_url"]) == self._canonical_url(schedule["target_url"]) else None
                payload = {
                    "url": schedule["target_url"], "spec": schedule["spec"],
                    "application_id": app_id, "mode": "real", "scan_mode": "full",
                    "deployment_id": deployment_id, "recording": None,
                    "application_revision": int(schedule["revision"]),
                }
                connection.execute(runs.insert().values(
                    run_id=run_id, application_id=app_id, deployment_id=deployment_id,
                    target_url=schedule["target_url"], spec=schedule["spec"], mode="real",
                    scan_mode="full", status="queued", error=None, created_at=now, updated_at=now,
                ))
                connection.execute(run_jobs.insert().values(
                    run_id=run_id, payload=payload, status="queued", attempts=0, max_attempts=3,
                    available_at=now, locked_by=None, locked_until=None, trigger_key=trigger_key,
                    last_error=None, created_at=now, updated_at=now,
                ))
                interval = int(schedule["interval_seconds"])
                next_run = due_at + timedelta(seconds=interval)
                if next_run <= now:
                    next_run = now + timedelta(seconds=interval)
                connection.execute(schedules.update().where(schedules.c.id == schedule["id"]).values(
                    next_run_at=next_run, updated_at=now,
                ))
                enqueued += 1
        return enqueued

    def claim_next_outbox_job(
        self, worker_id: str, lease_seconds: int, provider: str = "slack",
    ) -> dict[str, Any] | None:
        now = self._now()
        with self.engine.begin() as connection:
            eligible = (
                integration_outbox.c.available_at <= now,
                (integration_outbox.c.status == "queued")
                | ((integration_outbox.c.status == "running") & (integration_outbox.c.locked_until <= now)),
            )
            statement = select(integration_outbox).where(
                integration_outbox.c.provider == provider,
                *eligible,
            )
            if provider in {"jira", "linear"}:
                active = integration_outbox.alias(f"active_{provider}_outbox")
                active_for_bug = select(active.c.id).where(
                    active.c.provider == provider,
                    active.c.bug_id == integration_outbox.c.bug_id,
                    active.c.status == "running",
                    active.c.locked_until > now,
                )
                statement = statement.join(bugs, bugs.c.id == integration_outbox.c.bug_id)
                statement = statement.where(~active_for_bug.exists())
            statement = statement.order_by(
                integration_outbox.c.available_at, integration_outbox.c.created_at,
            ).limit(1).with_for_update(skip_locked=True, of=bugs if provider in {"jira", "linear"} else None)
            row = connection.execute(statement
            ).mappings().first()
            if row is None:
                return None
            result = connection.execute(integration_outbox.update().where(
                integration_outbox.c.id == row["id"],
            ).values(
                status="running", attempts=integration_outbox.c.attempts + 1,
                total_attempts=integration_outbox.c.total_attempts + 1,
                locked_by=worker_id, locked_until=now + timedelta(seconds=lease_seconds), updated_at=now,
            ))
            if not result.rowcount:
                return None
            claimed = dict(row)
            claimed.update(
                status="running", attempts=int(row["attempts"]) + 1,
                total_attempts=int(row["total_attempts"]) + 1, locked_by=worker_id,
            )
            return claimed

    def heartbeat_outbox_job(self, outbox_id: str, worker_id: str, lease_seconds: int) -> bool:
        now = self._now()
        with self.engine.begin() as connection:
            result = connection.execute(integration_outbox.update().where(
                integration_outbox.c.id == outbox_id,
                integration_outbox.c.status == "running",
                integration_outbox.c.locked_by == worker_id,
                integration_outbox.c.locked_until > now,
            ).values(locked_until=now + timedelta(seconds=lease_seconds), updated_at=now))
        return bool(result.rowcount)

    def finish_outbox_job(self, outbox_id: str, worker_id: str) -> bool:
        now = self._now()
        with self.engine.begin() as connection:
            result = connection.execute(integration_outbox.update().where(
                integration_outbox.c.id == outbox_id,
                integration_outbox.c.status == "running",
                integration_outbox.c.locked_by == worker_id,
            ).values(
                status="delivered", locked_by=None, locked_until=None,
                delivered_at=now, last_error=None, updated_at=now,
            ))
        return bool(result.rowcount)

    def fail_outbox_job(
        self,
        outbox_id: str,
        worker_id: str,
        error: str,
        *,
        retry_after_seconds: int = 0,
        permanent: bool = False,
    ) -> bool:
        now = self._now()
        with self.engine.begin() as connection:
            row = connection.execute(select(integration_outbox).where(
                integration_outbox.c.id == outbox_id,
                integration_outbox.c.status == "running",
                integration_outbox.c.locked_by == worker_id,
            ).with_for_update()).mappings().first()
            if row is None:
                return False
            retry = not permanent and int(row["attempts"]) < int(row["max_attempts"])
            base_delay = min(2 ** max(1, int(row["attempts"])), 3600)
            jitter_window = min(30, max(1, base_delay // 5))
            jitter_seed = f"{outbox_id}:{row['attempts']}".encode()
            jitter = int.from_bytes(hashlib.sha256(jitter_seed).digest()[:2], "big") % (jitter_window + 1)
            delay = max(max(0, int(retry_after_seconds)), base_delay + jitter)
            connection.execute(integration_outbox.update().where(
                integration_outbox.c.id == outbox_id,
            ).values(
                status="queued" if retry else "failed",
                available_at=now + timedelta(seconds=delay) if retry else now,
                locked_by=None, locked_until=None, last_error=error[:500], updated_at=now,
            ))
        return True

    def outbox_counts(self, provider: str = "slack") -> dict[str, int]:
        with self.engine.connect() as connection:
            rows = connection.execute(
                select(integration_outbox.c.status, func.count())
                .where(integration_outbox.c.provider == provider)
                .group_by(integration_outbox.c.status)
            ).all()
        return {str(status): int(count) for status, count in rows}

    def list_outbox(self, *, limit: int = 50, provider: str = "slack") -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(
                integration_outbox.c.id, integration_outbox.c.bug_id, integration_outbox.c.event_id,
                integration_outbox.c.status, integration_outbox.c.attempts,
                integration_outbox.c.total_attempts, integration_outbox.c.manual_retry_count,
                integration_outbox.c.last_error,
                integration_outbox.c.delivered_at, integration_outbox.c.created_at,
            ).where(integration_outbox.c.provider == provider).order_by(
                integration_outbox.c.created_at.desc(), integration_outbox.c.id,
            ).limit(limit)).mappings().all()
        return [self._date_values(row) for row in rows]

    def retry_outbox_job(self, provider: str, outbox_id: str) -> dict[str, Any] | None:
        """Requeue a failed delivery while preserving cumulative and operator retry counts."""
        if provider not in {"slack", "jira", "linear"}:
            raise ValueError("Integration provider is invalid")
        now = self._now()
        with self.engine.begin() as connection:
            row = connection.execute(select(integration_outbox).where(
                integration_outbox.c.id == outbox_id,
                integration_outbox.c.provider == provider,
            ).with_for_update()).mappings().first()
            if row is None:
                return None
            if row["status"] != "failed":
                raise ValueError("Only failed integration deliveries can be retried")
            connection.execute(integration_outbox.update().where(
                integration_outbox.c.id == outbox_id,
                integration_outbox.c.provider == provider,
                integration_outbox.c.status == "failed",
            ).values(
                status="queued", attempts=0, manual_retry_count=integration_outbox.c.manual_retry_count + 1,
                available_at=now, locked_by=None, locked_until=None, last_error=None,
                delivered_at=None, updated_at=now,
            ))
            updated = connection.execute(select(
                integration_outbox.c.id, integration_outbox.c.provider, integration_outbox.c.status,
                integration_outbox.c.attempts, integration_outbox.c.total_attempts,
                integration_outbox.c.manual_retry_count, integration_outbox.c.updated_at,
            ).where(integration_outbox.c.id == outbox_id)).mappings().first()
        return self._date_values(updated) if updated else None

    def enqueue_issue_resolution_verification(
        self, provider: str, delivery_id: str, external_issue_id: str, payload_sha256: str,
    ) -> dict[str, Any]:
        """Persist one signed provider event and enqueue verification for its mapped bug."""
        if provider not in {"jira", "linear"}:
            raise ValueError("Issue provider is invalid")
        delivery = delivery_id.strip()
        external_id = external_issue_id.strip()
        digest = payload_sha256.lower()
        if not delivery or len(delivery) > 200 or not external_id or len(external_id) > 128:
            raise ValueError("Issue webhook identity is invalid")
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError("Issue webhook digest is invalid")
        now = self._now()
        with self.engine.begin() as connection:
            inserted = connection.execute(_conflict_safe_insert(
                connection, integration_webhook_events,
            ).values(
                provider=provider, delivery_id=delivery, payload_sha256=digest,
                status="received", verification_id=None, received_at=now, processed_at=None,
            ).returning(integration_webhook_events.c.delivery_id)).scalar_one_or_none()
            if inserted is None:
                prior = connection.execute(select(
                    integration_webhook_events.c.status,
                    integration_webhook_events.c.verification_id,
                    integration_webhook_events.c.payload_sha256,
                ).where(
                    integration_webhook_events.c.provider == provider,
                    integration_webhook_events.c.delivery_id == delivery,
                )).mappings().first()
                if prior and prior["payload_sha256"] != digest:
                    raise ValueError("Provider reused a delivery ID for a different payload")
                return {
                    "accepted": True, "duplicate": True,
                    "status": str(prior["status"]) if prior else "duplicate",
                    "verification_id": prior["verification_id"] if prior else None,
                }

            mapping = connection.execute(select(
                jira_issue_mappings.c.application_id, jira_issue_mappings.c.bug_id,
            ).where(
                jira_issue_mappings.c.provider == provider,
                jira_issue_mappings.c.issue_id == external_id,
            )).mappings().first()
            if mapping is None:
                connection.execute(integration_webhook_events.update().where(
                    integration_webhook_events.c.provider == provider,
                    integration_webhook_events.c.delivery_id == delivery,
                ).values(status="ignored_unmapped", processed_at=now))
                return {"accepted": True, "duplicate": False, "status": "ignored_unmapped"}

            bug = connection.execute(select(bugs).where(
                bugs.c.id == mapping["bug_id"], bugs.c.application_id == mapping["application_id"],
            ).with_for_update()).mappings().first()
            if bug is None or str(bug["status"]) in {"PENDING_VERIFICATION", "RESOLVED", "ARCHIVED"}:
                connection.execute(integration_webhook_events.update().where(
                    integration_webhook_events.c.provider == provider,
                    integration_webhook_events.c.delivery_id == delivery,
                ).values(status="ignored_not_eligible", processed_at=now))
                return {"accepted": True, "duplicate": False, "status": "ignored_not_eligible"}

            deployment = connection.execute(select(application_deployments).where(
                application_deployments.c.application_id == bug["application_id"],
            ).order_by(application_deployments.c.created_at.desc(), application_deployments.c.id.desc()).limit(1)
            ).mappings().first()
            occurrence = connection.execute(select(
                bug_occurrences.c.run_id, runs.c.deployment_id,
            ).join(runs, runs.c.run_id == bug_occurrences.c.run_id).where(
                bug_occurrences.c.bug_id == bug["id"],
            ).order_by(bug_occurrences.c.observed_at.desc(), bug_occurrences.c.id.desc()).limit(1)
            ).mappings().first()
            if deployment is None:
                connection.execute(integration_webhook_events.update().where(
                    integration_webhook_events.c.provider == provider,
                    integration_webhook_events.c.delivery_id == delivery,
                ).values(status="ignored_no_deployment", processed_at=now))
                return {"accepted": True, "duplicate": False, "status": "ignored_no_deployment"}

            verification_id = uuid4().hex
            verification = {
                "id": verification_id, "bug_id": bug["id"], "deployment_id": deployment["id"],
                "run_id": occurrence["run_id"] if occurrence else None, "status": "QUEUED",
                "repro_path": None, "output_tail": "", "occurrence_count_at_start": int(bug["occurrence_count"]),
                "started_at": now, "finished_at": None,
            }
            connection.execute(bug_verifications.insert().values(**verification))
            connection.execute(verification_jobs.insert().values(
                id=uuid4().hex, verification_id=verification_id, provider=provider,
                delivery_id=delivery, bug_id=bug["id"], deployment_id=deployment["id"],
                run_id=verification["run_id"], status="queued", attempts=0, max_attempts=3,
                available_at=now, locked_by=None, locked_until=None, last_error=None,
                created_at=now, updated_at=now,
            ))
            connection.execute(bugs.update().where(bugs.c.id == bug["id"]).values(
                status="PENDING_VERIFICATION", updated_at=now,
            ))
            event_id = uuid4().hex
            connection.execute(bug_events.insert().values(
                id=event_id, bug_id=bug["id"], event_type="PENDING_VERIFICATION_REQUESTED",
                old_status=str(bug["status"]), new_status="PENDING_VERIFICATION", run_id=None,
                payload={"provider": provider, "delivery_id": delivery, "verification_id": verification_id},
                created_at=now,
            ))
            self._enqueue_integration_events(connection, event_id, str(bug["id"]),
                                              "PENDING_VERIFICATION_REQUESTED", now)
            connection.execute(integration_webhook_events.update().where(
                integration_webhook_events.c.provider == provider,
                integration_webhook_events.c.delivery_id == delivery,
            ).values(status="queued", verification_id=verification_id, processed_at=now))
            return {
                "accepted": True, "duplicate": False, "status": "queued",
                "verification_id": verification_id, "bug_id": str(bug["id"]),
            }

    def claim_next_verification_job(self, worker_id: str, lease_seconds: int = 60) -> dict[str, Any] | None:
        now = self._now()
        with self.engine.begin() as connection:
            expired = connection.execute(select(verification_jobs).where(
                verification_jobs.c.status == "running",
                verification_jobs.c.locked_until <= now,
                verification_jobs.c.attempts >= verification_jobs.c.max_attempts,
            ).with_for_update(skip_locked=True)).mappings().all()
            for row in expired:
                connection.execute(verification_jobs.update().where(
                    verification_jobs.c.id == row["id"],
                ).values(status="failed", locked_by=None, locked_until=None,
                         last_error="Worker lease expired after the retry limit", updated_at=now))
                self._record_verification_worker_error(
                    connection, row["verification_id"],
                    "Verification worker lease expired after the retry limit", now,
                )
            row = connection.execute(select(verification_jobs).where(
                verification_jobs.c.available_at <= now,
                verification_jobs.c.attempts < verification_jobs.c.max_attempts,
                (verification_jobs.c.status == "queued")
                | ((verification_jobs.c.status == "running") & (verification_jobs.c.locked_until <= now)),
            ).order_by(verification_jobs.c.available_at, verification_jobs.c.created_at)
            .limit(1).with_for_update(skip_locked=True)).mappings().first()
            if row is None:
                return None
            attempts = int(row["attempts"]) + 1
            connection.execute(verification_jobs.update().where(
                verification_jobs.c.id == row["id"],
            ).values(status="running", attempts=attempts, locked_by=worker_id,
                     locked_until=now + timedelta(seconds=lease_seconds), updated_at=now))
            connection.execute(bug_verifications.update().where(
                bug_verifications.c.id == row["verification_id"],
                bug_verifications.c.status == "QUEUED",
            ).values(status="RUNNING", started_at=now))
            values = dict(row)
            values.update(status="running", attempts=attempts, locked_by=worker_id)
            return values

    def heartbeat_verification_job(self, job_id: str, worker_id: str, lease_seconds: int = 60) -> bool:
        now = self._now()
        with self.engine.begin() as connection:
            result = connection.execute(verification_jobs.update().where(
                verification_jobs.c.id == job_id,
                verification_jobs.c.status == "running",
                verification_jobs.c.locked_by == worker_id,
                verification_jobs.c.locked_until > now,
            ).values(locked_until=now + timedelta(seconds=lease_seconds), updated_at=now))
        return bool(result.rowcount)

    def finish_verification_job(self, job_id: str, worker_id: str, *, error: str | None = None) -> bool:
        now = self._now()
        with self.engine.begin() as connection:
            job = connection.execute(select(verification_jobs).where(
                verification_jobs.c.id == job_id,
                verification_jobs.c.status == "running",
                verification_jobs.c.locked_by == worker_id,
            ).with_for_update()).mappings().first()
            if job is None:
                return False
            retry = bool(error) and int(job["attempts"]) < int(job["max_attempts"])
            connection.execute(verification_jobs.update().where(
                verification_jobs.c.id == job_id,
            ).values(
                status="queued" if retry else ("failed" if error else "completed"),
                available_at=now + timedelta(seconds=min(2 ** max(1, int(job["attempts"])), 300))
                    if retry else now,
                locked_by=None, locked_until=None, last_error=(error or "")[:500] or None, updated_at=now,
            ))
            if error and not retry:
                self._record_verification_worker_error(
                    connection, job["verification_id"], f"Verification worker failed: {error[:1000]}", now,
                )
        return True

    def _record_verification_worker_error(self, connection, verification_id: str, error: str,
                                          now: datetime) -> None:
        verification = connection.execute(select(bug_verifications).where(
            bug_verifications.c.id == verification_id,
            bug_verifications.c.status == "RUNNING",
        ).with_for_update()).mappings().first()
        if verification is None:
            return
        bug = connection.execute(select(bugs).where(
            bugs.c.id == verification["bug_id"],
        ).with_for_update()).mappings().first()
        if bug is None:
            return
        safe_error = error[:1000]
        connection.execute(bug_verifications.update().where(
            bug_verifications.c.id == verification_id,
        ).values(status="ERROR", output_tail=safe_error[-12000:], finished_at=now))
        event_id = uuid4().hex
        connection.execute(bug_events.insert().values(
            id=event_id, bug_id=bug["id"], event_type="VERIFICATION_ERROR",
            old_status=str(bug["status"]), new_status=str(bug["status"]),
            run_id=verification["run_id"],
            payload={"verification_id": verification_id, "status": "ERROR", "error": safe_error[:500]},
            created_at=now,
        ))
        self._enqueue_integration_events(connection, event_id, str(bug["id"]), "VERIFICATION_ERROR", now)

    def delete(self, run_id: str) -> bool:
        """Remove a run index and its files when it has no retained bug history."""
        if not _SAFE_RUN_ID.fullmatch(run_id):
            return False
        try:
            with self.engine.begin() as connection:
                deleted = connection.execute(runs.delete().where(runs.c.run_id == run_id)).rowcount
        except IntegrityError:
            return False
        run_dir = (self.runs_root / run_id).resolve()
        if run_dir.parent == self.runs_root.resolve() and run_dir.is_dir():
            shutil.rmtree(run_dir, ignore_errors=True)
        return bool(deleted)

    def update(self, run_id: str, *, status: str, error: str | None = None) -> None:
        with self.engine.begin() as connection:
            connection.execute(update(runs).where(runs.c.run_id == run_id).values(
                status=status, error=error, updated_at=self._now(),
            ))

    def get(self, run_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(runs).where(runs.c.run_id == run_id)).mappings().first()
            return self._date_values(row) if row else None

    def get_run_comparison_pair(
        self, application_id: str, full_run_id: str, incremental_run_id: str,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Load only the explicitly requested runs from one application."""
        with self.engine.connect() as connection:
            rows = connection.execute(select(runs).where(
                runs.c.application_id == application_id,
                runs.c.run_id.in_((full_run_id, incremental_run_id)),
            )).mappings().all()
        by_id = {str(row["run_id"]): self._date_values(row) for row in rows}
        return by_id.get(full_run_id), by_id.get(incremental_run_id)

    def list_run_bug_ids(self, run_id: str) -> list[str]:
        """Return stable application bug IDs confirmed by this run's occurrences."""
        return list(dict.fromkeys(row["bug_id"] for row in self.list_run_bug_occurrences(run_id)))

    def list_run_bug_occurrences(self, run_id: str) -> list[dict[str, str]]:
        """Return persisted finding-to-bug links used to validate detection evidence."""
        with self.engine.connect() as connection:
            rows = connection.execute(select(
                bug_occurrences.c.report_id, bug_occurrences.c.bug_id,
            ).where(
                bug_occurrences.c.run_id == run_id,
            ).order_by(bug_occurrences.c.report_id, bug_occurrences.c.bug_id)).mappings().all()
        return [{"report_id": str(row["report_id"]), "bug_id": str(row["bug_id"])} for row in rows]

    def list(
        self, *, limit: int, offset: int, application_id: str | None = None,
    ) -> tuple[list[dict[str, Any]], int]:
        query = select(runs)
        count_query = select(func.count()).select_from(runs)
        if application_id:
            query = query.where(runs.c.application_id == application_id)
            count_query = count_query.where(runs.c.application_id == application_id)
        with self.engine.connect() as connection:
            total = int(connection.scalar(count_query) or 0)
            rows = connection.execute(query.order_by(
                runs.c.created_at.desc(), runs.c.run_id.desc(),
            ).limit(limit).offset(offset)).mappings().all()
        return [self._date_values(row) for row in rows], total

    def record_bug_reports(self, run_id: str, reports: list[Mapping[str, Any]]) -> list[dict[str, Any]]:
        """Attach evidence-backed reports to stable app-scoped bugs idempotently per run."""
        run = self.get(run_id)
        if run is None or not run.get("application_id"):
            return []
        if run["status"] != "completed" or run.get("mode") != "real":
            return []
        application_id = run["application_id"]
        now = self._now()
        recorded: list[dict[str, Any]] = []
        with self.engine.begin() as connection:
            for index, report in enumerate(reports):
                fingerprint = bug_fingerprint(report)
                candidate_id = uuid4().hex
                # Write before reading. This serializes first-seen races in SQLite and
                # lets PostgreSQL's unique constraint arbitrate concurrent discoveries.
                was_created = connection.execute(_conflict_safe_insert(connection, bugs).values(
                    id=candidate_id, application_id=application_id,
                    fingerprint=fingerprint, fingerprint_version=_FINGERPRINT_VERSION,
                    status="OPEN", severity=str(report.get("severity") or "P2"),
                    title=str(report.get("title") or "Untitled defect"),
                    category=str(report.get("category") or "functional"),
                    oracle_id=report.get("oracle_id"),
                    expected=str(report.get("expected") or ""),
                    actual=str(report.get("actual") or ""),
                    affected_paths=list(report.get("affected_paths") or []),
                    first_detected_at=now, last_detected_at=now,
                    last_verified_at=None, occurrence_count=0,
                    created_at=now, updated_at=now,
                ).returning(bugs.c.id)).scalar_one_or_none() is not None
                prior = connection.execute(select(bugs).where(
                    bugs.c.application_id == application_id,
                    bugs.c.fingerprint == fingerprint,
                )).mappings().one()
                bug_id = str(prior["id"])
                if was_created:
                    connection.execute(bug_events.insert().values(
                        id=uuid4().hex, bug_id=bug_id, event_type="DISCOVERED",
                        old_status=None, new_status="OPEN", run_id=run_id,
                        payload={"report_id": str(report.get("id") or "")}, created_at=now,
                    ))
                    first_event_at = now + timedelta(microseconds=1)
                    previous_status = None
                else:
                    bug_id = str(prior["id"])
                    previous_status = str(prior["status"])
                    first_event_at = now
                evidence_path = f"runs/{run_id}/reports/bug_reports.json#{index}"
                inserted = connection.execute(_conflict_safe_insert(connection, bug_occurrences).values(
                    id=uuid4().hex, bug_id=bug_id, run_id=run_id,
                    report_id=str(report.get("id") or f"report-{index}"),
                    evidence_path=evidence_path, observed_at=now,
                ).returning(bug_occurrences.c.id)).scalar_one_or_none() is not None
                if not inserted:
                    recorded.append(self._get_bug(connection, bug_id))
                    continue
                reopened = previous_status in {"RESOLVED", "ARCHIVED"}
                new_status = "REOPENED" if reopened else previous_status or "OPEN"
                connection.execute(update(bugs).where(bugs.c.id == bug_id).values(
                    status=new_status,
                    severity=_higher_severity(str(prior.get("severity") or report.get("severity") or "P2"),
                                              str(report.get("severity") or "P2")),
                    last_detected_at=now, occurrence_count=bugs.c.occurrence_count + 1,
                    updated_at=now,
                ))
                if reopened:
                    event_type = "REOPENED"
                else:
                    event_type = "CONFIRMED" if was_created else "OCCURRENCE"
                event_id = uuid4().hex
                connection.execute(bug_events.insert().values(
                    id=event_id, bug_id=bug_id, event_type=event_type,
                    old_status=previous_status, new_status=new_status, run_id=run_id,
                    payload={"report_id": str(report.get("id") or ""), "evidence_path": evidence_path},
                    created_at=first_event_at,
                ))
                self._enqueue_integration_events(connection, event_id, bug_id, event_type, first_event_at)
                recorded.append(self._get_bug(connection, bug_id))
        return recorded

    def list_bugs(self, *, application_id: str | None = None, status: str | None = None,
                  limit: int = 100, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        query = select(bugs)
        count_query = select(bugs.c.id)
        if application_id:
            query = query.where(bugs.c.application_id == application_id)
            count_query = count_query.where(bugs.c.application_id == application_id)
        if status:
            query = query.where(bugs.c.status == status.upper())
            count_query = count_query.where(bugs.c.status == status.upper())
        with self.engine.connect() as connection:
            total = len(connection.execute(count_query).all())
            rows = connection.execute(query.order_by(
                bugs.c.last_detected_at.desc(), bugs.c.id,
            ).limit(limit).offset(offset)).mappings().all()
            result = []
            for row in rows:
                item = self._date_values(row)
                item["occurrences"] = self._occurrence_rows(connection, item["id"])
                item["timeline"] = self._event_rows(connection, item["id"])
                item["verifications"] = self._verification_rows(connection, item["id"])
                result.append(item)
        return result, total

    def latest_surface_fingerprints(self, application_id: str) -> dict[str, str]:
        with self.engine.connect() as connection:
            rows = connection.execute(select(
                surface_snapshots.c.surface_key,
                surface_snapshots.c.fingerprint,
            ).where(surface_snapshots.c.application_id == application_id).order_by(
                surface_snapshots.c.observed_at.desc(), surface_snapshots.c.id.desc(),
            )).all()
        latest: dict[str, str] = {}
        for row in rows:
            latest.setdefault(row.surface_key, row.fingerprint)
        return latest

    def latest_surface_deployment_id(self, application_id: str) -> str | None:
        """Deployment identity used for the newest persisted surface baseline."""
        with self.engine.connect() as connection:
            value = connection.execute(
                select(runs.c.deployment_id)
                .select_from(surface_snapshots.join(runs, surface_snapshots.c.run_id == runs.c.run_id))
                .where(surface_snapshots.c.application_id == application_id)
                .order_by(surface_snapshots.c.observed_at.desc(), surface_snapshots.c.id.desc())
                .limit(1)
            ).scalar_one_or_none()
        return str(value) if value else None

    def record_surface_fingerprints(self, run_id: str, fingerprints: Mapping[str, str]) -> None:
        run = self.get(run_id)
        if run is None or run.get("status") != "completed" or not run.get("application_id"):
            return
        now = self._now()
        with self.engine.begin() as connection:
            for surface, fingerprint in fingerprints.items():
                connection.execute(_conflict_safe_insert(connection, surface_snapshots).values(
                    id=uuid4().hex,
                    application_id=run["application_id"],
                    run_id=run_id,
                    surface_key=surface,
                    fingerprint=fingerprint,
                    fingerprint_version=1,
                    observed_at=now,
                ))

    def record_test_plan(
        self,
        run_id: str,
        *,
        application_revision: int,
        spec_fingerprint: str,
        surface_fingerprint: str,
        surface_complete: bool,
        test_cases: list[Mapping[str, Any]],
        dependency_provenance: list[Mapping[str, Any]],
        dependencies_complete: bool,
        plan_schema_version: int = 1,
    ) -> dict[str, Any] | None:
        """Persist a bounded immutable plan for one completed live application run."""
        run = self.get(run_id)
        if (run is None or run.get("status") != "completed" or run.get("mode") != "real"
                or not run.get("application_id")):
            return None
        application_id = str(run["application_id"])
        deployment_id = run.get("deployment_id")
        if deployment_id:
            with self.engine.connect() as connection:
                deployment = connection.execute(select(application_deployments.c.application_id).where(
                    application_deployments.c.id == deployment_id,
                )).scalar_one_or_none()
            if deployment != application_id:
                raise ValueError("Run deployment does not belong to its application")
        if application_revision < 1 or plan_schema_version < 1:
            raise ValueError("Plan revision and schema version must be positive")
        if len(test_cases) > 1000 or len(dependency_provenance) > 1000:
            raise ValueError("Test plan contains too many cases")
        case_ids = [str(item.get("id") or "") for item in test_cases]
        provenance_ids = [str(item.get("test_id") or "") for item in dependency_provenance]
        dependency_evidence_complete = (
            bool(case_ids) and len(set(case_ids)) == len(case_ids)
            and len(set(provenance_ids)) == len(provenance_ids)
            and set(case_ids) == set(provenance_ids)
            and all(bool(item.get("complete")) and bool(item.get("surfaces"))
                    for item in dependency_provenance)
        )
        dependencies_complete = bool(dependencies_complete) and dependency_evidence_complete
        record = {
            "run_id": run_id,
            "application_id": application_id,
            "deployment_id": deployment_id,
            "application_revision": int(application_revision),
            "spec_fingerprint": spec_fingerprint,
            "surface_fingerprint": surface_fingerprint,
            "surface_complete": bool(surface_complete),
            "plan_schema_version": int(plan_schema_version),
            "test_cases": [dict(item) for item in test_cases],
            "dependency_provenance": [dict(item) for item in dependency_provenance],
            "dependencies_complete": bool(dependencies_complete),
            "created_at": self._now(),
        }
        size_record = {**record, "created_at": record["created_at"].isoformat()}
        if len(json.dumps(size_record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > 1_000_000:
            raise ValueError("Serialized test plan exceeds the 1 MB limit")
        with self.engine.begin() as connection:
            existing = connection.execute(select(test_plan_snapshots).where(
                test_plan_snapshots.c.run_id == run_id,
            )).mappings().first()
            if existing:
                previous = dict(existing)
                comparable = {key: value for key, value in record.items() if key != "created_at"}
                if any(previous.get(key) != value for key, value in comparable.items()):
                    raise ValueError("A different immutable test plan already exists for this run")
                return self._date_values(previous)
            inserted = connection.execute(_conflict_safe_insert(connection, test_plan_snapshots)
                                          .values(**record).returning(test_plan_snapshots.c.run_id))
            if inserted.scalar_one_or_none() is not None:
                return self._date_values(record)
            existing = connection.execute(select(test_plan_snapshots).where(
                test_plan_snapshots.c.run_id == run_id,
            )).mappings().one()
            previous = dict(existing)
            comparable = {key: value for key, value in record.items() if key != "created_at"}
            if any(previous.get(key) != value for key, value in comparable.items()):
                raise ValueError("A different immutable test plan already exists for this run")
        return self._date_values(previous)

    def get_test_plan(self, run_id: str, *, application_id: str | None = None) -> dict[str, Any] | None:
        query = select(test_plan_snapshots).where(test_plan_snapshots.c.run_id == run_id)
        if application_id is not None:
            query = query.where(test_plan_snapshots.c.application_id == application_id)
        with self.engine.connect() as connection:
            row = connection.execute(query).mappings().first()
        return self._date_values(row) if row else None

    def list_test_plans(self, application_id: str, *, limit: int = 20, offset: int = 0) -> tuple[list[dict[str, Any]], int]:
        if limit < 1 or limit > 100 or offset < 0:
            raise ValueError("Test-plan pagination is out of range")
        with self.engine.connect() as connection:
            total = int(connection.scalar(select(func.count()).select_from(test_plan_snapshots).where(
                test_plan_snapshots.c.application_id == application_id,
            )) or 0)
            rows = connection.execute(select(test_plan_snapshots).where(
                test_plan_snapshots.c.application_id == application_id,
            ).order_by(test_plan_snapshots.c.created_at.desc(), test_plan_snapshots.c.run_id.desc())
                .limit(limit).offset(offset)).mappings().all()
        return [self._date_values(row) for row in rows], total

    def latest_test_plan_candidate(
        self,
        application_id: str,
        *,
        application_revision: int,
        deployment_id: str | None,
        request_spec: str | None = None,
        spec_fingerprint: str | None = None,
        surface_fingerprint: str | None = None,
        plan_schema_version: int = 1,
    ) -> dict[str, Any] | None:
        """Return the newest plan only when every persisted compatibility check matches."""
        query = select(test_plan_snapshots).select_from(
                test_plan_snapshots.join(runs, test_plan_snapshots.c.run_id == runs.c.run_id),
            ).where(
                test_plan_snapshots.c.application_id == application_id,
                test_plan_snapshots.c.application_revision == application_revision,
                runs.c.status == "completed",
                runs.c.mode == "real",
                test_plan_snapshots.c.deployment_id.is_(deployment_id) if deployment_id is None
                else test_plan_snapshots.c.deployment_id == deployment_id,
                test_plan_snapshots.c.surface_complete.is_(True),
                test_plan_snapshots.c.dependencies_complete.is_(True),
                test_plan_snapshots.c.plan_schema_version == plan_schema_version,
            )
        if request_spec is not None:
            query = query.where(runs.c.spec == request_spec)
        if spec_fingerprint is not None:
            query = query.where(test_plan_snapshots.c.spec_fingerprint == spec_fingerprint)
        if surface_fingerprint is not None:
            query = query.where(test_plan_snapshots.c.surface_fingerprint == surface_fingerprint)
        with self.engine.connect() as connection:
            row = connection.execute(query.order_by(
                test_plan_snapshots.c.created_at.desc(), test_plan_snapshots.c.run_id.desc(),
            ).limit(1)).mappings().first()
        return self._date_values(row) if row else None

    def get_bug(self, bug_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            return self._get_bug(connection, bug_id)

    def begin_bug_verification(
        self, bug_id: str, *, deployment_id: str | None, run_id: str | None, repro_path: str | None,
    ) -> dict[str, Any] | None:
        now = self._now()
        with self.engine.begin() as connection:
            bug = connection.execute(select(bugs).where(bugs.c.id == bug_id).with_for_update()).mappings().first()
            if bug is None:
                return None
            if deployment_id:
                deployment = connection.execute(select(application_deployments.c.application_id).where(
                    application_deployments.c.id == deployment_id,
                )).scalar_one_or_none()
                if deployment != bug["application_id"]:
                    raise ValueError("Deployment does not belong to the bug's application")
            if run_id:
                occurrence = connection.execute(select(bug_occurrences.c.id).where(
                    bug_occurrences.c.bug_id == bug_id, bug_occurrences.c.run_id == run_id,
                )).first()
                if occurrence is None:
                    raise ValueError("Reproduction run is not an occurrence of this bug")
            record = {
                "id": uuid4().hex, "bug_id": bug_id, "deployment_id": deployment_id,
                "run_id": run_id, "status": "RUNNING", "repro_path": repro_path,
                "output_tail": "", "occurrence_count_at_start": int(bug["occurrence_count"]),
                "started_at": now, "finished_at": None,
            }
            connection.execute(bug_verifications.insert().values(**record))
            return self._date_values(record)

    def complete_bug_verification(
        self, verification_id: str, *, status: str, output_tail: str = "",
        repro_path: str | None = None,
    ) -> dict[str, Any] | None:
        result_status = status.upper()
        if result_status not in {"PASS", "FAIL", "ERROR"}:
            raise ValueError("Verification status must be PASS, FAIL, or ERROR")
        now = self._now()
        with self.engine.begin() as connection:
            verification = connection.execute(select(bug_verifications).where(
                bug_verifications.c.id == verification_id,
                bug_verifications.c.status == "RUNNING",
            ).with_for_update()).mappings().first()
            if verification is None:
                return None
            bug = connection.execute(select(bugs).where(
                bugs.c.id == verification["bug_id"],
            ).with_for_update()).mappings().first()
            if bug is None:
                return None
            old_status = str(bug["status"])
            new_status = old_status
            if result_status == "PASS":
                if int(bug["occurrence_count"]) == int(verification["occurrence_count_at_start"]):
                    new_status = "RESOLVED"
                    connection.execute(update(bugs).where(bugs.c.id == bug["id"]).values(
                        status=new_status, last_verified_at=now, updated_at=now,
                    ))
                    event_type = "VERIFIED_RESOLVED"
                else:
                    event_type = "VERIFICATION_STALE"
            elif result_status == "FAIL":
                if old_status in {"RESOLVED", "ARCHIVED"}:
                    new_status = "REOPENED"
                    connection.execute(update(bugs).where(bugs.c.id == bug["id"]).values(
                        status=new_status, updated_at=now,
                    ))
                    event_type = "REOPENED"
                else:
                    event_type = "VERIFICATION_FAILED"
            else:
                event_type = "VERIFICATION_ERROR"

            connection.execute(bug_verifications.update().where(
                bug_verifications.c.id == verification_id,
            ).values(
                status=result_status, output_tail=output_tail[-12000:],
                repro_path=repro_path or verification["repro_path"], finished_at=now,
            ))
            event_id = uuid4().hex
            connection.execute(bug_events.insert().values(
                id=event_id, bug_id=bug["id"], event_type=event_type,
                old_status=old_status, new_status=new_status, run_id=verification["run_id"],
                payload={"verification_id": verification_id, "status": result_status,
                         "deployment_id": verification["deployment_id"]},
                created_at=now,
            ))
            self._enqueue_integration_events(connection, event_id, str(bug["id"]), event_type, now)
            return self._get_bug(connection, str(bug["id"]))

    def set_bug_status(self, bug_id: str, status: str) -> dict[str, Any] | None:
        """Record a triage transition. Resolution requires a future evidence verifier."""
        allowed = {"OPEN", "IN_PROGRESS", "PENDING_VERIFICATION", "ARCHIVED"}
        next_status = status.upper()
        if next_status not in allowed:
            if next_status == "RESOLVED":
                raise ValueError("Resolution requires evidence from a fix verifier")
            raise ValueError("Status must be OPEN, IN_PROGRESS, PENDING_VERIFICATION, or ARCHIVED")
        now = self._now()
        with self.engine.begin() as connection:
            row = connection.execute(select(bugs).where(bugs.c.id == bug_id)).mappings().first()
            if row is None:
                return None
            old_status = str(row["status"])
            if old_status == "RESOLVED":
                raise ValueError("Resolved bugs can only be reopened by a new evidence-backed occurrence")
            if old_status == next_status:
                return self._get_bug(connection, bug_id)
            connection.execute(update(bugs).where(bugs.c.id == bug_id).values(
                status=next_status, updated_at=now,
            ))
            event_id = uuid4().hex
            connection.execute(bug_events.insert().values(
                id=event_id, bug_id=bug_id, event_type="STATUS_CHANGED",
                old_status=old_status, new_status=next_status, run_id=None,
                payload={"source": "user_triage"}, created_at=now,
            ))
            self._enqueue_integration_events(connection, event_id, bug_id, "STATUS_CHANGED", now)
            return self._get_bug(connection, bug_id)

    def _enqueue_integration_events(self, connection, event_id: str, bug_id: str, event_type: str,
                                    created_at: datetime) -> None:
        self._enqueue_slack_event(connection, event_id, bug_id, event_type, created_at)
        self._enqueue_jira_sync(connection, event_id, bug_id, created_at)
        self._enqueue_linear_sync(connection, event_id, bug_id, created_at)

    def _enqueue_slack_event(self, connection, event_id: str, bug_id: str, event_type: str, created_at: datetime) -> None:
        """Enqueue one safe notification in the same transaction as its bug event."""
        if not self.slack_enabled:
            return
        row = connection.execute(
            select(bugs, applications.c.name.label("application_name"))
            .join(applications, applications.c.id == bugs.c.application_id)
            .where(bugs.c.id == bug_id)
        ).mappings().first()
        if row is None:
            return
        outbox_id = uuid4().hex
        payload = {
            "event_id": event_id,
            "summary": event_type.replace("_", " "),
            "application": str(row["application_name"])[:120],
            "bug_id": bug_id,
            "title": str(row["title"])[:300],
            "severity": str(row["severity"])[:8],
            "status": str(row["status"])[:32],
            "category": str(row["category"])[:80],
            "affected_paths": [str(path)[:180] for path in (row["affected_paths"] or [])[:20]],
            "created_at": created_at.isoformat(),
        }
        connection.execute(_conflict_safe_insert(connection, integration_outbox).values(
            id=outbox_id, provider="slack", application_id=row["application_id"],
            bug_id=bug_id, event_id=event_id, dedupe_key=f"slack:{event_id}",
            payload=payload, status="queued", attempts=0, max_attempts=10,
            available_at=created_at, locked_by=None, locked_until=None,
            last_error=None, delivered_at=None, created_at=created_at, updated_at=created_at,
        ))

    def _enqueue_jira_sync(self, connection, event_id: str, bug_id: str, created_at: datetime) -> None:
        """Queue a secret-free Jira sync reference alongside its source bug event."""
        if not self.jira_enabled:
            return
        row = connection.execute(select(bugs).where(bugs.c.id == bug_id)).mappings().first()
        if row is None:
            return
        connection.execute(_conflict_safe_insert(connection, integration_outbox).values(
            id=uuid4().hex, provider="jira", application_id=row["application_id"], bug_id=bug_id,
            event_id=event_id, dedupe_key=f"jira:{event_id}",
            payload={"operation": "sync_bug", "application_id": row["application_id"], "bug_id": bug_id},
            status="queued", attempts=0, max_attempts=10, available_at=created_at,
            locked_by=None, locked_until=None, last_error=None, delivered_at=None,
            created_at=created_at, updated_at=created_at,
        ))

    def _enqueue_linear_sync(self, connection, event_id: str, bug_id: str, created_at: datetime) -> None:
        if not self.linear_enabled:
            return
        row = connection.execute(select(bugs).where(bugs.c.id == bug_id)).mappings().first()
        if row is None:
            return
        connection.execute(_conflict_safe_insert(connection, integration_outbox).values(
            id=uuid4().hex, provider="linear", application_id=row["application_id"], bug_id=bug_id,
            event_id=event_id, dedupe_key=f"linear:{event_id}",
            payload={"operation": "sync_bug", "application_id": row["application_id"], "bug_id": bug_id},
            status="queued", attempts=0, max_attempts=10, total_attempts=0, manual_retry_count=0,
            available_at=created_at, locked_by=None, locked_until=None, last_error=None, delivered_at=None,
            created_at=created_at, updated_at=created_at,
        ))

    def reserve_jira_mapping(self, application_id: str, bug_id: str, project_key: str) -> dict[str, Any]:
        """Create a durable create reservation before any external Jira request."""
        return self.reserve_issue_mapping("jira", application_id, bug_id, project_key)

    def reserve_issue_mapping(
        self, provider: str, application_id: str, bug_id: str, project_key: str,
    ) -> dict[str, Any]:
        if provider not in {"jira", "linear"}:
            raise ValueError("Issue provider is invalid")
        now = self._now()
        with self.engine.begin() as connection:
            connection.execute(_conflict_safe_insert(connection, jira_issue_mappings).values(
                provider=provider, application_id=application_id, bug_id=bug_id,
                project_key=project_key, issue_id=None, issue_key=None, browse_url=None,
                create_attempted=False, state="pending", last_error=None,
                created_at=now, updated_at=now, last_synced_at=None,
            ))
            row = connection.execute(select(jira_issue_mappings).where(
                jira_issue_mappings.c.provider == provider,
                jira_issue_mappings.c.application_id == application_id,
                jira_issue_mappings.c.bug_id == bug_id,
            )).mappings().first()
        return self._date_values(row) if row else {}

    def mark_jira_create_attempted(self, application_id: str, bug_id: str) -> None:
        self.mark_issue_create_attempted("jira", application_id, bug_id)

    def mark_issue_create_attempted(self, provider: str, application_id: str, bug_id: str) -> None:
        now = self._now()
        with self.engine.begin() as connection:
            connection.execute(jira_issue_mappings.update().where(
                jira_issue_mappings.c.provider == provider,
                jira_issue_mappings.c.application_id == application_id,
                jira_issue_mappings.c.bug_id == bug_id,
                jira_issue_mappings.c.issue_key.is_(None),
            ).values(create_attempted=True, state="uncertain", last_error=None, updated_at=now))

    def save_jira_issue_mapping(self, application_id: str, bug_id: str, issue: Mapping[str, Any]) -> bool:
        return self.save_external_issue_mapping("jira", application_id, bug_id, issue)

    def save_external_issue_mapping(
        self, provider: str, application_id: str, bug_id: str, issue: Mapping[str, Any],
    ) -> bool:
        issue_id = str(issue.get("id") or "")
        issue_key = str(issue.get("key") or "")
        browse_url = str(issue.get("browse_url") or "")
        parsed_url = urlsplit(browse_url)
        if provider == "jira":
            valid_identity = (
                re.fullmatch(r"[1-9][0-9]{0,19}", issue_id)
                and re.fullmatch(r"[A-Z][A-Z0-9_]{0,19}-[1-9][0-9]*", issue_key)
                and parsed_url.scheme == "https"
                and (parsed_url.hostname or "").lower().endswith(".atlassian.net")
                and parsed_url.path == f"/browse/{issue_key}"
                and parsed_url.username is None and parsed_url.password is None
                and not parsed_url.query and not parsed_url.fragment
            )
        elif provider == "linear":
            issue_id = issue_id.lower()
            path_parts = parsed_url.path.strip("/").split("/")
            try:
                issue_path_index = path_parts.index("issue")
            except ValueError:
                issue_path_index = -1
            valid_linear_url = (
                parsed_url.scheme == "https" and parsed_url.hostname == "linear.app"
                and parsed_url.username is None and parsed_url.password is None
                and not parsed_url.query and not parsed_url.fragment
                and issue_path_index in {0, 1}
                and len(path_parts) in {issue_path_index + 2, issue_path_index + 3}
                and path_parts[issue_path_index + 1] == issue_key
                and all(path_parts)
            )
            valid_identity = (
                re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[1-8][0-9a-fA-F]{3}-[89abAB][0-9a-fA-F]{3}-[0-9a-fA-F]{12}", issue_id)
                and re.fullmatch(r"[A-Z][A-Z0-9]{1,9}-[1-9][0-9]{0,8}", issue_key)
                and valid_linear_url
            )
        else:
            raise ValueError("Issue provider is invalid")
        if not valid_identity:
            raise ValueError(f"{provider.title()} issue mapping identity is invalid")
        now = self._now()
        with self.engine.begin() as connection:
            result = connection.execute(jira_issue_mappings.update().where(
                jira_issue_mappings.c.provider == provider,
                jira_issue_mappings.c.application_id == application_id,
                jira_issue_mappings.c.bug_id == bug_id,
            ).values(
                issue_id=issue_id, issue_key=issue_key,
                browse_url=browse_url, state="linked", last_error=None,
                last_synced_at=now, updated_at=now,
            ))
        return bool(result.rowcount)

    def mark_jira_mapping_error(self, application_id: str, bug_id: str, error: str) -> None:
        self.mark_external_mapping_error("jira", application_id, bug_id, error)

    def mark_external_mapping_error(self, provider: str, application_id: str, bug_id: str, error: str) -> None:
        now = self._now()
        with self.engine.begin() as connection:
            connection.execute(jira_issue_mappings.update().where(
                jira_issue_mappings.c.provider == provider,
                jira_issue_mappings.c.application_id == application_id,
                jira_issue_mappings.c.bug_id == bug_id,
            ).values(last_error=error[:300], updated_at=now))

    def get_jira_mapping(self, application_id: str, bug_id: str) -> dict[str, Any] | None:
        return self.get_external_issue_mapping("jira", application_id, bug_id)

    def get_external_issue_mapping(self, provider: str, application_id: str, bug_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(jira_issue_mappings).where(
                jira_issue_mappings.c.provider == provider,
                jira_issue_mappings.c.application_id == application_id,
                jira_issue_mappings.c.bug_id == bug_id,
            )).mappings().first()
        return self._date_values(row) if row else None

    def get_bug_for_jira(self, application_id: str, bug_id: str) -> dict[str, Any] | None:
        return self.get_bug_for_external_issue(application_id, bug_id)

    def get_bug_for_external_issue(self, application_id: str, bug_id: str) -> dict[str, Any] | None:
        with self.engine.connect() as connection:
            row = connection.execute(select(
                bugs, applications.c.name.label("application_name"),
            ).join(applications, applications.c.id == bugs.c.application_id).where(
                bugs.c.id == bug_id, bugs.c.application_id == application_id,
            )).mappings().first()
        return self._date_values(row) if row else None

    def list_jira_mappings(self, *, limit: int = 50, provider: str | None = None) -> list[dict[str, Any]]:
        with self.engine.connect() as connection:
            statement = select(
                jira_issue_mappings.c.provider,
                jira_issue_mappings.c.application_id, jira_issue_mappings.c.bug_id,
                jira_issue_mappings.c.project_key, jira_issue_mappings.c.issue_key,
                jira_issue_mappings.c.browse_url, jira_issue_mappings.c.state,
                jira_issue_mappings.c.last_error, jira_issue_mappings.c.updated_at,
            )
            if provider:
                statement = statement.where(jira_issue_mappings.c.provider == provider)
            rows = connection.execute(statement.order_by(
                jira_issue_mappings.c.updated_at.desc(),
            ).limit(limit)).mappings().all()
        return [self._date_values(row) for row in rows]

    def _get_bug(self, connection, bug_id: str) -> dict[str, Any] | None:
        row = connection.execute(select(bugs).where(bugs.c.id == bug_id)).mappings().first()
        if row is None:
            return None
        item = self._date_values(row)
        item["occurrences"] = self._occurrence_rows(connection, bug_id)
        item["timeline"] = self._event_rows(connection, bug_id)
        item["verifications"] = self._verification_rows(connection, bug_id)
        return item

    @staticmethod
    def _occurrence_rows(connection, bug_id: str) -> list[dict[str, Any]]:
        rows = connection.execute(select(bug_occurrences).where(
            bug_occurrences.c.bug_id == bug_id,
        ).order_by(bug_occurrences.c.observed_at, bug_occurrences.c.id)).mappings().all()
        return [RunStore._date_values(row) for row in rows]

    @staticmethod
    def _event_rows(connection, bug_id: str) -> list[dict[str, Any]]:
        rows = connection.execute(select(bug_events).where(
            bug_events.c.bug_id == bug_id,
        ).order_by(bug_events.c.created_at, bug_events.c.id)).mappings().all()
        return [RunStore._date_values(row) for row in rows]

    @staticmethod
    def _verification_rows(connection, bug_id: str) -> list[dict[str, Any]]:
        rows = connection.execute(select(bug_verifications).where(
            bug_verifications.c.bug_id == bug_id,
        ).order_by(bug_verifications.c.started_at, bug_verifications.c.id)).mappings().all()
        return [RunStore._date_values(row) for row in rows]

    @staticmethod
    def is_terminal(status: str) -> bool:
        return status in _TERMINAL_STATUSES


def _parse_date(value: Any) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed


def _validate_schedule_values(interval_seconds: int, timezone: str) -> None:
    if (isinstance(interval_seconds, bool) or not isinstance(interval_seconds, int)
            or not 60 <= interval_seconds <= 2_592_000):
        raise ValueError("Schedule interval must be from 60 to 2592000 seconds")
    if not isinstance(timezone, str) or not timezone.strip() or len(timezone) > 80:
        raise ValueError("Schedule timezone must be a valid IANA time zone")
    try:
        ZoneInfo(timezone)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("Schedule timezone must be a valid IANA time zone") from exc


def _normalize(value: Any) -> str:
    text = re.sub(r"\s+", " ", str(value or "").strip().casefold())
    text = re.sub(r"\b[0-9a-f]{8}-[0-9a-f-]{27,}\b", "<id>", text)
    return text


def bug_fingerprint(report: Mapping[str, Any]) -> str:
    """Build a versioned identity from symptom, oracle and affected routes."""
    paths = sorted({
        _normalize(urlsplit(str(path)).path or str(path)).rstrip("/") or "/"
        for path in (report.get("affected_paths") or [])
    })
    symptom = report.get("symptom_signature") or report.get("title")
    identity = {
        "version": _FINGERPRINT_VERSION,
        "category": _normalize(report.get("category")),
        "oracle_id": _normalize(report.get("oracle_id")),
        "symptom": _normalize(symptom),
        "paths": paths,
    }
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _higher_severity(left: str, right: str) -> str:
    order = {"P0": 0, "P1": 1, "P2": 2, "P3": 3}
    return min((left, right), key=lambda value: order.get(value, 4))


def _conflict_safe_insert(connection, table):
    if connection.dialect.name == "postgresql":
        from sqlalchemy.dialects.postgresql import insert
    elif connection.dialect.name == "sqlite":
        from sqlalchemy.dialects.sqlite import insert
    else:
        return table.insert()
    if table.name == "bugs":
        return insert(table).on_conflict_do_nothing(
            index_elements=[table.c.application_id, table.c.fingerprint],
        )
    if table.name == "bug_occurrences":
        return insert(table).on_conflict_do_nothing(
            index_elements=[table.c.bug_id, table.c.run_id],
        )
    if table.name == "qa_runs":
        return insert(table).on_conflict_do_nothing(index_elements=[table.c.run_id])
    if table.name == "surface_snapshots":
        return insert(table).on_conflict_do_nothing(
            index_elements=[table.c.application_id, table.c.run_id, table.c.surface_key],
        )
    if table.name == "test_plan_snapshots":
        return insert(table).on_conflict_do_nothing(index_elements=[table.c.run_id])
    if table.name == "run_jobs":
        return insert(table).on_conflict_do_nothing(index_elements=[table.c.trigger_key])
    if table.name == "integration_outbox":
        return insert(table).on_conflict_do_nothing(index_elements=[table.c.dedupe_key])
    if table.name == "jira_issue_mappings":
        return insert(table).on_conflict_do_nothing(
            index_elements=[table.c.provider, table.c.application_id, table.c.bug_id],
        )
    if table.name == "integration_webhook_events":
        return insert(table).on_conflict_do_nothing(
            index_elements=[table.c.provider, table.c.delivery_id],
        )
    return insert(table)
