from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from builder.core.config import ConfigError, load_config, parse_size
from tests.helpers import write_config


class ConfigTests(unittest.TestCase):
    def test_loads_supported_target_and_resolves_paths(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = load_config(write_config(root))
            self.assertEqual(config.distribution, "debian")
            self.assertEqual(config.suite, "trixie")
            self.assertEqual(config.architecture, "arm64")
            self.assertEqual(config.output.prebuilt_directory, root / "prebuilt")
            self.assertEqual(config.output.directory, root / "out/dist")
            self.assertEqual(config.output.log_directory, root / "out/logs")
            self.assertEqual(config.output.performance_directory, root / "out/perf")
            self.assertEqual(config.output.work_directory, root / "out/work")
            self.assertEqual(
                config.artifact_path("base"),
                root / "prebuilt/debian/trixie/base/arm64/rootfs.tar.zst",
            )
            self.assertEqual(config.effective_mirror, "https://deb.debian.org/debian")

    def test_rejects_distribution_suite_mismatch(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = write_config(
                Path(temporary), distribution="ubuntu", suite="trixie"
            )
            with self.assertRaisesRegex(ConfigError, "unsupported ubuntu suite"):
                load_config(path)

    def test_rejects_unknown_fields(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = write_config(Path(temporary), extra="mystery: true\n")
            with self.assertRaisesRegex(ConfigError, "unknown configuration"):
                load_config(path)

    def test_snapshot_url_and_timestamp(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = write_config(
                Path(temporary),
                extra=(
                    "snapshot:\n"
                    "  timestamp: '2026-07-01T12:30:45Z'\n"
                ),
            )
            config = load_config(path)
            self.assertEqual(config.snapshot.compact_timestamp, "20260701T123045Z")
            self.assertEqual(
                config.effective_mirror,
                "https://snapshot.debian.org/archive/debian/20260701T123045Z/",
            )

    def test_redacts_secrets(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = write_config(
                Path(temporary),
                extra=(
                    "apt:\n  proxy: https://user:secret@proxy.example:8443\n"
                    "system:\n"
                    "  users:\n"
                    "    - name: app\n"
                    "      password_hash: '$6$secret'\n"
                    "      authorized_keys: ['ssh-ed25519 AAAA test']\n"
                ),
            )
            redacted = load_config(path).effective_dict(redact=True)
            self.assertNotIn("secret", redacted["apt"]["proxy"])
            self.assertEqual(
                redacted["system"]["users"][0]["password_hash"], "<redacted>"
            )
            self.assertEqual(
                redacted["system"]["users"][0]["authorized_keys"], ["<redacted>"]
            )

    def test_image_size_parser(self) -> None:
        self.assertEqual(parse_size("512MiB", "size"), 512 * 1024**2)
        self.assertEqual(parse_size("2GiB", "size"), 2 * 1024**3)
        self.assertIsNone(parse_size("auto", "size", allow_auto=True))
        with self.assertRaises(ConfigError):
            parse_size("10MB", "size")

    def test_image_configuration(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            path = write_config(
                Path(temporary),
                extra=(
                    "  image:\n"
                    "    enabled: true\n"
                    "    size: auto\n"
                    "    minimum_size: 384MiB\n"
                    "    free_space: 64MiB\n"
                    "    label: test-rootfs\n"
                ),
            )
            config = load_config(path)
            self.assertTrue(config.output.image.enabled)
            self.assertEqual(config.output.image.minimum_size, 384 * 1024**2)

    def test_loads_explicit_rootfs_config_not_listed_by_device(self) -> None:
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
            with self.assertRaisesRegex(ConfigError, "unknown debian rootfs profile"):
                load_config(device, rootfs_distribution="debian", rootfs_profile="xfce")
            config = load_config(
                device,
                rootfs_distribution="debian",
                rootfs_profile="xfce",
                rootfs_config="configs/debian/trixie/xfce.yaml",
            )
            self.assertEqual(config.source_path, profile.resolve())
            self.assertEqual(config.entry_path, device.resolve())
            self.assertEqual(config.rootfs_distribution, "debian")
            self.assertEqual(config.rootfs_profile, "xfce")


if __name__ == "__main__":
    unittest.main()
