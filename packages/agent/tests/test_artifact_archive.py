from __future__ import annotations

import io
import os
import tarfile

import pytest

from scripts import artifact_archive


def test_archive_and_restore_check_round_trip_nested_artifacts(tmp_path):
    source = tmp_path / "source"
    (source / "runs" / "run-1").mkdir(parents=True)
    (source / "runs" / "run-1" / "report.json").write_text('{"ok": true}', encoding="utf-8")
    (source / "empty").mkdir()
    archive = tmp_path / "artifacts.tar.gz"

    assert artifact_archive.create_archive(source, archive) == archive.resolve()
    destination = tmp_path / "restore"
    assert artifact_archive.restore_check(archive, destination) == destination.resolve()
    assert (destination / "runs" / "run-1" / "report.json").read_text(encoding="utf-8") == '{"ok": true}'
    assert (destination / "empty").is_dir()
    if os.name != "nt":
        assert (destination / "runs" / "run-1" / "report.json").stat().st_mode & 0o777 == 0o600


def test_backup_refuses_overwrite_and_force_replaces(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "file.txt").write_text("new", encoding="utf-8")
    archive = tmp_path / "artifacts.tar.gz"
    archive.write_bytes(b"old")

    with pytest.raises(FileExistsError):
        artifact_archive.create_archive(source, archive)
    artifact_archive.create_archive(source, archive, force=True)
    restored = tmp_path / "restored"
    artifact_archive.restore_check(archive, restored)
    assert (restored / "file.txt").read_text(encoding="utf-8") == "new"


def test_backup_rejects_symlinks_and_archive_inside_source(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "inside.txt").write_text("safe", encoding="utf-8")
    with pytest.raises(ValueError, match="outside"):
        artifact_archive.create_archive(source, source / "backup.tar.gz")
    link = source / "link"
    try:
        link.symlink_to(source / "inside.txt")
    except OSError:
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(ValueError, match="symlink or special"):
        artifact_archive.create_archive(source, tmp_path / "backup.tar.gz")


@pytest.mark.parametrize("member_name", ["../outside.txt", "/absolute.txt", "a/../../escape"])
def test_restore_rejects_unsafe_paths_without_writing(tmp_path, member_name):
    archive = tmp_path / "bad.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        data = b"unsafe"
        member = tarfile.TarInfo(member_name)
        member.size = len(data)
        bundle.addfile(member, io.BytesIO(data))
    destination = tmp_path / "restore"

    with pytest.raises(ValueError, match="unsafe path"):
        artifact_archive.restore_check(archive, destination)
    assert list(destination.iterdir()) == []
    assert not (tmp_path / "outside.txt").exists()


def test_restore_rejects_links_special_files_and_nonempty_destinations(tmp_path):
    archive = tmp_path / "link.tar.gz"
    with tarfile.open(archive, "w:gz") as bundle:
        member = tarfile.TarInfo("link")
        member.type = tarfile.SYMTYPE
        member.linkname = "../../outside"
        bundle.addfile(member)
    destination = tmp_path / "restore"
    destination.mkdir()
    (destination / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="empty"):
        artifact_archive.restore_check(archive, destination)
    assert (destination / "keep.txt").read_text(encoding="utf-8") == "keep"

    destination2 = tmp_path / "restore2"
    with pytest.raises(ValueError, match="symlink or special"):
        artifact_archive.restore_check(archive, destination2)
    assert list(destination2.iterdir()) == []


def test_restore_rejects_symlink_archive_and_destination(tmp_path):
    archive = tmp_path / "archive.tar.gz"
    archive.write_bytes(b"not used")
    archive_link = tmp_path / "archive-link.tar.gz"
    destination = tmp_path / "destination"
    try:
        archive_link.symlink_to(archive)
        destination.symlink_to(tmp_path, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation is unavailable")
    with pytest.raises(ValueError, match="symlink"):
        artifact_archive.restore_check(archive_link, tmp_path / "restore")
    with pytest.raises(ValueError, match="symlink"):
        artifact_archive.restore_check(archive, destination)


def test_restore_rejects_invalid_archive_without_populating_destination(tmp_path):
    archive = tmp_path / "invalid.tar.gz"
    archive.write_bytes(b"invalid")
    destination = tmp_path / "restore"

    with pytest.raises(ValueError, match="safely verify"):
        artifact_archive.restore_check(archive, destination)
    assert list(destination.iterdir()) == []
