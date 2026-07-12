from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from builder.artifacts.metadata import artifact_log_path
from builder.core.config import load_config
from tests.helpers import write_config


class MetadataTests(unittest.TestCase):
    def test_artifact_log_path_uses_relative_output_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = load_config(write_config(root))

            base = root / "prebuilt/debian/trixie/base/arm64/rootfs.tar.zst"
            xfce = root / "prebuilt/debian/trixie/xfce/arm64/rootfs.tar.zst"

            self.assertEqual(
                artifact_log_path(config, base),
                root / "out/logs/debian-trixie-base-arm64-rootfs.tar.zst.log",
            )
            self.assertEqual(
                artifact_log_path(config, xfce),
                root / "out/logs/debian-trixie-xfce-arm64-rootfs.tar.zst.log",
            )


if __name__ == "__main__":
    unittest.main()
