from __future__ import annotations

import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from rootfs_builder.command import run_pipeline


class CommandTests(unittest.TestCase):
    def test_pipeline_can_tail_mmdebstrap_dpkg_log(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            mmdebstrap_tempdir = root / "mmdebstrap.fake"
            producer = [
                sys.executable,
                "-c",
                textwrap.dedent(
                    """\
                    import sys
                    import time
                    from pathlib import Path

                    tempdir = Path(sys.argv[1])
                    dpkg_log = tempdir / "var/log/dpkg.log"
                    dpkg_log.parent.mkdir(parents=True)
                    print(f"I: using {tempdir} as tempdir", file=sys.stderr, flush=True)
                    for package in ("alpha", "beta"):
                        with dpkg_log.open("a", encoding="utf-8") as stream:
                            stream.write(f"configure {package}:all 1.0 <none>\\n")
                            stream.flush()
                        time.sleep(0.4)
                    sys.stdout.buffer.write(b"payload")
                    sys.stdout.buffer.flush()
                    """
                ),
                str(mmdebstrap_tempdir),
            ]
            consumer = [
                sys.executable,
                "-c",
                "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())",
            ]
            output = root / "out.bin"
            log = io.StringIO()

            run_pipeline(
                producer,
                consumer,
                output,
                log=log,
                tail_mmdebstrap_dpkg_log=True,
            )

            self.assertEqual(output.read_bytes(), b"payload")
            self.assertIn("configure alpha:all", log.getvalue())
            self.assertIn("configure beta:all", log.getvalue())


if __name__ == "__main__":
    unittest.main()
