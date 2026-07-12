from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from builder.artifacts.archive import archive_format, validate_archive
from builder.core.command import TeeLog, run
from builder.core.config import BuildConfig
from builder.core.errors import BuilderError
from builder.runtime.host import require_host
from builder.artifacts.filesystem_image import write_image_metadata
from builder.artifacts.metadata import artifact_log_path, sidecar_path, verify_input_metadata
from builder.artifacts.perf import write_performance
from builder.core.workspace import remove_workspace
from builder.utils.log import write_build_context


LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class ImageBuildResult:
    image: Path
    manifest: dict[str, object]


def _default_image_path(config: BuildConfig, rootfs_archive: Path) -> Path:
    name = rootfs_archive.name
    for suffix in (".tar.zst", ".tar.xz"):
        if name.endswith(suffix):
            name = name[: -len(suffix)]
            break
    return config.output.directory / f"{name}.img"


def build_image(
    config: BuildConfig,
    rootfs_archive: Path,
    *,
    output: Path | None = None,
    force: bool = False,
    allow_unverified: bool = False,
) -> ImageBuildResult:
    started_at = time.monotonic()
    rootfs_archive = rootfs_archive.expanduser().resolve()
    archive_format(rootfs_archive)
    validate_archive(rootfs_archive)
    verify_input_metadata(
        rootfs_archive, config, allow_unverified=allow_unverified
    )
    image = (output or _default_image_path(config, rootfs_archive)).expanduser().resolve()
    if image.suffix != ".img":
        raise BuilderError(f"image output must end with .img: {image}")
    if image.exists() and not force:
        raise BuilderError(f"output already exists (use --force to replace it): {image}")
    require_host(config, stage="image")
    image.parent.mkdir(parents=True, exist_ok=True)
    config.output.work_directory.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="image-", dir=config.output.work_directory))
    rootfs = work / "rootfs"
    rootfs.mkdir()
    temporary = work / f"result-{uuid.uuid4().hex}.img"
    report = work / "worker-report.json"
    log_path = work / "image.log"
    live_log_path = artifact_log_path(config, image)
    live_log_path.parent.mkdir(parents=True, exist_ok=True)
    job = work / "worker-job.json"
    job.write_text(
        json.dumps(
            {
                "operation": "image",
                "config": str(config.entry_path or config.source_path),
                "rootfs_distribution": config.rootfs_distribution,
                "rootfs_profile": config.rootfs_profile,
                "rootfs_config": str(config.source_path),
                "architecture": config.architecture,
                "base": str(rootfs_archive),
                "rootfs": str(rootfs),
                "image": str(temporary),
                "report": str(report),
                "log": str(log_path),
            }
        ),
        encoding="utf-8",
    )
    command = [
        "unshare", "--user", "--map-auto", "--map-root-user", "--mount",
        "--fork", "--kill-child", "--propagation=private", sys.executable,
        "-m", "builder.runtime.worker", str(job),
    ]
    try:
        with ExitStack() as stack:
            raw_log = stack.enter_context(log_path.open("w", encoding="utf-8"))
            live_log = stack.enter_context(live_log_path.open("w", encoding="utf-8"))
            log = TeeLog(raw_log, live_log)
            log.write(f"rootfs-builder image source={rootfs_archive}\n")
            write_build_context(
                log,
                "image",
                config,
                values={
                    "source_archive": rootfs_archive,
                    "image": image,
                    "temporary_image": temporary,
                    "work_directory": work,
                    "rootfs": rootfs,
                    "job": job,
                    "report": report,
                    "work_log_path": log_path,
                    "live_log_path": live_log_path,
                    "allow_unverified_rootfs": allow_unverified,
                    "image_size": config.output.image.size or "auto",
                    "image_minimum_size": config.output.image.minimum_size,
                    "image_free_space": config.output.image.free_space,
                },
                command=command,
            )
            run(
                command,
                env={"ROOTFS_BUILDER_WORKER_STDIO_LOG": "1"},
                log=log,
                heartbeat_interval=60.0,
                heartbeat_label="image worker",
            )
        if not temporary.is_file() or not report.is_file():
            raise BuilderError("image worker completed without producing its outputs")
        details = json.loads(report.read_text(encoding="utf-8"))["image"]
        if force:
            for kind in ("manifest.json", "sha256", "build.log", "perf.json"):
                sidecar_path(image, kind).unlink(missing_ok=True)
        os.replace(temporary, image)
        try:
            manifest = write_image_metadata(
                image,
                config,
                source_archive=rootfs_archive,
                image_details=details,
                started_at=started_at,
                log_path=live_log_path,
            )
        except Exception:
            image.unlink(missing_ok=True)
            raise
        write_performance(
            config,
            image,
            stage="image",
            report=json.loads(report.read_text(encoding="utf-8")).get("performance", {}),
        )
        LOG.info("sparse ext4 image created: %s", image)
        return ImageBuildResult(image=image, manifest=manifest)
    except Exception:
        if config.output.keep_workdir_on_failure:
            LOG.error("image work directory retained: %s", work)
        else:
            remove_workspace(work)
        raise
    finally:
        if work.exists() and not config.output.keep_workdir_on_failure:
            remove_workspace(work)
