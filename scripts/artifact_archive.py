"""Create and verify safe archives of Oculus artifact directories."""

from __future__ import annotations

import argparse
import os
import shutil
import stat
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


def _relative_members(source: Path) -> list[tuple[Path, str]]:
    members: list[tuple[Path, str]] = []
    for current, directories, filenames in os.walk(source, followlinks=False):
        current_path = Path(current)
        for name in sorted(directories + filenames):
            path = current_path / name
            info = path.lstat()
            if not (stat.S_ISDIR(info.st_mode) or stat.S_ISREG(info.st_mode)):
                raise ValueError(f"Artifact tree contains a symlink or special file: {path.name}")
            relative = path.relative_to(source).as_posix()
            pure = PurePosixPath(relative)
            if pure.is_absolute() or any(part in {"", ".", ".."} for part in pure.parts):
                raise ValueError("Artifact tree contains an unsafe relative path")
            members.append((path, relative))
    return members


def create_archive(source: Path, archive: Path, *, force: bool = False) -> Path:
    source = source.expanduser()
    if source.is_symlink():
        raise ValueError("Artifact source must not be a symlink")
    source = source.expanduser().resolve(strict=True)
    if not source.is_dir():
        raise ValueError("Artifact source must be a directory")
    archive = archive.expanduser().resolve()
    try:
        archive.relative_to(source)
    except ValueError:
        pass
    else:
        raise ValueError("Archive destination must be outside the artifact source directory")
    if archive.exists() and not force:
        raise FileExistsError("Archive already exists. Use --force to replace it.")
    members = _relative_members(source)
    archive.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{archive.name}.", suffix=".partial", dir=archive.parent
    )
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with tarfile.open(temporary, mode="w:gz") as bundle:
            for path, relative in members:
                bundle.add(path, arcname=relative, recursive=False)
        with temporary.open("r+b") as stream:
            os.fsync(stream.fileno())
        if force:
            os.replace(temporary, archive)
        else:
            try:
                os.link(temporary, archive)
            except OSError:
                if os.name != "nt":
                    raise
                os.rename(temporary, archive)
            temporary.unlink(missing_ok=True)
        return archive
    finally:
        temporary.unlink(missing_ok=True)


def _validated_members(bundle: tarfile.TarFile) -> list[tarfile.TarInfo]:
    members = bundle.getmembers()
    seen: set[str] = set()
    for member in members:
        name = member.name
        path = PurePosixPath(name)
        if path.is_absolute() or not path.parts or any(part in {"", ".", ".."} for part in path.parts):
            raise ValueError("Archive contains an unsafe path")
        normalized = path.as_posix()
        if normalized in seen:
            raise ValueError("Archive contains duplicate paths")
        seen.add(normalized)
        if not (member.isdir() or member.isfile()):
            raise ValueError("Archive contains a symlink or special file")
        if member.size < 0:
            raise ValueError("Archive contains an invalid file size")
    for name in seen:
        path = PurePosixPath(name)
        for parent in path.parents:
            parent_name = parent.as_posix()
            if parent_name != "." and parent_name in seen:
                parent_member = next(item for item in members if item.name == parent_name)
                if not parent_member.isdir():
                    raise ValueError("Archive has a file used as a parent directory")
    return members


def restore_check(archive: Path, destination: Path) -> Path:
    archive = archive.expanduser()
    if archive.is_symlink():
        raise ValueError("Archive path must not be a symlink")
    archive = archive.resolve(strict=True)
    if not archive.is_file():
        raise ValueError("Archive path must be a regular file")
    destination = destination.expanduser()
    if destination.is_symlink():
        raise ValueError("Restore destination must not be a symlink")
    destination = destination.resolve()
    if destination.exists():
        if destination.is_symlink() or not destination.is_dir():
            raise ValueError("Restore destination must be a directory")
        if any(destination.iterdir()):
            raise ValueError("Restore destination must be empty")
    else:
        destination.mkdir(parents=True)
    try:
        with tarfile.open(archive, mode="r:gz") as bundle:
            members = _validated_members(bundle)
            # Read every regular member before writing anything so truncation or CRC errors
            # are detected before the destination is populated.
            for member in members:
                if member.isfile():
                    stream = bundle.extractfile(member)
                    if stream is None:
                        raise ValueError("Archive contains an unreadable file")
                    with stream:
                        shutil.copyfileobj(stream, _NullWriter())
            for member in members:
                target = destination.joinpath(*PurePosixPath(member.name).parts)
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if member.isdir():
                    target.mkdir(mode=0o700, exist_ok=True)
                    continue
                stream = bundle.extractfile(member)
                if stream is None:
                    raise ValueError("Archive contains an unreadable file")
                with stream, target.open("xb") as output:
                    shutil.copyfileobj(stream, output)
                target.chmod(0o600)
    except (tarfile.TarError, OSError) as exc:
        raise ValueError("Could not safely verify and restore artifact archive") from exc
    return destination


class _NullWriter:
    def write(self, data: bytes) -> int:
        return len(data)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    backup = commands.add_parser("backup", help="Create a compressed artifact archive")
    backup.add_argument("--source", required=True, type=Path)
    backup.add_argument("--archive", required=True, type=Path)
    backup.add_argument("--force", action="store_true")
    verify = commands.add_parser("restore-check", help="Restore into an empty disposable directory")
    verify.add_argument("--archive", required=True, type=Path)
    verify.add_argument("--destination", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "backup":
            result = create_archive(args.source, args.archive, force=args.force)
            print(f"Artifact archive created at {result}")
        else:
            result = restore_check(args.archive, args.destination)
            print(f"Artifact archive restored and verified at {result}")
    except (ValueError, RuntimeError, FileExistsError, OSError) as exc:
        print(f"Artifact archive operation failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
