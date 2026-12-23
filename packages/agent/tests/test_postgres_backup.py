from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import postgres_backup, postgres_restore_check

DATABASE_URL = "postgresql+psycopg://oculus:private-password@db.example:5433/oculus?sslmode=require"


def test_backup_uses_custom_format_atomic_output_and_keeps_secret_out_of_command(tmp_path, monkeypatch):
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        Path(command[command.index("--file") + 1]).write_bytes(b"PGDMPfake dump")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(postgres_backup.shutil, "which", lambda _name: "pg_dump.exe")
    monkeypatch.setattr(postgres_backup.subprocess, "run", fake_run)
    destination = tmp_path / "oculus.dump"

    result = postgres_backup.create_backup(destination, DATABASE_URL)

    assert result == destination.resolve()
    command, kwargs = calls[0]
    assert "--format=custom" in command
    assert command[-2:] == ["--dbname", "oculus"]
    assert "private-password" not in " ".join(command)
    assert kwargs["env"]["PGPASSWORD"] == "private-password"
    assert kwargs["env"]["PGPORT"] == "5433"
    assert kwargs["env"]["PGSSLMODE"] == "require"
    assert destination.read_bytes().startswith(b"PGDMP")
    assert list(tmp_path.glob("*.partial")) == []


def test_backup_refuses_overwrite_and_force_replaces_atomically(tmp_path, monkeypatch):
    destination = tmp_path / "backup.dump"
    destination.write_bytes(b"previous")
    monkeypatch.setattr(postgres_backup.shutil, "which", lambda _name: "pg_dump")

    with pytest.raises(FileExistsError):
        postgres_backup.create_backup(destination, DATABASE_URL)

    def fake_run(command, **kwargs):
        Path(command[command.index("--file") + 1]).write_bytes(b"PGDMPnew")
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(postgres_backup.subprocess, "run", fake_run)
    postgres_backup.create_backup(destination, DATABASE_URL, force=True)
    assert destination.read_bytes() == b"PGDMPnew"


def test_backup_failure_does_not_leave_partial_or_expose_connection_secret(tmp_path, monkeypatch):
    monkeypatch.setattr(postgres_backup.shutil, "which", lambda _name: "pg_dump")
    monkeypatch.setattr(postgres_backup.subprocess, "run", lambda *_args, **_kwargs: SimpleNamespace(returncode=2))
    destination = tmp_path / "failed.dump"

    with pytest.raises(RuntimeError, match="exit code 2") as caught:
        postgres_backup.create_backup(destination, DATABASE_URL)

    assert "private-password" not in str(caught.value)
    assert not destination.exists()
    assert not list(tmp_path.glob("*.partial"))


@pytest.mark.parametrize("database", ["oculus", "postgres"])
def test_restore_requires_explicit_disposable_target_prefix(tmp_path, monkeypatch, database):
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"PGDMPcontents")

    with pytest.raises(ValueError, match="disposable"):
        postgres_restore_check.restore_check(
            backup, database, DATABASE_URL, confirm_disposable=True,
        )


def test_restore_check_validates_archive_and_only_restores_to_named_database(tmp_path, monkeypatch):
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"PGDMPcontents")
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        if Path(command[0]).name.startswith("psql"):
            output = "0\n" if len(calls) == 1 else "5:0009_external_verification_jobs\n"
            return SimpleNamespace(returncode=0, stdout=output)
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(postgres_restore_check.shutil, "which", lambda name: "psql.exe" if name == "psql" else "pg_restore.exe")
    monkeypatch.setattr(postgres_restore_check.subprocess, "run", fake_run)

    postgres_restore_check.restore_check(
        backup, "oculus_restore_check_20261216", DATABASE_URL, confirm_disposable=True,
    )

    restore_command = next(command for command, _kwargs in calls if "--single-transaction" in command)
    assert "--single-transaction" in restore_command
    assert "--clean" not in restore_command
    assert "--create" not in restore_command
    assert restore_command[restore_command.index("--dbname") + 1] == "oculus_restore_check_20261216"
    assert "private-password" not in " ".join(restore_command)
    assert calls[-1][0][0] == "psql.exe"
    assert calls[-1][1]["env"]["PGPASSWORD"] == "private-password"
    migration_call = next(command for command, _kwargs in calls if "alembic" in command)
    assert migration_call[-2:] == ["upgrade", "head"]
    assert "private-password" not in " ".join(migration_call)
    assert next(kwargs for command, kwargs in calls if "alembic" in command)["env"]["OCULUS_DATABASE_URL"].endswith("/oculus_restore_check_20261216?sslmode=require")


def test_restore_check_refuses_nonempty_disposable_database_before_restore(tmp_path, monkeypatch):
    backup = tmp_path / "backup.dump"
    backup.write_bytes(b"PGDMPcontents")
    calls = []

    def fake_run(command, **kwargs):
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout="2\n")

    monkeypatch.setattr(postgres_restore_check.shutil, "which", lambda name: f"{name}.exe")
    monkeypatch.setattr(postgres_restore_check.subprocess, "run", fake_run)
    with pytest.raises(ValueError, match="empty database"):
        postgres_restore_check.restore_check(
            backup, "oculus_restore_check_local", DATABASE_URL, confirm_disposable=True,
        )
    assert len(calls) == 1
    assert "pg_restore" not in calls[0][0]


def test_restore_check_rejects_non_custom_dump(tmp_path):
    backup = tmp_path / "plain.sql"
    backup.write_text("DROP DATABASE oculus;", encoding="utf-8")

    with pytest.raises(ValueError, match="custom-format"):
        postgres_restore_check.restore_check(
            backup, "oculus_restore_check_local", DATABASE_URL, confirm_disposable=True,
        )
