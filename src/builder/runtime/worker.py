from __future__ import annotations

import hashlib
import json
import logging
import os
import shutil
import stat
import sys
import time
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Any, Iterator

from builder.artifacts.archive import (
    create_archive,
    tar_extract_args,
)
from builder.core.command import run
from builder.core.config import BuildConfig, UserConfig, load_config
from builder.inputs.device_packages import resolve_device_packages
from builder.core.errors import BuilderError
from builder.inputs.firmware import apply_firmware
from builder.inputs.hooks import host_hook_environment, run_host_hooks
from builder.artifacts.filesystem_image import create_sparse_ext4
from builder.inputs.overlay import apply_layers, resolve_layers
from builder.artifacts.perf import PerfRecorder
from builder.utils.log import write_log_kv, write_log_section


LOG = logging.getLogger(__name__)


def log_stage(log, title: str, **values) -> None:
    write_log_section(log, title)
    for key, value in values.items():
        write_log_kv(log, key, value)


class Mounts:
    def __init__(self, rootfs: Path, log) -> None:
        self.rootfs = rootfs
        self.log = log
        self.mounted: list[Path] = []

    def mount(self, command: list[str], target: Path) -> None:
        target.mkdir(parents=True, exist_ok=True)
        run(command, log=self.log)
        self.mounted.append(target)

    def setup(self) -> None:
        run(["mount", "--make-rprivate", "/"], log=self.log)
        self.mount(
            ["mount", "-t", "proc", "proc", str(self.rootfs / "proc")],
            self.rootfs / "proc",
        )
        self.mount(
            ["mount", "--rbind", "/dev", str(self.rootfs / "dev")],
            self.rootfs / "dev",
        )
        run(["mount", "--make-rslave", str(self.rootfs / "dev")], log=self.log)
        self.mount(
            ["mount", "--rbind", "/sys", str(self.rootfs / "sys")],
            self.rootfs / "sys",
        )
        run(["mount", "--make-rslave", str(self.rootfs / "sys")], log=self.log)
        run(
            [
                "mount", "--options=remount,bind,ro", str(self.rootfs / "sys")
            ],
            log=self.log,
        )
        self.mount(
            ["mount", "-t", "tmpfs", "tmpfs", str(self.rootfs / "run")],
            self.rootfs / "run",
        )
        self.mount(
            ["mount", "-t", "tmpfs", "tmpfs", str(self.rootfs / "tmp")],
            self.rootfs / "tmp",
        )
        os.chmod(self.rootfs / "tmp", 0o1777)

    def cleanup(self) -> None:
        for target in reversed(self.mounted):
            run(["umount", "--lazy", str(target)], log=self.log, check=False)
        self.mounted.clear()


@contextmanager
def temporary_resolver(rootfs: Path) -> Iterator[None]:
    target = rootfs / "etc/resolv.conf"
    target.parent.mkdir(parents=True, exist_ok=True)
    existed = target.exists() or target.is_symlink()
    link_target: str | None = None
    content: bytes | None = None
    mode = 0o644
    if target.is_symlink():
        link_target = os.readlink(target)
        target.unlink()
    elif target.exists():
        content = target.read_bytes()
        mode = stat.S_IMODE(target.stat().st_mode)
        target.unlink()
    shutil.copyfile("/etc/resolv.conf", target)
    os.chmod(target, 0o644)
    try:
        yield
    finally:
        target.unlink(missing_ok=True)
        if link_target is not None:
            os.symlink(link_target, target)
        elif existed:
            target.write_bytes(content or b"")
            os.chmod(target, mode)


def _environment(config: BuildConfig) -> dict[str, str]:
    result = {
        "HOME": "/root",
        "PATH": "/usr/sbin:/usr/bin:/sbin:/bin",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "DEBIAN_FRONTEND": "noninteractive",
        **dict(config.hooks.environment),
    }
    if config.apt.proxy:
        result.update(
            {
                "http_proxy": config.apt.proxy,
                "https_proxy": config.apt.proxy,
                "HTTP_PROXY": config.apt.proxy,
                "HTTPS_PROXY": config.apt.proxy,
            }
        )
    return result


def chroot_run(
    rootfs: Path,
    command: list[str],
    *,
    config: BuildConfig,
    log,
    check: bool = True,
    capture: bool = False,
):
    environment = _environment(config)
    env_args = [f"{key}={value}" for key, value in sorted(environment.items())]
    return run(
        ["chroot", str(rootfs), "/usr/bin/env", "-i", *env_args, *command],
        log=log,
        check=check,
        capture=capture,
    )


def _normalize_rootfs_parts(parts: list[str]) -> list[str]:
    result: list[str] = []
    for part in parts:
        if part in {"", ".", "/"}:
            continue
        if part == "..":
            if not result:
                raise BuilderError("refusing to write configuration through symlink escaping rootfs")
            result.pop()
            continue
        result.append(part)
    return result


def _resolve_rootfs_write_path(rootfs: Path, path: Path) -> Path:
    root = rootfs.resolve()
    absolute = path.absolute() if not path.is_absolute() else path
    try:
        relative = absolute.relative_to(root)
    except ValueError as exc:
        raise BuilderError(f"configuration path is outside rootfs: {path}") from exc
    remaining = _normalize_rootfs_parts(list(relative.parts))
    resolved: list[str] = []
    seen: set[tuple[str, ...]] = set()
    while remaining:
        part = remaining.pop(0)
        current = root.joinpath(*resolved, part)
        if current.is_symlink():
            current_key = (*resolved, part)
            if current_key in seen:
                raise BuilderError(f"refusing to write through symlink loop: {current}")
            seen.add(current_key)
            target = os.readlink(current)
            target_path = Path(target)
            if target_path.is_absolute():
                combined = list(target_path.parts[1:]) + remaining
            else:
                combined = resolved + list(target_path.parts) + remaining
            remaining = _normalize_rootfs_parts(combined)
            resolved = []
            continue
        resolved.append(part)
    return root.joinpath(*resolved)


def _write_text(
    path: Path,
    value: str,
    mode: int = 0o644,
    *,
    rootfs: Path | None = None,
) -> None:
    target = path
    if rootfs is not None:
        target = _resolve_rootfs_write_path(rootfs, path)
    elif path.is_symlink():
        raise BuilderError(f"refusing to write configuration through symlink: {path}")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(value, encoding="utf-8")
    os.chmod(target, mode)


def configure_static_files(rootfs: Path, config: BuildConfig) -> None:
    system = config.system
    if system.hostname:
        _write_text(rootfs / "etc/hostname", system.hostname + "\n", rootfs=rootfs)
        hosts_path = rootfs / "etc/hosts"
        current = hosts_path.read_text(encoding="utf-8", errors="replace") if hosts_path.exists() else ""
        lines = [line for line in current.splitlines() if not line.startswith("127.0.1.1")]
        lines.append(f"127.0.1.1\t{system.hostname}")
        _write_text(hosts_path, "\n".join(lines).rstrip() + "\n", rootfs=rootfs)
    if system.timezone:
        zone = rootfs / "usr/share/zoneinfo" / system.timezone
        if not zone.is_file():
            raise BuilderError(
                f"timezone data is missing for {system.timezone}; add tzdata to packages.additional"
            )
        localtime = rootfs / "etc/localtime"
        if localtime.exists() or localtime.is_symlink():
            localtime.unlink()
        os.symlink(f"../usr/share/zoneinfo/{system.timezone}", localtime)
        _write_text(rootfs / "etc/timezone", system.timezone + "\n", rootfs=rootfs)
    if system.locale:
        _write_text(rootfs / "etc/default/locale", f"LANG={system.locale}\n", rootfs=rootfs)


def configure_packages(
    rootfs: Path,
    config: BuildConfig,
    device_packages: list[dict[str, Any]],
    perf: PerfRecorder,
    log,
) -> None:
    packages = list(config.packages.additional)
    log_stage(
        log,
        "package configuration",
        repository_packages=packages,
        device_packages=len(device_packages),
    )
    apt_updated = False
    if packages:
        log_stage(log, "apt update", reason="repository package install")
        with perf.measure("apt_update"):
            chroot_run(rootfs, ["apt-get", "update"], config=config, log=log)
        apt_updated = True
    if packages:
        log_stage(log, "repository package install", packages=packages)
        with perf.measure(
            "repository_package_install", {"packages": packages}
        ):
            chroot_run(
                rootfs,
                ["apt-get", "install", "--yes", "--no-install-recommends", *packages],
                config=config,
                log=log,
            )
    staged_packages = [
        item
        for item in device_packages
        if item.get("install_action") in {"first-boot", "select"}
    ]
    install_packages = [
        item
        for item in device_packages
        if item.get("install_action") in {"install", "unpack"}
    ]
    stage_device_package_payloads(rootfs, staged_packages, perf, log)
    for mode in ("install", "unpack"):
        mode_packages = [
            item for item in install_packages if item.get("install_action") == mode
        ]
        if mode_packages:
            log_stage(
                log,
                f"device package {mode}",
                packages=[item["package"] for item in mode_packages],
            )
            install_device_packages(
                rootfs,
                config,
                mode_packages,
                install_mode=mode,
                perf=perf,
                log=log,
                apt_updated=apt_updated,
            )
    if config.system.locale:
        log_stage(log, "locale generation", locale=config.system.locale)
        locale_gen = rootfs / "usr/sbin/locale-gen"
        if not locale_gen.exists():
            raise BuilderError(
                "system.locale requires locale-gen; add locales to packages.additional"
            )
        locale_file = rootfs / "etc/locale.gen"
        current = locale_file.read_text(encoding="utf-8", errors="replace") if locale_file.exists() else ""
        wanted = config.system.locale
        pattern = wanted.split(".", 1)[0]
        lines = []
        matched = False
        for line in current.splitlines():
            stripped = line.lstrip("# ")
            if stripped.startswith((wanted + " ", pattern + " ")):
                lines.append(stripped)
                matched = True
            else:
                lines.append(line)
        if not matched:
            lines.append(f"{wanted} UTF-8")
        _write_text(locale_file, "\n".join(lines).rstrip() + "\n", rootfs=rootfs)
        chroot_run(rootfs, ["locale-gen", wanted], config=config, log=log)


def install_device_packages(
    rootfs: Path,
    config: BuildConfig,
    packages: list[dict[str, Any]],
    *,
    install_mode: str,
    perf: PerfRecorder,
    log,
    apt_updated: bool,
) -> None:
    # Keep potentially large firmware/vendor packages on the work filesystem,
    # not on the temporary /tmp tmpfs mounted for chroot execution.
    directory = rootfs / "var/tmp/rootfs-builder-debs"
    directory.mkdir(parents=True, exist_ok=True)
    targets: list[str] = []
    try:
        log_stage(
            log,
            "device deb transaction",
            mode=install_mode,
            packages=[item["package"] for item in packages],
            staging_directory=directory,
        )
        for index, package in enumerate(packages, 1):
            source = Path(package["path"])
            filename = f"{index:04d}-{source.name}"
            shutil.copyfile(source, directory / filename)
            targets.append(f"/var/tmp/rootfs-builder-debs/{filename}")
        details = {
            "mode": install_mode,
            "packages": [
                {
                    "package": item["package"],
                    "version": item["version"],
                    "category": item["category"],
                }
                for item in packages
            ],
        }
        if install_mode == "install" and not apt_updated:
            log_stage(log, "device deb dependency probe", packages=targets)
            with perf.measure("device_deb_dependency_probe"):
                probe = chroot_run(
                    rootfs,
                    [
                        "apt-get", "--simulate", "install", "--no-install-recommends",
                        *targets,
                    ],
                    config=config,
                    log=log,
                    check=False,
                    capture=True,
                )
            if probe.returncode:
                log_stage(log, "apt update", reason="device deb dependencies")
                with perf.measure("apt_update"):
                    chroot_run(
                        rootfs, ["apt-get", "update"], config=config, log=log
                    )
        with perf.measure("device_deb_install", details):
            if install_mode == "install":
                command = [
                    "apt-get", "install", "--yes", "--no-install-recommends", *targets
                ]
            else:
                command = ["dpkg", "--unpack", *targets]
            chroot_run(rootfs, command, config=config, log=log)
    finally:
        shutil.rmtree(directory, ignore_errors=True)


def stage_device_package_payloads(
    rootfs: Path,
    packages: list[dict[str, Any]],
    perf: PerfRecorder,
    log=None,
) -> None:
    if not packages:
        return
    if log is not None:
        log_stage(
            log,
            "device package staging",
            packages=[item["package"] for item in packages],
        )
    details = {
        "packages": [
            {
                "package": item["package"],
                "version": item["version"],
                "category": item["category"],
                "install_action": item["install_action"],
                **(
                    {"priority": item["priority"]}
                    if item.get("priority") is not None
                    else {}
                ),
            }
            for item in packages
        ],
    }
    with perf.measure("device_deb_stage", details):
        for package in packages:
            action = package["install_action"]
            if action == "first-boot":
                destination = (
                    rootfs / "packages/first-boot" / str(package.get("priority", 3))
                )
            elif action == "select":
                destination = rootfs / "packages/select"
            else:
                raise BuilderError(f"cannot stage package action: {action}")
            destination.mkdir(parents=True, exist_ok=True)
            target = destination / Path(package["path"]).name
            if target.exists():
                raise BuilderError(f"staged package destination already exists: {target}")
            shutil.copy2(Path(package["path"]), target)


def _exists_in_chroot(rootfs: Path, database: str, name: str, config: BuildConfig, log) -> bool:
    result = chroot_run(
        rootfs,
        ["getent", database, name],
        config=config,
        log=log,
        check=False,
        capture=True,
    )
    return result.returncode == 0


def configure_accounts(rootfs: Path, config: BuildConfig, log) -> None:
    log_stage(
        log,
        "account configuration",
        groups=[group.name for group in config.system.groups],
        users=[user.name for user in config.system.users],
    )
    for group in config.system.groups:
        if _exists_in_chroot(rootfs, "group", group.name, config, log):
            continue
        command = ["groupadd"]
        if group.system:
            command.append("--system")
        if group.gid is not None:
            command.extend(["--gid", str(group.gid)])
        command.append(group.name)
        chroot_run(rootfs, command, config=config, log=log)
    for user in config.system.users:
        exists = _exists_in_chroot(rootfs, "passwd", user.name, config, log)
        command = ["usermod" if exists else "useradd"]
        if not exists and user.system:
            command.append("--system")
        if user.uid is not None:
            command.extend(["--uid", str(user.uid)])
        if user.primary_group:
            command.extend(["--gid", user.primary_group])
        if user.groups:
            command.extend(["--groups", ",".join(user.groups)])
            if exists:
                command.append("--append")
        command.extend(["--shell", user.shell])
        if user.home:
            command.extend(["--home", user.home])
        if not exists and user.create_home:
            command.append("--create-home")
        if user.password_hash:
            command.extend(["--password", user.password_hash])
        command.append(user.name)
        chroot_run(rootfs, command, config=config, log=log)
        lock_command = "--lock" if user.locked else "--unlock"
        if user.locked or user.password_hash:
            chroot_run(
                rootfs,
                ["usermod", lock_command, user.name],
                config=config,
                log=log,
            )
        if user.authorized_keys:
            install_authorized_keys(rootfs, user, config, log)


def _passwd_entry(rootfs: Path, name: str) -> tuple[int, int, str]:
    passwd_path = rootfs / "etc/passwd"
    for line in passwd_path.read_text(encoding="utf-8", errors="replace").splitlines():
        fields = line.split(":")
        if len(fields) >= 7 and fields[0] == name:
            return int(fields[2]), int(fields[3]), fields[5]
    raise BuilderError(f"cannot resolve account after creation: {name}")


def install_authorized_keys(
    rootfs: Path, user: UserConfig, config: BuildConfig, log
) -> None:
    uid, gid, home = _passwd_entry(rootfs, user.name)
    relative_home = Path(home.lstrip("/"))
    ssh = rootfs / relative_home / ".ssh"
    ssh.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(ssh, 0o700)
    os.chown(ssh, uid, gid)
    keys = ssh / "authorized_keys"
    _write_text(keys, "\n".join(user.authorized_keys).rstrip() + "\n", 0o600, rootfs=rootfs)
    os.chown(keys, uid, gid)


def run_chroot_hooks(rootfs: Path, config: BuildConfig, log) -> list[dict[str, Any]]:
    reports = []
    directory = rootfs / "tmp/rootfs-builder-hooks"
    directory.mkdir(parents=True, exist_ok=True)
    try:
        for index, source in enumerate(config.hooks.chroot, 1):
            log_stage(log, "chroot hook", index=index, path=source)
            name = f"{index:03d}-{source.name}"
            destination = directory / name
            shutil.copyfile(source, destination)
            os.chmod(destination, 0o700)
            started = time.monotonic()
            chroot_run(
                rootfs,
                ["/bin/sh", f"/tmp/rootfs-builder-hooks/{name}"],
                config=config,
                log=log,
            )
            reports.append(
                {
                    "phase": "chroot",
                    "path": str(source),
                    "sha256": hashlib.sha256(source.read_bytes()).hexdigest(),
                    "duration_seconds": round(time.monotonic() - started, 3),
                }
            )
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    return reports


def configure_services(rootfs: Path, config: BuildConfig, log) -> None:
    services = config.system.services
    if not services.enable and not services.disable:
        return
    log_stage(
        log,
        "service configuration",
        enable=services.enable,
        disable=services.disable,
    )
    if not (rootfs / "bin/systemctl").exists() and not (rootfs / "usr/bin/systemctl").exists():
        raise BuilderError("service configuration requires systemctl in the rootfs")
    for unit in services.disable:
        chroot_run(rootfs, ["systemctl", "disable", unit], config=config, log=log)
    for unit in services.enable:
        chroot_run(rootfs, ["systemctl", "enable", unit], config=config, log=log)


def clean_rootfs(rootfs: Path, config: BuildConfig, log) -> None:
    log_stage(log, "rootfs cleanup", keep_apt_cache=config.apt.keep_cache)
    if not config.apt.keep_cache:
        if (rootfs / "usr/bin/apt-get").exists():
            chroot_run(
                rootfs, ["apt-get", "clean"], config=config, log=log, check=False
            )
        for relative in ("var/lib/apt/lists", "var/cache/apt/archives"):
            directory = rootfs / relative
            if directory.is_dir():
                for child in directory.iterdir():
                    if child.name == "lock":
                        child.unlink(missing_ok=True)
                    elif child.is_dir() and not child.is_symlink():
                        shutil.rmtree(child)
                    else:
                        child.unlink(missing_ok=True)
    machine_id = rootfs / "etc/machine-id"
    if machine_id.exists() and not machine_id.is_symlink():
        machine_id.write_text("", encoding="ascii")
    for relative in ("var/lib/systemd/random-seed", "var/lib/dbus/machine-id"):
        path = rootfs / relative
        if path.exists() and not path.is_symlink():
            path.unlink()
    for pattern in ("var/log/*.log", "var/log/*/*.log"):
        for path in rootfs.glob(pattern):
            if path.is_file() and not path.is_symlink():
                path.write_bytes(b"")


def execute(job_path: Path) -> None:
    job = json.loads(job_path.read_text(encoding="utf-8"))
    config = load_config(
        job["config"],
        rootfs_distribution=job.get("rootfs_distribution"),
        rootfs_profile=job.get("rootfs_profile"),
        rootfs_config=job.get("rootfs_config"),
        architecture=job.get("architecture"),
    )
    base = Path(job["base"])
    rootfs = Path(job["rootfs"])
    report_path = Path(job["report"])
    perf = PerfRecorder()
    report: dict[str, Any] = {"overlay_conflicts": [], "hooks": [], "firmware": []}
    if os.environ.get("ROOTFS_BUILDER_WORKER_STDIO_LOG") == "1":
        log_context = nullcontext(sys.stdout)
    else:
        log_context = Path(job["log"]).open("a", encoding="utf-8")
    with log_context as log:
        log_stage(
            log,
            "worker job",
            operation=job.get("operation", "customize"),
            config=config.source_path,
            base=base,
            rootfs=rootfs,
            output=job.get("output"),
            image=job.get("image"),
            report=report_path,
        )
        log_stage(log, "archive extract", base=base, rootfs=rootfs)
        with perf.measure("archive_extract"):
            run(tar_extract_args(base, rootfs), log=log)
        if job.get("operation") == "image":
            log_stage(log, "ext4 image", output=job["image"])
            with perf.measure("ext4_image"):
                report["image"] = create_sparse_ext4(
                    rootfs, Path(job["image"]), config, log=log
                )
            report["performance"] = perf.report()
            report_path.write_text(
                json.dumps(report, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            return
        layers = resolve_layers(config)
        output = Path(job["output"])
        device_packages = resolve_device_packages(config)
        log_stage(
            log,
            "resolved inputs",
            overlay_layers=[layer["name"] for layer in layers],
            device_packages=[item["package"] for item in device_packages],
            firmware_wifi=config.device.firmware.wifi,
        )
        report["device"] = config.device.name
        report["device_packages"] = device_packages
        environment = host_hook_environment(
            rootfs,
            distribution=config.distribution,
            suite=config.suite,
            architecture=config.architecture,
            extra=config.hooks.environment,
        )
        mounts = Mounts(rootfs, log)
        try:
            log_stage(log, "mount setup", rootfs=rootfs)
            mounts.setup()
            with temporary_resolver(rootfs):
                # This is the definitive cross-architecture check: execute a
                # target binary through the host's binfmt handler.
                chroot_run(rootfs, ["/bin/true"], config=config, log=log)
                with perf.measure("pre_overlay_hooks"):
                    log_stage(
                        log,
                        "pre-overlay hooks",
                        hooks=[str(path) for path in config.hooks.pre_overlay],
                    )
                    report["hooks"].extend(
                        run_host_hooks(
                            config.hooks.pre_overlay,
                            phase="pre-overlay",
                            rootfs=rootfs,
                            environment=environment,
                            cwd=config.source_path.parent,
                            log=log,
                        )
                    )
                with perf.measure("device_overlay"):
                    log_stage(
                        log,
                        "device overlay",
                        layers=[f"{layer['name']}:{layer['entries']}" for layer in layers],
                    )
                    report["overlay_conflicts"] = apply_layers(rootfs, layers)
                with perf.measure("firmware"):
                    log_stage(
                        log,
                        "firmware",
                        path=config.device.firmware.path,
                        wifi=config.device.firmware.wifi,
                    )
                    report["firmware"] = apply_firmware(rootfs, config)
                with perf.measure("post_overlay_hooks"):
                    log_stage(
                        log,
                        "post-overlay hooks",
                        hooks=[str(path) for path in config.hooks.post_overlay],
                    )
                    report["hooks"].extend(
                        run_host_hooks(
                            config.hooks.post_overlay,
                            phase="post-overlay",
                            rootfs=rootfs,
                            environment=environment,
                            cwd=config.source_path.parent,
                            log=log,
                        )
                    )
                with perf.measure("system_file_configuration"):
                    log_stage(
                        log,
                        "system file configuration",
                        hostname=config.system.hostname,
                        timezone=config.system.timezone,
                        locale=config.system.locale,
                    )
                    configure_static_files(rootfs, config)
                configure_packages(rootfs, config, device_packages, perf, log)
                with perf.measure("account_configuration"):
                    configure_accounts(rootfs, config, log)
                with perf.measure("chroot_hooks"):
                    report["hooks"].extend(run_chroot_hooks(rootfs, config, log))
                with perf.measure("service_configuration"):
                    configure_services(rootfs, config, log)
                with perf.measure("rootfs_cleanup"):
                    clean_rootfs(rootfs, config, log)
        finally:
            log_stage(log, "mount cleanup", rootfs=rootfs)
            mounts.cleanup()
        with perf.measure("archive_pack"):
            log_stage(
                log,
                "archive pack",
                output=output,
                format=config.output.format,
                compression_level=config.output.compression_level,
            )
            create_archive(
                rootfs,
                output,
                format_name=config.output.format,
                compression_level=config.output.compression_level,
                source_date_epoch=config.output.source_date_epoch,
                log=log,
            )
        if job.get("image"):
            log_stage(log, "ext4 image", output=job["image"])
            with perf.measure("ext4_image"):
                report["image"] = create_sparse_ext4(
                    rootfs, Path(job["image"]), config, log=log
                )
        report["performance"] = perf.report()
    report_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print("worker requires exactly one job file", file=sys.stderr)
        return 2
    try:
        execute(Path(arguments[0]))
    except Exception as exc:
        print(f"customization worker: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
