from __future__ import annotations

import logging
import os
import shlex
import subprocess
import tempfile
from pathlib import Path
from typing import IO, Mapping, Sequence

from rootfs_builder.errors import CommandError


LOG = logging.getLogger(__name__)


def format_command(command: Sequence[str]) -> str:
    return shlex.join(str(item) for item in command)


def run(
    command: Sequence[str],
    *,
    env: Mapping[str, str] | None = None,
    cwd: Path | None = None,
    log: IO[str] | None = None,
    check: bool = True,
    capture: bool = False,
) -> subprocess.CompletedProcess[str]:
    rendered = format_command(command)
    LOG.debug("running: %s", rendered)
    if log:
        log.write(f"$ {rendered}\n")
        log.flush()
    process_env = os.environ.copy()
    if env:
        process_env.update({str(key): str(value) for key, value in env.items()})
    result = subprocess.run(
        [str(item) for item in command],
        cwd=str(cwd) if cwd else None,
        env=process_env,
        text=True,
        stdout=subprocess.PIPE if capture or log else None,
        stderr=subprocess.STDOUT if capture or log else None,
        check=False,
    )
    if result.stdout:
        if log:
            log.write(result.stdout)
            if not result.stdout.endswith("\n"):
                log.write("\n")
            log.flush()
        elif capture:
            LOG.debug("output: %s", result.stdout.rstrip())
    if check and result.returncode:
        detail = ""
        if result.stdout:
            tail = result.stdout.strip().splitlines()[-12:]
            detail = "\n" + "\n".join(tail)
        raise CommandError(
            f"command failed with exit code {result.returncode}: {rendered}{detail}"
        )
    return result


def run_pipeline(
    producer: Sequence[str],
    consumer: Sequence[str],
    output: Path,
    *,
    env: Mapping[str, str] | None = None,
    log: IO[str] | None = None,
) -> None:
    producer_text = format_command(producer)
    consumer_text = format_command(consumer)
    LOG.debug("running pipeline: %s | %s", producer_text, consumer_text)
    if log:
        log.write(f"$ {producer_text} | {consumer_text} > {shlex.quote(str(output))}\n")
        log.flush()
    process_env = os.environ.copy()
    if env:
        process_env.update({str(key): str(value) for key, value in env.items()})
    output.parent.mkdir(parents=True, exist_ok=True)
    # Do not pipe stderr without draining it: mmdebstrap can emit enough
    # diagnostics to fill a pipe and deadlock the whole producer/consumer
    # chain. A regular file gives both children an unbounded shared sink.
    error_stream = log.buffer if log and hasattr(log, "buffer") else None
    temporary_errors = None
    if error_stream is None:
        temporary_errors = tempfile.TemporaryFile()
        error_stream = temporary_errors
    with output.open("wb") as stream:
        first = subprocess.Popen(
            [str(item) for item in producer],
            stdout=subprocess.PIPE,
            stderr=error_stream,
            env=process_env,
        )
        assert first.stdout is not None
        second = subprocess.Popen(
            [str(item) for item in consumer],
            stdin=first.stdout,
            stdout=stream,
            stderr=error_stream,
            env=process_env,
        )
        first.stdout.close()
        second.wait()
        first.wait()
    error_text = ""
    if temporary_errors is not None:
        temporary_errors.seek(0)
        error_text = temporary_errors.read().decode(errors="replace")
        temporary_errors.close()
    elif log:
        log.flush()
    if first.returncode or second.returncode:
        output.unlink(missing_ok=True)
        tail = "\n".join(error_text.strip().splitlines()[-15:])
        raise CommandError(
            "pipeline failed "
            f"(producer={first.returncode}, consumer={second.returncode}): "
            f"{producer_text} | {consumer_text}"
            + (f"\n{tail}" if tail else "")
        )
