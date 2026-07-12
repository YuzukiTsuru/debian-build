from __future__ import annotations

import json
import math
import os
import shutil
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from builder import __version__
from builder.artifacts.archive import sha256_file
from builder.core.command import run
from builder.core.config import BuildConfig
from builder.artifacts.metadata import artifact_log_path, sidecar_path


MIB = 1024**2


def estimate_image_size(rootfs: Path, config: BuildConfig, log) -> tuple[int, int]:
    result = run(
        ["du", "--summarize", "--block-size=1", "--apparent-size", str(rootfs)],
        log=log,
        capture=True,
    )
    try:
        used = int((result.stdout or "").split()[0])
    except (IndexError, ValueError) as exc:
        raise RuntimeError("could not determine rootfs size") from exc
    image = config.output.image
    if image.size is not None:
        size = image.size
    else:
        # Account for directory/inode/ext4 metadata in addition to the desired
        # free space. Round to MiB so mke2fs receives a stable geometry.
        size = max(image.minimum_size, math.ceil(used * 1.20) + image.free_space)
        size = math.ceil(size / MIB) * MIB
    return used, size


def filesystem_uuid(config: BuildConfig) -> str:
    if config.output.image.uuid:
        return config.output.image.uuid
    return str(
        uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"rootfs-builder:{config.distribution}:{config.suite}:"
            f"{config.architecture}:{config.device.name}:{config.output.image.label}",
        )
    )


def create_sparse_ext4(
    rootfs: Path,
    output: Path,
    config: BuildConfig,
    *,
    log,
) -> dict[str, Any]:
    used, size = estimate_image_size(rootfs, config, log)
    if size <= used:
        raise RuntimeError(
            f"configured image size ({size} bytes) is not larger than rootfs content "
            f"({used} bytes)"
        )
    image = config.output.image
    output.parent.mkdir(parents=True, exist_ok=True)
    run(["truncate", "--size", str(size), str(output)], log=log)
    environment = {"LC_ALL": "C.UTF-8"}
    if config.output.source_date_epoch is not None:
        environment["SOURCE_DATE_EPOCH"] = str(config.output.source_date_epoch)
        environment["E2FSPROGS_FAKE_TIME"] = str(config.output.source_date_epoch)
    command = [
        "mke2fs",
        "-q",
        "-F",
        "-t",
        "ext4",
        "-b",
        str(image.block_size),
        "-I",
        "256",
        "-L",
        image.label,
        "-U",
        filesystem_uuid(config),
        "-m",
        str(image.reserved_percent),
        "-E",
        "root_owner=0:0,lazy_itable_init=0,lazy_journal_init=0",
        "-d",
        str(rootfs),
        str(output),
    ]
    try:
        run(command, env=environment, log=log)
        run(["e2fsck", "-f", "-n", str(output)], env=environment, log=log)
    except Exception:
        output.unlink(missing_ok=True)
        raise
    allocated = output.stat().st_blocks * 512
    return {
        "filesystem": "ext4",
        "size": output.stat().st_size,
        "allocated_size": allocated,
        "sparse": allocated < output.stat().st_size,
        "rootfs_apparent_size": used,
        "label": image.label,
        "uuid": filesystem_uuid(config),
        "block_size": image.block_size,
        "reserved_percent": image.reserved_percent,
        "command": command,
    }


def write_image_metadata(
    image: Path,
    config: BuildConfig,
    *,
    source_archive: Path,
    image_details: dict[str, Any],
    started_at: float,
    log_path: Path | None,
) -> dict[str, Any]:
    digest = sha256_file(image)
    manifest = {
        "schema_version": 1,
        "builder": {"name": "rootfs-builder", "version": __version__},
        "artifact": {
            "filename": image.name,
            "sha256": digest,
            "size": image.stat().st_size,
            "allocated_size": image.stat().st_blocks * 512,
            "format": "sparse-ext4",
            "stage": "image",
        },
        "target": {
            "name": config.name,
            "distribution": config.distribution,
            "suite": config.suite,
            "architecture": config.architecture,
        },
        "source": {
            "filename": source_archive.name,
            "sha256": sha256_file(source_archive),
        },
        "created_at": (
            datetime.fromtimestamp(config.output.source_date_epoch, timezone.utc)
            if config.output.source_date_epoch is not None
            else datetime.now(timezone.utc)
        ).isoformat().replace("+00:00", "Z"),
        "duration_seconds": round(time.monotonic() - started_at, 3),
        "image": image_details,
    }
    sidecars = {
        "manifest.json": json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        "sha256": f"{digest}  {image.name}\n",
    }
    for kind, content in sidecars.items():
        target = sidecar_path(image, kind)
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, target)
    if log_path and log_path.is_file():
        sidecar = sidecar_path(image, "build.log")
        temporary = sidecar.with_name(f".{sidecar.name}.{os.getpid()}.tmp")
        shutil.copyfile(log_path, temporary)
        os.replace(temporary, sidecar)
        log_target = artifact_log_path(config, image)
        if log_path.resolve() != log_target.resolve():
            log_target.parent.mkdir(parents=True, exist_ok=True)
            temporary = log_target.with_name(f".{log_target.name}.{os.getpid()}.tmp")
            shutil.copyfile(log_path, temporary)
            os.replace(temporary, log_target)
    return manifest
