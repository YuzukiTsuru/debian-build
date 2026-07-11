from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path

from builder.core.config import load_config
from builder.artifacts.perf import PerfRecorder, write_performance
from tests.helpers import write_config


class PerfTests(unittest.TestCase):
    def test_records_events_and_writes_both_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            config = load_config(write_config(root))
            artifact = root / "artifact.tar.zst"
            artifact.write_bytes(b"artifact")
            recorder = PerfRecorder()
            with recorder.measure("device_deb_install", {"packages": ["test"]}):
                time.sleep(0.001)
            report = recorder.report()
            output = write_performance(
                config, artifact, stage="customize", report=report
            )
            self.assertTrue(output.is_file())
            self.assertTrue(Path(f"{artifact}.perf.json").is_file())
            data = json.loads(output.read_text())
            self.assertEqual(data["events"][0]["name"], "device_deb_install")
            self.assertGreater(data["events"][0]["duration_seconds"], 0)


if __name__ == "__main__":
    unittest.main()
