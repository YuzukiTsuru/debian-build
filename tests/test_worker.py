from __future__ import annotations

import os
import tempfile
import unittest
from pathlib import Path

from builder.core.errors import BuilderError
from builder.runtime.worker import _write_text


class WorkerTests(unittest.TestCase):
    def test_writes_through_relative_symlink_inside_rootfs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            rootfs = Path(temporary) / "rootfs"
            (rootfs / "etc/default").mkdir(parents=True)
            os.symlink("../locale.conf", rootfs / "etc/default/locale")

            _write_text(
                rootfs / "etc/default/locale",
                "LANG=en_US.UTF-8\n",
                rootfs=rootfs,
            )

            self.assertTrue((rootfs / "etc/default/locale").is_symlink())
            self.assertEqual(
                (rootfs / "etc/locale.conf").read_text(encoding="utf-8"),
                "LANG=en_US.UTF-8\n",
            )

    def test_writes_through_absolute_symlink_inside_rootfs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            rootfs = Path(temporary) / "rootfs"
            (rootfs / "etc/default").mkdir(parents=True)
            os.symlink("/etc/locale.conf", rootfs / "etc/default/locale")

            _write_text(
                rootfs / "etc/default/locale",
                "LANG=C.UTF-8\n",
                rootfs=rootfs,
            )

            self.assertEqual(
                (rootfs / "etc/locale.conf").read_text(encoding="utf-8"),
                "LANG=C.UTF-8\n",
            )

    def test_rejects_symlink_escaping_rootfs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            rootfs = Path(temporary) / "rootfs"
            outside = Path(temporary) / "outside"
            (rootfs / "etc/default").mkdir(parents=True)
            outside.mkdir()
            os.symlink("../../../outside/locale", rootfs / "etc/default/locale")

            with self.assertRaisesRegex(BuilderError, "escaping rootfs"):
                _write_text(
                    rootfs / "etc/default/locale",
                    "LANG=C.UTF-8\n",
                    rootfs=rootfs,
                )
            self.assertFalse((outside / "locale").exists())


if __name__ == "__main__":
    unittest.main()
