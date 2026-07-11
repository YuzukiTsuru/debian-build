from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from rootfs_builder.config import load_config
from rootfs_builder.errors import BuilderError
from rootfs_builder.firmware import apply_firmware
from rootfs_builder.overlay import apply_layers, validate_layer
from rootfs_builder.overlay import resolve_layers
from tests.helpers import write_config


class OverlayTests(unittest.TestCase):
    def test_later_layer_wins_and_conflict_is_recorded(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            first = root / "first"
            second = root / "second"
            rootfs = root / "rootfs"
            for directory in (first, second, rootfs):
                directory.mkdir()
            (first / "etc").mkdir()
            (second / "etc").mkdir()
            (first / "etc/value").write_text("first")
            (second / "etc/value").write_text("second")
            layers = [
                {"name": "first", "path": str(first)},
                {"name": "second", "path": str(second)},
            ]
            conflicts = apply_layers(rootfs, layers)
            self.assertEqual((rootfs / "etc/value").read_text(), "second")
            self.assertEqual(conflicts[0]["winning_layer"], "second")

    def test_rejects_symlink_that_escapes_layer(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            layer = Path(temporary) / "layer"
            layer.mkdir()
            os.symlink("../outside", layer / "bad")
            with self.assertRaisesRegex(BuilderError, "escapes rootfs"):
                validate_layer(layer)

    def test_refuses_destination_symlink_parent(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            layer = root / "layer"
            rootfs = root / "rootfs"
            (layer / "lib/firmware").mkdir(parents=True)
            (layer / "lib/firmware/test").write_text("data")
            (rootfs / "usr/lib").mkdir(parents=True)
            os.symlink("usr/lib", rootfs / "lib")
            with self.assertRaisesRegex(BuilderError, "canonical path"):
                apply_layers(rootfs, [{"name": "test", "path": str(layer)}])

    def test_resolves_extra_layers_and_firmware_overlay(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config_path = write_config(root)
            common = root / "common-overlay"
            firmware = root / "overlay-firmware"
            rootfs = root / "rootfs"
            (common / "etc").mkdir(parents=True)
            (common / "etc/common").write_text("common\n")
            (firmware / "usr/bin").mkdir(parents=True)
            (firmware / "usr/bin/hciattach").write_text("tool\n")
            (firmware / "wifi-firmware/rtl8723ds").mkdir(parents=True)
            (firmware / "wifi-firmware/rtl8723ds/rtl8723d_fw").write_text("fw\n")
            (firmware / "firmware.sh").write_text("#!/bin/sh\n")
            rootfs.mkdir()
            definition = root / "devices/test-device/device.yaml"
            definition.write_text(
                definition.read_text().replace(
                    "packages:\n",
                    "overlays:\n"
                    "  layers:\n"
                    "    - ../../common-overlay\n"
                    "firmware:\n"
                    "  directory: ../../overlay-firmware\n"
                    "  wifi: [PACKAGE_RTL8723DS_FIRMWARE]\n\n"
                    "packages:\n",
                ),
                encoding="utf-8",
            )

            config = load_config(config_path)
            layers = resolve_layers(config)
            conflicts = apply_layers(rootfs, layers)
            firmware_report = apply_firmware(rootfs, config)

            self.assertEqual(conflicts, [])
            self.assertEqual((rootfs / "etc/common").read_text(), "common\n")
            self.assertEqual((rootfs / "usr/bin/hciattach").read_text(), "tool\n")
            self.assertFalse((rootfs / "firmware.sh").exists())
            self.assertFalse((rootfs / "wifi-firmware").exists())
            self.assertEqual((rootfs / "lib/firmware/rtl8723d_fw").read_text(), "fw\n")
            self.assertEqual(firmware_report[0]["package"], "PACKAGE_RTL8723DS_FIRMWARE")


if __name__ == "__main__":
    unittest.main()
