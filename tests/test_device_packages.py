from __future__ import annotations

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from builder.core.config import load_config
from builder.inputs.device_packages import resolve_device_packages
from builder.core.errors import BuilderError
from builder.artifacts.perf import PerfRecorder
from builder.runtime.worker import stage_device_package_payloads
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
    def test_resolves_refs_and_private_packages_with_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_config(root)
            wifi = root / "packages/common/wifi/wifi-test_1.0_all.deb"
            private = root / "devices/test-device/packages/board-test_1.0_arm64.deb"
            build_deb(wifi, "wifi-test", "all")
            build_deb(private, "board-test", "arm64")
            definition = root / "devices/test-device/device.yaml"
            definition.write_text(
                definition.read_text().replace(
                    "packages:\n",
                    "packages:\n"
                    "  refs:\n"
                    "    - path: wifi/wifi-test_*.deb\n"
                    "      category: wifi\n",
                ).replace("device: []", 'device: ["board-test_*.deb"]'),
                encoding="utf-8",
            )
            packages = resolve_device_packages(load_config(config_path))
            self.assertEqual(
                [(item["package"], item["category"]) for item in packages],
                [("board-test", "device"), ("wifi-test", "wifi")],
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
                    "packages:\n",
                    "packages:\n"
                    "  refs:\n"
                    "    - path: wifi/missing_*.deb\n",
                ),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(BuilderError, "matched nothing"):
                resolve_device_packages(load_config(config_path))

    def test_resolves_yaml_package_refs_and_stages_deferred_packages(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_config(root)
            package_root = root / "packages"
            common = package_root / "common/multimedia/arm64"
            platform = package_root / "debian-trixie/platform/arm64"
            select = package_root / "common/select/arm64"
            first_boot = common / "first_1.0_all.deb"
            platform_deb = platform / "platform_1.0_arm64.deb"
            select_deb = select / "select_1.0_all.deb"
            build_deb(first_boot, "first", "all")
            build_deb(platform_deb, "platform", "arm64")
            build_deb(select_deb, "select", "all")
            definition = root / "devices/test-device/device.yaml"
            definition.write_text(
                definition.read_text().replace(
                    "packages:\n",
                    "packages:\n"
                    "  refs:\n"
                    "    - path: multimedia/arm64/*.deb\n"
                    "      install: first-boot\n"
                    "      priority: 2\n"
                    "      category: multimedia\n"
                    "    - path: platform/arm64/platform_1.0_arm64.deb\n"
                    "      source: debian-trixie\n"
                    "      install: first-boot\n"
                    "      priority: 4\n"
                    "      category: platform\n"
                    "    - path: select/arm64/select_1.0_all.deb\n"
                    "      install: select\n",
                ),
                encoding="utf-8",
            )

            packages = resolve_device_packages(load_config(config_path))
            self.assertEqual(
                [(item["package"], item["install_action"], item.get("priority")) for item in packages],
                [
                    ("first", "first-boot", 2),
                    ("platform", "first-boot", 4),
                    ("select", "select", 3),
                ],
            )
            self.assertEqual(
                [(item["package"], item.get("package_source")) for item in packages],
                [
                    ("first", "common"),
                    ("platform", "debian-trixie"),
                    ("select", "common"),
                ],
            )

            rootfs = root / "rootfs"
            rootfs.mkdir()
            stage_device_package_payloads(rootfs, packages, PerfRecorder())
            self.assertTrue((rootfs / "packages/first-boot/2/first_1.0_all.deb").is_file())
            self.assertTrue(
                (rootfs / "packages/first-boot/4/platform_1.0_arm64.deb").is_file()
            )
            self.assertTrue((rootfs / "packages/select/select_1.0_all.deb").is_file())


if __name__ == "__main__":
    unittest.main()
