from __future__ import annotations

import io
import tarfile
from pathlib import Path


def write_config(
    directory: Path,
    *,
    distribution: str = "debian",
    suite: str = "trixie",
    architecture: str = "arm64",
    extra: str = "",
) -> Path:
    (directory / "packages").mkdir(parents=True, exist_ok=True)
    (directory / "devices/test-device/overlays").mkdir(parents=True, exist_ok=True)
    (directory / "devices/test-device/packages").mkdir(parents=True, exist_ok=True)
    rootfs_path = directory / "rootfs.yaml"
    (directory / "devices/test-device/device.yaml").write_text(
        f"""\
version: 1
name: test-device
architectures: [{architecture}]
rootfs:
  {distribution}:
    default: base
    profiles:
      base: rootfs.yaml
packages:
  install_mode: install
  device: []
""",
        encoding="utf-8",
    )
    rootfs_path.write_text(
        f"""\
version: 1
name: test
distribution: {distribution}
suite: {suite}
architecture: {architecture}
output:
  directory: out/dist
  prebuilt_directory: prebuilt
  log_directory: out/logs
  performance_directory: out/perf
  work_directory: work
  cache_directory: cache
{extra}
""",
        encoding="utf-8",
    )
    return directory / "devices/test-device/device.yaml"


def make_rootfs_archive(path: Path) -> None:
    members = {
        "etc/os-release": b'ID=debian\nPRETTY_NAME="Test Debian"\n',
        "var/lib/dpkg/status": (
            b"Package: base-files\nStatus: install ok installed\n"
            b"Architecture: arm64\nVersion: 1.0\n\n"
        ),
        "bin/true": b"not-an-executable",
    }
    with tarfile.open(path, "w:xz") as archive:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = 0o755 if name == "bin/true" else 0o644
            archive.addfile(info, io.BytesIO(data))
