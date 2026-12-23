"""Restore a custom-format backup into a dedicated disposable database for verification."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit, urlunsplit

_SAFE_DATABASE_PREFIX = "oculus_restore_check_"


def _connection_environment(database_url: str) -> tuple[dict[str, str], str]:
    parsed = urlsplit(database_url)
    if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("A PostgreSQL database URL is required")
    env = os.environ.copy()
    if parsed.hostname:
        env["PGHOST"] = parsed.hostname
    if parsed.port:
        env["PGPORT"] = str(parsed.port)
    if parsed.username:
        env["PGUSER"] = unquote(parsed.username)
    if parsed.password:
        env["PGPASSWORD"] = unquote(parsed.password)
    query = parse_qs(parsed.query)
    for key, variable in (("sslmode", "PGSSLMODE"), ("sslcert", "PGSSLCERT"), ("sslkey", "PGSSLKEY"), ("sslrootcert", "PGSSLROOTCERT")):
        if query.get(key):
            env[variable] = query[key][-1]
    return env, parsed.hostname or ""


def restore_check(backup: Path, database: str, database_url: str, *, confirm_disposable: bool) -> None:
    if (
        not confirm_disposable
        or not re.fullmatch(r"oculus_restore_check_[A-Za-z0-9_]{1,48}", database)
    ):
        raise ValueError(f"Restore target must start with {_SAFE_DATABASE_PREFIX} and require --confirm-disposable")
    if not database_url:
        raise ValueError("Set OCULUS_DATABASE_URL or provide --database-url")
    backup = backup.expanduser().resolve(strict=True)
    if not backup.is_file():
        raise ValueError("Backup path must be a file")
    with backup.open("rb") as stream:
        if stream.read(5) != b"PGDMP":
            raise ValueError("Backup is not a PostgreSQL custom-format dump")
    env, host = _connection_environment(database_url)
    pg_restore = shutil.which("pg_restore")
    if pg_restore is None:
        raise RuntimeError("pg_restore was not found on PATH")
    psql = shutil.which("psql")
    if psql is None:
        raise RuntimeError("psql was not found on PATH")
    empty_check = subprocess.run(
        [psql, "--no-psqlrc", "--no-password", "--quiet", "--tuples-only", "--no-align",
         "--host", host, "--dbname", database,
         "--command", "SELECT COUNT(*) FROM pg_catalog.pg_tables WHERE schemaname = 'public'"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
    )
    if empty_check.returncode != 0:
        raise RuntimeError("Could not verify that the disposable restore database is accessible")
    if empty_check.stdout.strip() != "0":
        raise ValueError("Restore target must be an empty database with no public tables")
    command = [pg_restore, "--list", str(backup)]
    listed = subprocess.run(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if listed.returncode != 0:
        raise RuntimeError("pg_restore could not read the backup archive")
    command = [
        pg_restore, "--no-owner", "--no-privileges", "--exit-on-error", "--single-transaction",
        "--host", host, "--dbname", database, str(backup),
    ]
    restored = subprocess.run(command, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if restored.returncode != 0:
        raise RuntimeError(f"pg_restore failed with exit code {restored.returncode}; target was not dropped")
    target_url_parts = urlsplit(database_url)
    migration_env = env.copy()
    migration_env["OCULUS_DATABASE_URL"] = urlunsplit(target_url_parts._replace(path=f"/{database}"))
    repository_root = Path(__file__).resolve().parents[1]
    migrated = subprocess.run(
        [sys.executable, "-m", "alembic", "-c", str(repository_root / "alembic.ini"), "upgrade", "head"],
        cwd=repository_root, env=migration_env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
    )
    if migrated.returncode != 0:
        raise RuntimeError(f"Alembic migration upgrade failed with exit code {migrated.returncode}")
    integrity = subprocess.run(
        [psql, "--no-psqlrc", "--no-password", "--quiet", "--tuples-only", "--no-align",
         "--host", host, "--dbname", database,
         "--command", "SELECT (SELECT COUNT(*) FROM information_schema.tables WHERE table_schema = 'public' AND table_name IN ('applications', 'qa_runs', 'bugs', 'bug_verifications', 'integration_outbox')) || ':' || (SELECT version_num FROM alembic_version LIMIT 1)"],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, check=False,
    )
    parts = integrity.stdout.strip().split(":", 1)
    if integrity.returncode != 0 or len(parts) != 2 or parts[0] != "5" or not parts[1]:
        raise RuntimeError("Restored database failed required Oculus schema integrity checks")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("backup", type=Path)
    parser.add_argument("--database", required=True, help=f"Existing disposable DB beginning with {_SAFE_DATABASE_PREFIX}")
    parser.add_argument("--database-url", default=os.getenv("OCULUS_DATABASE_URL", ""))
    parser.add_argument("--confirm-disposable", action="store_true", help="Confirm this existing database is disposable and may be populated")
    args = parser.parse_args(argv)
    try:
        restore_check(args.backup, args.database, args.database_url, confirm_disposable=args.confirm_disposable)
    except (ValueError, RuntimeError, OSError) as exc:
        print(f"Restore check failed: {exc}", file=sys.stderr)
        return 1
    print(f"Backup restored successfully into disposable database {args.database}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
