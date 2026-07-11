from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from rootfs_builder.config import load_config
from rootfs_builder.device_packages import resolve_device_packages
from rootfs_builder.errors import BuilderError
from tests.helpers import write_config


def build_deb(path: Path, package: str, architecture: str) -> None:
    source = path.parent / f"source-{package}"
    (source / "DEBIAN").mkdir(parents=True)
    (source / "usr/share" / package).mkdir(parents=True)
    (source / "DEBIAN/control").write_text(
        f"""\
Package: {package}
Version: 1.0
Section: misc
Priority: optional
Architecture: {architecture}
Maintainer: Test <test@example.invalid>
Description: rootfs-builder test package
""",
        encoding="utf-8",
    )
    (source / "usr/share" / package / "installed").write_text("yes\n")
    subprocess.run(
        ["dpkg-deb", "--build", "--root-owner-group", str(source), str(path)],
        stdout=subprocess.DEVNULL,
        check=True,
    )


@unittest.skipUnless(shutil.which("dpkg-deb"), "dpkg-deb is required")
class DevicePackageTests(unittest.TestCase):
    def test_resolves_common_and_private_packages_with_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_config(root)
            wifi = root / "devices/common/packages/wifi/wifi-test_1.0_all.deb"
            private = root / "devices/test-device/packages/board-test_1.0_arm64.deb"
            build_deb(wifi, "wifi-test", "all")
            build_deb(private, "board-test", "arm64")
            (root / "devices/test-device/device.yaml").write_text(
                """\
version: 1
name: test-device
architectures: [arm64]
distributions: [debian]
packages:
  install_mode: install
  common:
    wifi: ["wifi-test_*.deb"]
    vendor: []
    debug: []
  device: ["board-test_*.deb"]
""",
                encoding="utf-8",
            )
            packages = resolve_device_packages(load_config(config_path))
            self.assertEqual(
                [(item["package"], item["category"]) for item in packages],
                [("wifi-test", "common:wifi"), ("board-test", "device")],
            )
            self.assertTrue(all(len(item["sha256"]) == 64 for item in packages))

    def test_rejects_wrong_package_architecture(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_config(root)
            package = root / "devices/test-device/packages/wrong_1.0_riscv64.deb"
            build_deb(package, "wrong-architecture", "riscv64")
            definition = root / "devices/test-device/device.yaml"
            definition.write_text(
                definition.read_text().replace("device: []", 'device: ["wrong_*.deb"]'),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(BuilderError, "expected arm64 or all"):
                resolve_device_packages(load_config(config_path))

    def test_unmatched_selector_is_an_error(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_config(root)
            definition = root / "devices/test-device/device.yaml"
            definition.write_text(
                definition.read_text().replace(
                    "wifi: []", 'wifi: ["missing_*.deb"]'
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(BuilderError, "matched nothing"):
                resolve_device_packages(load_config(config_path))


if __name__ == "__main__":
    unittest.main()
