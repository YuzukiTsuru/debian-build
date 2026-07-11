from __future__ import annotations

import io
import shutil
import tempfile
import unittest
from pathlib import Path

from builder.core.config import load_config
from builder.artifacts.filesystem_image import create_sparse_ext4
from tests.helpers import write_config


@unittest.skipUnless(shutil.which("mke2fs") and shutil.which("e2fsck"), "e2fsprogs is required")
class ImageTests(unittest.TestCase):
    def test_creates_valid_sparse_ext4_image(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            rootfs = root / "rootfs"
            (rootfs / "etc").mkdir(parents=True)
            (rootfs / "etc/test").write_text("image content\n")
            config = load_config(
                write_config(
                    root,
                    extra=(
                        "  image:\n"
                        "    enabled: true\n"
                        "    size: 64MiB\n"
                        "    minimum_size: 64MiB\n"
                        "    free_space: 8MiB\n"
                        "    label: test-rootfs\n"
                    ),
                )
            )
            image = root / "test.img"
            details = create_sparse_ext4(rootfs, image, config, log=io.StringIO())
            self.assertEqual(image.stat().st_size, 64 * 1024**2)
            self.assertTrue(details["sparse"])
            self.assertLess(image.stat().st_blocks * 512, image.stat().st_size)


if __name__ == "__main__":
    unittest.main()
