from __future__ import annotations

import json
import logging
import os
import sys
import tempfile
import time
import uuid
from contextlib import ExitStack
from pathlib import Path

from builder.artifacts.archive import archive_format, validate_archive
from builder.build.bootstrap import BuildResult
from builder.core.command import TeeLog, run
from builder.core.config import BuildConfig
from builder.core.errors import BuilderError
from builder.inputs.hooks import hook_metadata
from builder.runtime.host import require_host
from builder.artifacts.filesystem_image import write_image_metadata
from builder.artifacts.metadata import artifact_log_path, sidecar_path, verify_input_metadata, write_metadata
from builder.inputs.overlay import resolve_layers
from builder.artifacts.perf import write_performance
from builder.core.workspace import remove_workspace
from builder.utils.log import write_build_context


LOG = logging.getLogger(__name__)


def _remove_sidecars(artifact: Path) -> None:
    for kind in ("manifest.json", "sha256", "packages.txt", "config.yaml", "build.log", "perf.json"):
        sidecar_path(artifact, kind).unlink(missing_ok=True)


def customize(
    config: BuildConfig,
    base: Path,
    *,
    output: Path | None = None,
    force: bool = False,
    allow_unverified_base: bool = False,
    create_image: bool | None = None,
    image_output: Path | None = None,
) -> BuildResult:
    started_at = time.monotonic()
    base = base.expanduser().resolve()
    archive_format(base)
    base_archive_details = validate_archive(base)
    base_manifest = verify_input_metadata(
        base, config, allow_unverified=allow_unverified_base
    )
    artifact = (output or config.artifact_path("custom")).expanduser().resolve()
    if not artifact.name.endswith(f".{config.output.format}"):
        raise BuilderError(f"output must end with .{config.output.format}: {artifact}")
    if artifact.exists() and not force:
        raise BuilderError(f"output already exists (use --force to replace it): {artifact}")
    if artifact == base:
        raise BuilderError("customized output must not overwrite its base archive")
    require_host(config, stage="customize")
    image_enabled = config.output.image.enabled if create_image is None else create_image
    if image_output is not None:
        image_enabled = True
    image_artifact: Path | None = None
    if image_enabled:
        require_host(config, stage="image")
        if image_output is not None:
            image_artifact = image_output.expanduser().resolve()
        else:
            name = artifact.name
            for suffix in (".tar.zst", ".tar.xz"):
                if name.endswith(suffix):
                    name = name[: -len(suffix)]
                    break
            image_artifact = artifact.parent / f"{name}.img"
        if image_artifact.suffix != ".img":
            raise BuilderError(f"image output must end with .img: {image_artifact}")
        if image_artifact.exists() and not force:
            raise BuilderError(
                f"image output already exists (use --force to replace it): {image_artifact}"
            )
    layers = resolve_layers(config)
    hooks = {
        "pre_overlay": hook_metadata(config.hooks.pre_overlay),
        "post_overlay": hook_metadata(config.hooks.post_overlay),
        "chroot": hook_metadata(config.hooks.chroot),
    }
    artifact.parent.mkdir(parents=True, exist_ok=True)
    config.output.work_directory.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="customize-", dir=config.output.work_directory))
    rootfs = work / "rootfs"
    rootfs.mkdir()
    temporary = work / f"result-{uuid.uuid4().hex}.{config.output.format}"
    temporary_image = work / f"result-{uuid.uuid4().hex}.img" if image_enabled else None
    report_path = work / "worker-report.json"
    job_path = work / "worker-job.json"
    log_path = work / "customize.log"
    live_log_path = artifact_log_path(config, artifact)
    live_log_path.parent.mkdir(parents=True, exist_ok=True)
    job = {
        "operation": "customize",
        "config": str(config.entry_path or config.source_path),
        "rootfs_distribution": config.rootfs_distribution,
        "rootfs_profile": config.rootfs_profile,
        "rootfs_config": str(config.source_path),
        "architecture": config.architecture,
        "base": str(base),
        "rootfs": str(rootfs),
        "output": str(temporary),
        "report": str(report_path),
        "log": str(log_path),
    }
    if temporary_image:
        job["image"] = str(temporary_image)
    job_path.write_text(json.dumps(job), encoding="utf-8")
    command = [
        "unshare",
        "--user",
        "--map-auto",
        "--map-root-user",
        "--mount",
        "--pid",
        "--fork",
        "--kill-child",
        "--propagation=private",
        sys.executable,
        "-m",
        "builder.runtime.worker",
        str(job_path),
    ]
    try:
        with ExitStack() as stack:
            raw_log = stack.enter_context(log_path.open("w", encoding="utf-8"))
            live_log = stack.enter_context(live_log_path.open("w", encoding="utf-8"))
            log = TeeLog(raw_log, live_log)
            log.write(f"rootfs-builder customize base={base}\n")
            write_build_context(
                log,
                "customize",
                config,
                values={
                    "base": base,
                    "artifact": artifact,
                    "image": image_artifact,
                    "work_directory": work,
                    "rootfs": rootfs,
                    "job": job_path,
                    "report": report_path,
                    "work_log_path": log_path,
                    "live_log_path": live_log_path,
                    "overlay_layers": [layer["name"] for layer in layers],
                    "pre_overlay_hooks": [item["path"] for item in hooks["pre_overlay"]],
                    "post_overlay_hooks": [item["path"] for item in hooks["post_overlay"]],
                    "chroot_hooks": [item["path"] for item in hooks["chroot"]],
                    "create_image": image_enabled,
                    "allow_unverified_base": allow_unverified_base,
                },
                command=command,
            )
            run(
                command,
                env={"ROOTFS_BUILDER_WORKER_STDIO_LOG": "1"},
                log=log,
                heartbeat_interval=60.0,
                heartbeat_label="customize worker",
            )
        if not temporary.is_file() or not report_path.is_file():
            raise BuilderError("customization worker completed without producing its outputs")
        customized_archive_details = validate_archive(temporary)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        if force:
            _remove_sidecars(artifact)
        os.replace(temporary, artifact)
        try:
            manifest = write_metadata(
                artifact,
                config,
                stage="customize",
                started_at=started_at,
                build_details={
                    "engine": "namespace-chroot",
                    "mode": "unshare",
                    "base": {
                        "path": str(base),
                        "sha256": (base_manifest or {}).get("artifact", {}).get("sha256"),
                        "verified": base_manifest is not None,
                        "archive": base_archive_details,
                    },
                    "archive": customized_archive_details,
                    "overlays": layers,
                    "hooks": hooks,
                    "worker": report,
                },
                log_path=live_log_path,
            )
        except Exception:
            artifact.unlink(missing_ok=True)
            raise
        write_performance(
            config,
            artifact,
            stage="customize",
            report=report.get("performance", {}),
        )
        image_manifest = None
        if image_enabled:
            assert temporary_image is not None and image_artifact is not None
            if not temporary_image.is_file() or "image" not in report:
                artifact.unlink(missing_ok=True)
                _remove_sidecars(artifact)
                raise BuilderError("customization worker did not produce the requested image")
            if force:
                for kind in ("manifest.json", "sha256", "build.log", "perf.json"):
                    sidecar_path(image_artifact, kind).unlink(missing_ok=True)
            os.replace(temporary_image, image_artifact)
            try:
                image_manifest = write_image_metadata(
                    image_artifact,
                    config,
                    source_archive=artifact,
                    image_details=report["image"],
                    started_at=started_at,
                    log_path=live_log_path,
                )
            except Exception:
                image_artifact.unlink(missing_ok=True)
                artifact.unlink(missing_ok=True)
                _remove_sidecars(artifact)
                raise
            write_performance(
                config,
                image_artifact,
                stage="image",
                report=report.get("performance", {}),
            )
        LOG.info("custom rootfs created: %s", artifact)
        if image_artifact:
            LOG.info("sparse ext4 image created: %s", image_artifact)
        return BuildResult(
            artifact=artifact,
            manifest=manifest,
            image=image_artifact,
            image_manifest=image_manifest,
        )
    except Exception:
        if config.output.keep_workdir_on_failure:
            LOG.error("customization work directory retained: %s", work)
        else:
            remove_workspace(work)
        raise
    finally:
        if work.exists() and not config.output.keep_workdir_on_failure:
            remove_workspace(work)
