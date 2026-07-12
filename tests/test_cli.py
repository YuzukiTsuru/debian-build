from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from builder.cli import _device_rootfs_choices
from tests.helpers import write_config


class CliTests(unittest.TestCase):
    def test_interactive_choices_include_unsupported_rootfs_configs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            device = write_config(root)
            profile = root / "configs/debian/trixie/xfce.yaml"
            profile.parent.mkdir(parents=True, exist_ok=True)
            profile.write_text(
                """\
version: 1
name: xfce
distribution: debian
suite: trixie
""",
                encoding="utf-8",
            )

            _default, distributions = _device_rootfs_choices(device)
            debian = next(item for item in distributions if item.distribution == "debian")
            unsupported = [
                (label, choice)
                for label, choice in debian.profiles
                if choice.config_path == profile.resolve()
            ]

            self.assertEqual(len(unsupported), 1)
            label, choice = unsupported[0]
            self.assertIn("unsupported", label)
            self.assertEqual(choice.profile, "xfce")
            self.assertFalse(choice.supported)


if __name__ == "__main__":
    unittest.main()
