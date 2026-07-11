from __future__ import annotations

import json
import os
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Mapping

from builder.core.config import BuildConfig
from builder.artifacts.metadata import sidecar_path


class PerfRecorder:
    def __init__(self) -> None:
        self.started = time.monotonic()
        self.events: list[dict[str, Any]] = []

    @contextmanager
    def measure(
        self, name: str, details: Mapping[str, Any] | None = None
    ) -> Iterator[None]:
        started = time.monotonic()
        status = "ok"
        try:
            yield
        except Exception:
            status = "failed"
            raise
        finally:
            event: dict[str, Any] = {
                "name": name,
                "duration_seconds": round(time.monotonic() - started, 6),
                "status": status,
            }
            if details:
                event["details"] = dict(details)
            self.events.append(event)

    def report(self) -> dict[str, Any]:
        return {
            "total_seconds": round(time.monotonic() - self.started, 6),
            "events": self.events,
        }


def write_performance(
    config: BuildConfig,
    artifact: Path,
    *,
    stage: str,
    report: Mapping[str, Any],
) -> Path:
    payload = {
        "schema_version": 1,
        "stage": stage,
        "artifact": artifact.name,
        "target": {
            "distribution": config.distribution,
            "suite": config.suite,
            "architecture": config.architecture,
            "device": None if stage == "bootstrap" else config.device.name,
        },
        **dict(report),
    }
    content = json.dumps(payload, indent=2, sort_keys=True) + "\n"
    sidecar = sidecar_path(artifact, "perf.json")
    performance = config.output.performance_directory / f"{artifact.name}.perf.json"
    for target in (sidecar, performance):
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        temporary.write_text(content, encoding="utf-8")
        os.replace(temporary, target)
    return performance
