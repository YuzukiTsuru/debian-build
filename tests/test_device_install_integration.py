from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from builder.artifacts.archive import extract_member
from builder.core.config import load_config
from builder.build.customize import customize
from builder.artifacts.metadata import package_inventory
from tests.helpers import write_config
from tests.test_device_packages import build_deb


@unittest.skipUnless(
    os.environ.get("ROOTFS_INTEGRATION_BASE"),
    "set ROOTFS_INTEGRATION_BASE to run chroot package installation",
)
class DeviceInstallIntegrationTests(unittest.TestCase):
    def test_installs_local_deb_and_records_install_perf(self) -> None:
        base = Path(os.environ["ROOTFS_INTEGRATION_BASE"]).resolve()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_config(root)
            package = root / "devices/test-device/packages/board-test_1.0_all.deb"
            build_deb(package, "board-test", "all")
            definition = root / "devices/test-device/device.yaml"
            definition.write_text(
                definition.read_text().replace(
                    "device: []", 'device: ["board-test_*.deb"]'
                ),
                encoding="utf-8",
            )
            config = load_config(config_path)
            output = root / "out/dist/device-install.tar.zst"
            result = customize(
                config,
                base,
                output=output,
                create_image=False,
            )
            self.assertEqual(
                extract_member(result.artifact, {"usr/share/board-test/installed"}),
                b"yes\n",
            )
            installed = {item["package"] for item in package_inventory(result.artifact)}
            self.assertIn("board-test", installed)
            perf = json.loads(Path(f"{result.artifact}.perf.json").read_text())
            events = {item["name"]: item for item in perf["events"]}
            self.assertIn("device_deb_install", events)
            packages = events["device_deb_install"]["details"]["packages"]
            self.assertEqual(packages[0]["package"], "board-test")


if __name__ == "__main__":
    unittest.main()
