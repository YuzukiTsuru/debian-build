from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from rootfs_builder.errors import BuilderError
from rootfs_builder.overlay import apply_layers, validate_layer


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


if __name__ == "__main__":
    unittest.main()
