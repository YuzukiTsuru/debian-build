from __future__ import annotations

import io
import logging
import os
import unittest
from unittest import mock

from builder.utils.log import configure_logging, format_log_command


class TtyStringIO(io.StringIO):
    def isatty(self) -> bool:
        return True


class LogTests(unittest.TestCase):
    def tearDown(self) -> None:
        logging.basicConfig(handlers=[], force=True)

    def test_configure_logging_can_force_color(self) -> None:
        stream = io.StringIO()

        configure_logging(1, stream=stream, color=True)
        logging.getLogger("test").info("hello")

        output = stream.getvalue()
        self.assertIn("\033[", output)
        self.assertIn("INFO", output)
        self.assertIn("hello", output)

    def test_configure_logging_can_disable_color(self) -> None:
        stream = TtyStringIO()

        configure_logging(1, stream=stream, color=False)
        logging.getLogger("test").info("hello")

        self.assertNotIn("\033[", stream.getvalue())

    def test_no_color_environment_disables_auto_color(self) -> None:
        stream = TtyStringIO()
        environment = dict(os.environ)
        environment["NO_COLOR"] = "1"
        environment.pop("FORCE_COLOR", None)
        environment.pop("CLICOLOR_FORCE", None)

        with mock.patch.dict(os.environ, environment, clear=True):
            configure_logging(1, stream=stream)
            logging.getLogger("test").info("hello")

        self.assertNotIn("\033[", stream.getvalue())

    def test_format_log_command_redacts_password_and_proxy_credentials(self) -> None:
        command = [
            "useradd",
            "--password",
            "$6$secret",
            "http_proxy=http://user:pass@proxy.example:3142",
        ]

        rendered = format_log_command(command)

        self.assertIn("--password '<redacted>'", rendered)
        self.assertIn("<redacted>@proxy.example:3142", rendered)
        self.assertNotIn("$6$secret", rendered)
        self.assertNotIn("user:pass", rendered)


if __name__ == "__main__":
    unittest.main()
