from __future__ import annotations

import io
import tarfile
import tempfile
import unittest
from pathlib import Path

from builder.artifacts.archive import ArchiveError, extract_member, validate_archive
from builder.artifacts.metadata import os_release, package_inventory
from tests.helpers import make_rootfs_archive


class ArchiveTests(unittest.TestCase):
    def test_validates_and_inspects_rootfs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "rootfs.tar.xz"
            make_rootfs_archive(archive)
            details = validate_archive(archive)
            self.assertEqual(details["entries"], 3)
            self.assertEqual(os_release(archive)["ID"], "debian")
            self.assertEqual(package_inventory(archive)[0]["package"], "base-files")

    def test_rejects_parent_path(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "unsafe.tar.xz"
            with tarfile.open(archive, "w:xz") as stream:
                info = tarfile.TarInfo("../escape")
                info.size = 1
                stream.addfile(info, io.BytesIO(b"x"))
            with self.assertRaisesRegex(ArchiveError, "unsafe archive member"):
                validate_archive(archive)

    def test_rejects_escaping_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "unsafe.tar.xz"
            with tarfile.open(archive, "w:xz") as stream:
                info = tarfile.TarInfo("link")
                info.type = tarfile.SYMTYPE
                info.linkname = "../outside"
                stream.addfile(info)
            with self.assertRaisesRegex(ArchiveError, "link target escapes"):
                validate_archive(archive)

    def test_rejects_member_below_earlier_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            archive = Path(temporary) / "unsafe.tar.xz"
            with tarfile.open(archive, "w:xz") as stream:
                link = tarfile.TarInfo("escape")
                link.type = tarfile.SYMTYPE
                link.linkname = "/tmp"
                stream.addfile(link)
                child = tarfile.TarInfo("escape/file")
                child.size = 1
                stream.addfile(child, io.BytesIO(b"x"))
            with self.assertRaisesRegex(ArchiveError, "traverses an earlier symlink"):
                validate_archive(archive)


if __name__ == "__main__":
    unittest.main()
