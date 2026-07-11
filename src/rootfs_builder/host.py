from __future__ import annotations

import platform
import shutil
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Iterable

from rootfs_builder.config import BuildConfig
from rootfs_builder.defaults import ARCH_ALIASES
from rootfs_builder.errors import HostCapabilityError


@dataclass(frozen=True)
class CheckResult:
    name: str
    ok: bool
    detail: str
    remedy: str | None = None

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


def host_architecture() -> str:
    return ARCH_ALIASES.get(platform.machine().lower(), platform.machine().lower())


def _command_check(command: str, package: str | None = None) -> CheckResult:
    path = shutil.which(command)
    remedy = f"install the {package or command} package" if not path else None
    return CheckResult(f"command:{command}", bool(path), path or "not found", remedy)


def _userns_check() -> CheckResult:
    unshare = shutil.which("unshare")
    if not unshare:
        return CheckResult(
            "user-namespace",
            False,
            "unshare is not installed",
            "install util-linux",
        )
    result = subprocess.run(
        [
            unshare,
            "--user",
            "--map-auto",
            "--map-root-user",
            "--mount",
            "--fork",
            "true",
        ],
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    if result.returncode == 0:
        return CheckResult("user-namespace", True, "UID/GID ranges and mount namespace work")
    output = (result.stdout or "unshare failed").strip()
    remedy = (
        "ensure /etc/subuid and /etc/subgid contain a range for this user; on "
        "Ubuntu 24.04, use a dedicated AppArmor profile or temporarily set "
        "kernel.apparmor_restrict_unprivileged_userns=0"
    )
    return CheckResult("user-namespace", False, output, remedy)


def _binfmt_check(architecture: str) -> CheckResult:
    entry_hint = {"arm64": "qemu-aarch64", "riscv64": "qemu-riscv64"}[architecture]
    root = Path("/proc/sys/fs/binfmt_misc")
    matches: list[str] = []
    if root.is_dir():
        for entry in root.iterdir():
            if entry.name in {"register", "status"} or not entry.is_file():
                continue
            try:
                content = entry.read_text(errors="replace")
            except OSError:
                continue
            if content.startswith("enabled") and (
                entry_hint in entry.name or entry_hint in content
            ):
                matches.append(entry.name)
    if matches:
        return CheckResult(
            f"binfmt:{architecture}", True, f"enabled via {', '.join(matches)}"
        )
    return CheckResult(
        f"binfmt:{architecture}",
        False,
        f"no enabled {entry_hint} binfmt handler",
        f"install qemu-user-static and run: sudo update-binfmts --enable {entry_hint}",
    )


def inspect_host(config: BuildConfig | None = None, *, stage: str = "all") -> list[CheckResult]:
    checks = [
        _command_check("tar"),
        _command_check("unshare", "util-linux"),
        _command_check("mount", "mount"),
        _command_check("umount", "mount"),
        _command_check("chroot", "coreutils"),
    ]
    if stage in {"bootstrap", "all"}:
        checks.append(_command_check("mmdebstrap"))
    format_name = config.output.format if config else "tar.zst"
    if format_name == "tar.zst":
        checks.append(_command_check("zstd"))
    else:
        checks.append(_command_check("xz", "xz-utils"))
    checks.append(_userns_check())
    if stage == "image" or (
        stage in {"customize", "all"}
        and (config is None or config.output.image.enabled)
    ):
        checks.append(_command_check("mke2fs", "e2fsprogs"))
        checks.append(_command_check("truncate", "coreutils"))
        checks.append(_command_check("e2fsck", "e2fsprogs"))
    if config:
        if stage in {"bootstrap", "all"} and not config.keyring.is_file():
            package = (
                "debian-archive-keyring"
                if config.distribution == "debian"
                else "ubuntu-keyring"
            )
            checks.append(
                CheckResult(
                    "archive-keyring",
                    False,
                    f"not found: {config.keyring}",
                    f"install {package} or set keyring in the configuration",
                )
            )
        else:
            checks.append(CheckResult("archive-keyring", True, str(config.keyring)))
        selections = config.device.packages
        if any(
            (
                selections.wifi,
                selections.vendor,
                selections.debug,
                selections.device,
                selections.refs,
            )
        ):
            checks.append(_command_check("dpkg-deb", "dpkg"))
        if stage != "image" and config.architecture != host_architecture():
            checks.append(_binfmt_check(config.architecture))
    return checks


def require_host(config: BuildConfig, *, stage: str) -> None:
    failures = [item for item in inspect_host(config, stage=stage) if not item.ok]
    if not failures:
        return
    lines = ["host capability check failed:"]
    for item in failures:
        lines.append(f"  - {item.name}: {item.detail}")
        if item.remedy:
            lines.append(f"    remedy: {item.remedy}")
    raise HostCapabilityError("\n".join(lines))


def doctor_summary(checks: Iterable[CheckResult]) -> str:
    lines = []
    for item in checks:
        marker = "OK" if item.ok else "FAIL"
        lines.append(f"[{marker}] {item.name}: {item.detail}")
        if item.remedy and not item.ok:
            lines.append(f"       remedy: {item.remedy}")
    return "\n".join(lines)
