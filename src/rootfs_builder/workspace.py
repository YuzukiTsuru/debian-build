from __future__ import annotations

import logging
import shutil
import subprocess
from pathlib import Path


LOG = logging.getLogger(__name__)


def remove_workspace(path: Path) -> None:
    """Remove a tree that can contain subordinate-UID-owned rootfs files."""
    if not path.exists():
        return
    unshare = shutil.which("unshare")
    if unshare:
        result = subprocess.run(
            [
                unshare,
                "--user",
                "--map-auto",
                "--map-root-user",
                "--fork",
                "rm",
                "-rf",
                "--one-file-system",
                str(path),
            ],
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            check=False,
        )
        if result.returncode == 0 or not path.exists():
            return
        LOG.warning("namespace cleanup failed for %s: %s", path, result.stdout.strip())
    shutil.rmtree(path, ignore_errors=True)
