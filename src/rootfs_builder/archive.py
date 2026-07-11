from __future__ import annotations

import hashlib
import os
import subprocess
import tarfile
from contextlib import contextmanager
from pathlib import Path, PurePosixPath
from typing import BinaryIO, Iterator

from rootfs_builder.command import run_pipeline
from rootfs_builder.errors import ArchiveError, CommandError


def archive_format(path: Path) -> str:
    name = path.name
    if name.endswith(".tar.zst"):
        return "tar.zst"
    if name.endswith(".tar.xz"):
        return "tar.xz"
    raise ArchiveError(f"unsupported archive suffix: {path}; expected .tar.zst or .tar.xz")


def compressor(format_name: str, level: int) -> list[str]:
    if format_name == "tar.zst":
        return ["zstd", "-q", "-T0", f"-{level}", "-c"]
    if format_name == "tar.xz":
        return ["xz", "-T0", f"-{level}", "-c"]
    raise ArchiveError(f"unsupported archive format: {format_name}")


def tar_extract_args(archive: Path, destination: Path) -> list[str]:
    format_name = archive_format(archive)
    compression = "--zstd" if format_name == "tar.zst" else "--xz"
    return [
        "tar",
        compression,
        "--extract",
        "--file",
        str(archive),
        "--directory",
        str(destination),
        "--numeric-owner",
        "--same-owner",
        "--same-permissions",
        "--xattrs",
        "--acls",
        # Unprivileged user namespaces cannot create device nodes. They are
        # hidden by a /dev bind mount during chroot and recreated by devtmpfs
        # when the target boots, so static archive nodes are intentionally
        # omitted from customized archives and filesystem images.
        "--exclude=./dev/*",
    ]


def tar_create_args(root: Path, source_date_epoch: int | None = None) -> list[str]:
    command = [
        "tar",
        "--create",
        "--file=-",
        "--directory",
        str(root),
        "--sort=name",
        "--numeric-owner",
        "--xattrs",
        "--acls",
        "--format=posix",
        "--pax-option=delete=atime,delete=ctime",
    ]
    if source_date_epoch is not None:
        command.append(f"--mtime=@{source_date_epoch}")
    command.append(".")
    return command


def create_archive(
    root: Path,
    output: Path,
    *,
    format_name: str,
    compression_level: int,
    source_date_epoch: int | None,
    log=None,
) -> None:
    run_pipeline(
        tar_create_args(root, source_date_epoch),
        compressor(format_name, compression_level),
        output,
        log=log,
    )


@contextmanager
def _tar_stream(path: Path) -> Iterator[tarfile.TarFile]:
    format_name = archive_format(path)
    process: subprocess.Popen[bytes] | None = None
    stream: BinaryIO
    if format_name == "tar.zst":
        process = subprocess.Popen(
            ["zstd", "-q", "-d", "-c", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        if process.stdout is None:
            raise ArchiveError("could not open zstd stream")
        stream = process.stdout
        mode = "r|"
    else:
        stream = path.open("rb")
        mode = "r|xz"
    try:
        with tarfile.open(fileobj=stream, mode=mode) as archive:
            yield archive
    except (tarfile.TarError, OSError) as exc:
        raise ArchiveError(f"cannot read archive {path}: {exc}") from exc
    finally:
        stream.close()
        if process:
            stderr = process.stderr.read() if process.stderr else b""
            if process.stderr:
                process.stderr.close()
            returncode = process.wait()
            if returncode:
                raise ArchiveError(
                    f"zstd could not decompress {path}: {stderr.decode(errors='replace').strip()}"
                )


def _normalize_member(name: str) -> PurePosixPath:
    while name.startswith("./"):
        name = name[2:]
    path = PurePosixPath(name)
    if not name or name == ".":
        return PurePosixPath(".")
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise ArchiveError(f"unsafe archive member path: {name!r}")
    return path


def _validate_link(member_path: PurePosixPath, target: str, *, hardlink: bool) -> None:
    if "\x00" in target:
        raise ArchiveError(f"NUL byte in link target for {member_path}")
    target_path = PurePosixPath(target)
    if hardlink or target_path.is_absolute():
        parts = target_path.parts[1:] if target_path.is_absolute() else target_path.parts
    else:
        parts = member_path.parent.parts + target_path.parts
    depth = 0
    for part in parts:
        if part in {"", ".", "/"}:
            continue
        if part == "..":
            depth -= 1
            if depth < 0:
                raise ArchiveError(
                    f"link target escapes rootfs: {member_path} -> {target}"
                )
        else:
            depth += 1


def validate_archive(path: Path) -> dict[str, object]:
    if not path.is_file():
        raise ArchiveError(f"archive does not exist: {path}")
    count = 0
    total_size = 0
    found_status = False
    found_os_release = False
    seen: set[PurePosixPath] = set()
    symlinks: set[PurePosixPath] = set()
    with _tar_stream(path) as archive:
        for member in archive:
            count += 1
            if count > 2_000_000:
                raise ArchiveError("archive contains too many entries")
            member_path = _normalize_member(member.name)
            if member_path != PurePosixPath("."):
                if member_path in seen:
                    raise ArchiveError(f"duplicate archive member path: {member_path}")
                seen.add(member_path)
                parent = member_path.parent
                while parent != PurePosixPath("."):
                    if parent in symlinks:
                        raise ArchiveError(
                            "archive member traverses an earlier symlink: "
                            f"{member_path} through {parent}"
                        )
                    parent = parent.parent
            total_size += max(member.size, 0)
            if total_size > 256 * 1024**3:
                raise ArchiveError("archive expands beyond the 256 GiB safety limit")
            normalized = str(member_path)
            found_status |= normalized == "var/lib/dpkg/status"
            found_os_release |= normalized in {"etc/os-release", "usr/lib/os-release"}
            if member.issym():
                _validate_link(member_path, member.linkname, hardlink=False)
                symlinks.add(member_path)
            elif member.islnk():
                _validate_link(member_path, member.linkname, hardlink=True)
    if not found_status:
        raise ArchiveError("archive is not a Debian-family rootfs: var/lib/dpkg/status is missing")
    if not found_os_release:
        raise ArchiveError("archive is not a Debian-family rootfs: os-release is missing")
    return {"entries": count, "expanded_size": total_size}


def extract_member(path: Path, wanted: set[str], limit: int = 32 * 1024**2) -> bytes | None:
    normalized_wanted = {str(_normalize_member(name)) for name in wanted}
    result: bytes | None = None
    with _tar_stream(path) as archive:
        for member in archive:
            name = str(_normalize_member(member.name))
            if result is not None or name not in normalized_wanted or not member.isfile():
                continue
            if member.size > limit:
                raise ArchiveError(f"archive member is unexpectedly large: {member.name}")
            stream = archive.extractfile(member)
            result = stream.read(limit + 1) if stream else None
        # Drain the streaming archive instead of returning immediately. Closing
        # zstd's stdout early makes a valid decompressor exit with SIGPIPE and
        # is indistinguishable from a corrupt archive at the process boundary.
    return result


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
