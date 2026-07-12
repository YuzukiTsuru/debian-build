from __future__ import annotations

import io
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

from builder.core.command import TeeLog, run, run_pipeline


class CommandTests(unittest.TestCase):
    def test_command_log_redacts_sensitive_arguments(self) -> None:
        log = io.StringIO()

        run(
            [
                sys.executable,
                "-c",
                "print('ok')",
                "--password",
                "secret-hash",
                "http_proxy=http://user:pass@proxy.example:3142",
            ],
            log=log,
        )

        output = log.getvalue()
        self.assertIn("--password '<redacted>'", output)
        self.assertIn("<redacted>@proxy.example:3142", output)
        self.assertNotIn("secret-hash", output)
        self.assertNotIn("user:pass", output)

    def test_tee_log_writes_all_log_streams(self) -> None:
        first = io.StringIO()
        second = io.StringIO()
        console = io.StringIO()

        log = TeeLog(first, second, console=console)
        log.write("hello\n")

        self.assertEqual(first.getvalue(), "hello\n")
        self.assertEqual(second.getvalue(), "hello\n")
        self.assertEqual(console.getvalue(), "hello\n")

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

    def test_command_heartbeat_logs_idle_process(self) -> None:
        log = io.StringIO()

        run(
            [sys.executable, "-c", "import time; time.sleep(0.3)"],
            log=log,
            heartbeat_interval=0.1,
            heartbeat_label="test command",
        )

        self.assertIn("[heartbeat] test command still running", log.getvalue())

    def test_pipeline_heartbeat_logs_idle_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            producer = [
                sys.executable,
                "-c",
                "import sys, time; time.sleep(0.3); sys.stdout.buffer.write(b'payload')",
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
                heartbeat_interval=0.1,
                heartbeat_label="test pipeline",
            )

            self.assertEqual(output.read_bytes(), b"payload")
            self.assertIn("[heartbeat] test pipeline still running", log.getvalue())


if __name__ == "__main__":
    unittest.main()
