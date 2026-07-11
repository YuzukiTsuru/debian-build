from __future__ import annotations

import fcntl
import hashlib
import json
import os
import shutil
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from rootfs_builder import __version__
from rootfs_builder.archive import sha256_file
from rootfs_builder.config import BuildConfig


def bootstrap_cache_key(config: BuildConfig) -> str:
    # Kept local to avoid importing the bootstrap module back into the cache
    # layer and creating a module cycle.
    effective_packages = tuple(dict.fromkeys(("apt", *config.packages.base)))
    inputs = {
        "builder_version": __version__,
        "distribution": config.distribution,
        "suite": config.suite,
        "architecture": config.architecture,
        "mirror": config.effective_mirror,
        "components": config.components,
        "keyring_sha256": sha256_file(config.keyring) if config.keyring.is_file() else None,
        "variant": config.variant,
        "snapshot": config.snapshot.compact_timestamp if config.snapshot else None,
        "apt": {
            "retries": config.apt.retries,
            "proxy": config.apt.proxy,
            "extra_options": config.apt.extra_options,
        },
        "packages": effective_packages,
        "format": config.output.format,
        "compression_level": config.output.compression_level,
        "source_date_epoch": config.output.source_date_epoch,
    }
    return hashlib.sha256(
        json.dumps(inputs, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


@contextmanager
def cache_lock(directory: Path, key: str) -> Iterator[None]:
    directory.mkdir(parents=True, exist_ok=True)
    lock_path = directory / f"{key}.lock"
    with lock_path.open("a+") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def cache_paths(config: BuildConfig, key: str) -> tuple[Path, Path]:
    archive = config.output.cache_directory / f"{key}.{config.output.format}"
    return archive, config.output.cache_directory / f"{key}.sha256"


def restore(config: BuildConfig, key: str, destination: Path) -> bool:
    archive, checksum_path = cache_paths(config, key)
    if not archive.is_file() or not checksum_path.is_file():
        return False
    expected = checksum_path.read_text(encoding="ascii").strip()
    if len(expected) != 64 or sha256_file(archive) != expected:
        archive.unlink(missing_ok=True)
        checksum_path.unlink(missing_ok=True)
        return False
    shutil.copyfile(archive, destination)
    return True


def store(config: BuildConfig, key: str, source: Path) -> None:
    archive, checksum_path = cache_paths(config, key)
    archive.parent.mkdir(parents=True, exist_ok=True)
    temp_archive = archive.with_name(f".{archive.name}.{os.getpid()}.tmp")
    temp_checksum = checksum_path.with_name(f".{checksum_path.name}.{os.getpid()}.tmp")
    shutil.copyfile(source, temp_archive)
    temp_checksum.write_text(sha256_file(temp_archive) + "\n", encoding="ascii")
    os.replace(temp_archive, archive)
    os.replace(temp_checksum, checksum_path)
