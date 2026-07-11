from __future__ import annotations

import hashlib
import os
import time
from pathlib import Path
from typing import Any, Iterable, Mapping

from rootfs_builder.command import run
from rootfs_builder.errors import BuilderError


def hook_metadata(paths: Iterable[Path]) -> list[dict[str, object]]:
    result = []
    for path in paths:
        if not path.is_file():
            raise BuilderError(f"hook does not exist or is not a file: {path}")
        result.append(
            {
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            }
        )
    return result


def host_hook_environment(
    rootfs: Path,
    *,
    distribution: str,
    suite: str,
    architecture: str,
    extra: Mapping[str, str],
) -> dict[str, str]:
    return {
        "ROOTFS": str(rootfs),
        "ROOTFS_DISTRIBUTION": distribution,
        "ROOTFS_SUITE": suite,
        "ROOTFS_ARCHITECTURE": architecture,
        **{str(key): str(value) for key, value in extra.items()},
    }


def run_host_hooks(
    paths: Iterable[Path],
    *,
    phase: str,
    rootfs: Path,
    environment: Mapping[str, str],
    cwd: Path,
    log,
) -> list[dict[str, Any]]:
    reports = []
    for path in paths:
        started = time.monotonic()
        run(["/bin/sh", str(path)], env=environment, cwd=cwd, log=log)
        reports.append(
            {
                "phase": phase,
                "path": str(path),
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                "duration_seconds": round(time.monotonic() - started, 3),
            }
        )
    return reports
