"""Create an atomic PostgreSQL custom-format backup without exposing credentials."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit


def _connection_environment(database_url: str) -> tuple[str, dict[str, str]]:
    parsed = urlsplit(database_url)
    if parsed.scheme not in {"postgres", "postgresql", "postgresql+psycopg"}:
        raise ValueError("A PostgreSQL database URL is required")
    database = unquote(parsed.path.lstrip("/"))
    if not database:
        raise ValueError("The database URL must name a database")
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
    return database, env


def create_backup(output: Path, database_url: str, *, force: bool = False) -> Path:
    if not database_url:
        raise ValueError("Set OCULUS_DATABASE_URL or provide --database-url")
    database, env = _connection_environment(database_url)
    pg_dump = shutil.which("pg_dump")
    if pg_dump is None:
        raise RuntimeError("pg_dump was not found on PATH")
    output = output.expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists() and not force:
        raise FileExistsError("Backup already exists. Use --force to replace it.")
    descriptor, temporary_name = tempfile.mkstemp(prefix=f".{output.name}.", suffix=".partial", dir=output.parent)
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        completed = subprocess.run(
            [pg_dump, "--format=custom", "--no-owner", "--no-privileges", "--file", str(temporary), "--dbname", database],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False,
        )
        if completed.returncode != 0:
            raise RuntimeError(f"pg_dump failed with exit code {completed.returncode}")
        with temporary.open("rb") as stream:
            valid_header = stream.read(5) == b"PGDMP"
        if temporary.stat().st_size < 5 or not valid_header:
            raise RuntimeError("pg_dump output did not have a valid custom-format header")
        with temporary.open("r+b") as stream:
            os.fsync(stream.fileno())
        if force:
            os.replace(temporary, output)
        else:
            # A hard-link creation is atomic and fails if another process created output.
            # Windows may deny hard links in restricted directories, but its rename
            # operation is atomic and likewise refuses to replace an existing target.
            try:
                os.link(temporary, output)
            except OSError:
                if os.name != "nt":
                    raise
                os.rename(temporary, output)
            temporary.unlink(missing_ok=True)
        return output
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", required=True, type=Path, help="Destination .dump file")
    parser.add_argument("--database-url", default=os.getenv("OCULUS_DATABASE_URL", ""))
    parser.add_argument("--force", action="store_true", help="Atomically replace an existing backup")
    args = parser.parse_args(argv)
    try:
        path = create_backup(args.output, args.database_url, force=args.force)
    except (ValueError, RuntimeError, FileExistsError, OSError) as exc:
        print(f"Backup failed: {exc}", file=sys.stderr)
        return 1
    print(f"PostgreSQL backup created at {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
