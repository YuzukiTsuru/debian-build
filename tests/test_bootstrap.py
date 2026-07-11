from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from rootfs_builder.bootstrap import mmdebstrap_command
from rootfs_builder.config import load_config
from tests.helpers import write_config


class BootstrapCommandTests(unittest.TestCase):
    def test_builds_cross_arch_command_without_persisting_proxy(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            config = load_config(
                write_config(
                    Path(temporary),
                    extra=(
                        "apt:\n  retries: 7\n  proxy: http://proxy.example:3142\n"
                        "packages:\n  base: [ca-certificates]\n"
                    ),
                )
            )
            command = mmdebstrap_command(config)
            self.assertIn("--mode=unshare", command)
            self.assertIn("--architectures=arm64", command)
            self.assertIn("--include=apt,ca-certificates", command)
            self.assertFalse(any("proxy.example" in item for item in command))
            self.assertEqual(command[-3:], ["trixie", "-", config.effective_mirror])


if __name__ == "__main__":
    unittest.main()
