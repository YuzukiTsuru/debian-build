from __future__ import annotations

from dataclasses import dataclass


SUPPORTED_ARCHITECTURES = ("arm64", "riscv64")


@dataclass(frozen=True)
class DistributionDefaults:
    suite: str
    supported_suites: tuple[str, ...]
    mirror: str
    components: tuple[str, ...]
    keyring: str
    snapshot_template: str


DISTRIBUTIONS: dict[str, DistributionDefaults] = {
    "debian": DistributionDefaults(
        suite="trixie",
        supported_suites=("trixie",),
        mirror="https://deb.debian.org/debian",
        components=("main",),
        keyring="/usr/share/keyrings/debian-archive-keyring.gpg",
        snapshot_template="https://snapshot.debian.org/archive/debian/{timestamp}/",
    ),
    "ubuntu": DistributionDefaults(
        suite="noble",
        supported_suites=("noble",),
        mirror="https://ports.ubuntu.com/ubuntu-ports",
        components=("main", "universe"),
        keyring="/usr/share/keyrings/ubuntu-archive-keyring.gpg",
        snapshot_template="https://snapshot.ubuntu.com/ubuntu/{timestamp}/",
    ),
}


ARCH_ALIASES = {
    "aarch64": "arm64",
    "arm64": "arm64",
    "riscv64": "riscv64",
    "x86_64": "amd64",
    "amd64": "amd64",
}
