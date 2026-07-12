from __future__ import annotations

import logging
import os
import tempfile
import time
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from builder.artifacts.archive import compressor, validate_archive
from builder.artifacts.cache import bootstrap_cache_key, cache_lock, restore, store
from builder.core.command import TeeLog, run_pipeline
from builder.core.config import BuildConfig
from builder.core.errors import BuilderError
from builder.runtime.host import require_host
from builder.artifacts.metadata import artifact_log_path, sidecar_path, write_metadata
from builder.artifacts.perf import PerfRecorder, write_performance
from builder.core.workspace import remove_workspace
from builder.utils.log import write_build_context, write_log_kv, write_log_section


LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class BuildResult:
    artifact: Path
    manifest: dict[str, object]
    image: Path | None = None
    image_manifest: dict[str, object] | None = None


def bootstrap_packages(config: BuildConfig) -> tuple[str, ...]:
    # Stage two relies on apt for repository packages and dependency-aware
    # installation of device-local .deb files. Ubuntu's minbase variant does
    # not consistently include it, so make the contract explicit.
    return tuple(dict.fromkeys(("apt", *config.packages.base)))


def mmdebstrap_command(config: BuildConfig) -> list[str]:
    command = [
        "mmdebstrap",
        "--mode=unshare",
        "--format=tar",
        f"--variant={config.variant}",
        f"--architectures={config.architecture}",
        f"--components={','.join(config.components)}",
        f"--keyring={config.keyring}",
        f'--aptopt=Acquire::Retries "{config.apt.retries}"',
    ]
    packages = bootstrap_packages(config)
    command.append(f"--include={','.join(packages)}")
    if config.snapshot and not config.snapshot.check_valid_until:
        command.append('--aptopt=Acquire::Check-Valid-Until "false"')
    command.extend(f"--aptopt={option}" for option in config.apt.extra_options)
    command.extend([config.suite, "-", config.effective_mirror])
    return command


def _build_environment(config: BuildConfig) -> dict[str, str]:
    environment = {
        "DEBIAN_FRONTEND": "noninteractive",
        "DEBCONF_NONINTERACTIVE_SEEN": "true",
        "LC_ALL": "C.UTF-8",
    }
    if config.output.source_date_epoch is not None:
        environment["SOURCE_DATE_EPOCH"] = str(config.output.source_date_epoch)
    if config.apt.proxy:
        environment.update(
            {
                "http_proxy": config.apt.proxy,
                "https_proxy": config.apt.proxy,
                "HTTP_PROXY": config.apt.proxy,
                "HTTPS_PROXY": config.apt.proxy,
            }
        )
    return environment


def _check_output(path: Path, force: bool) -> None:
    if path.exists() and not force:
        raise BuilderError(f"output already exists (use --force to replace it): {path}")
    path.parent.mkdir(parents=True, exist_ok=True)


def _temporary_archive(directory: Path, format_name: str) -> Path:
    return directory / f".rootfs-builder-{uuid.uuid4().hex}.{format_name}"


def _remove_sidecars(artifact: Path) -> None:
    for kind in ("manifest.json", "sha256", "packages.txt", "config.yaml", "build.log", "perf.json"):
        sidecar_path(artifact, kind).unlink(missing_ok=True)


def bootstrap(
    config: BuildConfig,
    *,
    output: Path | None = None,
    force: bool = False,
) -> BuildResult:
    started_at = time.monotonic()
    perf = PerfRecorder()
    artifact = (output or config.artifact_path("base")).expanduser().resolve()
    if not artifact.name.endswith(f".{config.output.format}"):
        raise BuilderError(f"output must end with .{config.output.format}: {artifact}")
    _check_output(artifact, force)
    require_host(config, stage="bootstrap")
    config.output.work_directory.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="bootstrap-", dir=config.output.work_directory))
    temporary = _temporary_archive(work, config.output.format)
    log_path = work / "bootstrap.log"
    live_log_path = artifact_log_path(config, artifact)
    live_log_path.parent.mkdir(parents=True, exist_ok=True)
    cache_key = bootstrap_cache_key(config)
    cache_hit = False
    command = mmdebstrap_command(config)
    try:
        with ExitStack() as stack:
            raw_log = stack.enter_context(log_path.open("w", encoding="utf-8"))
            live_log = stack.enter_context(live_log_path.open("w", encoding="utf-8"))
            log = TeeLog(raw_log, live_log)
            log.write(f"rootfs-builder bootstrap target={config.distribution}:{config.suite}:{config.architecture}\n")
            write_build_context(
                log,
                "bootstrap",
                config,
                values={
                    "artifact": artifact,
                    "temporary": temporary,
                    "work_directory": work,
                    "work_log_path": log_path,
                    "live_log_path": live_log_path,
                    "cache_enabled": config.output.use_cache,
                    "cache_key": cache_key,
                    "compression": f"{config.output.format} level={config.output.compression_level}",
                    "source_date_epoch": config.output.source_date_epoch,
                },
                command=command,
            )
            if config.output.use_cache:
                with cache_lock(config.output.cache_directory, cache_key):
                    cache_details = {"key": cache_key, "hit": False}
                    write_log_section(log, "bootstrap cache")
                    write_log_kv(log, "cache_directory", config.output.cache_directory)
                    write_log_kv(log, "cache_key", cache_key)
                    with perf.measure("bootstrap_cache_lookup", cache_details):
                        cache_hit = restore(config, cache_key, temporary)
                        cache_details["hit"] = cache_hit
                    write_log_kv(log, "cache_hit", cache_hit)
                    if cache_hit:
                        log.write(f"cache hit: {cache_key}\n")
                    else:
                        write_log_section(log, "mmdebstrap")
                        with perf.measure("mmdebstrap_install"):
                            run_pipeline(
                                command,
                                compressor(config.output.format, config.output.compression_level),
                                temporary,
                                env=_build_environment(config),
                                log=log,
                                tail_mmdebstrap_dpkg_log=True,
                                heartbeat_interval=60.0,
                                heartbeat_label="mmdebstrap",
                            )
                        validate_archive(temporary)
                        store(config, cache_key, temporary)
            else:
                write_log_section(log, "mmdebstrap")
                with perf.measure("mmdebstrap_install"):
                    run_pipeline(
                        command,
                        compressor(config.output.format, config.output.compression_level),
                        temporary,
                        env=_build_environment(config),
                        log=log,
                        tail_mmdebstrap_dpkg_log=True,
                        heartbeat_interval=60.0,
                        heartbeat_label="mmdebstrap",
                    )
        archive_details = validate_archive(temporary)
        if force:
            _remove_sidecars(artifact)
        os.replace(temporary, artifact)
        try:
            manifest = write_metadata(
                artifact,
                config,
                stage="bootstrap",
                started_at=started_at,
                build_details={
                    "engine": "mmdebstrap",
                    "mode": "unshare",
                    "cache": {"enabled": config.output.use_cache, "hit": cache_hit, "key": cache_key},
                    "archive": archive_details,
                    "command": command,
                    "performance": perf.report(),
                },
                log_path=live_log_path,
            )
        except Exception:
            artifact.unlink(missing_ok=True)
            raise
        write_performance(
            config,
            artifact,
            stage="bootstrap",
            report=perf.report(),
        )
        LOG.info("base rootfs created: %s", artifact)
        return BuildResult(artifact=artifact, manifest=manifest)
    except Exception:
        if config.output.keep_workdir_on_failure:
            LOG.error("bootstrap work directory retained: %s", work)
        else:
            remove_workspace(work)
        raise
    finally:
        if work.exists() and not config.output.keep_workdir_on_failure:
            remove_workspace(work)
