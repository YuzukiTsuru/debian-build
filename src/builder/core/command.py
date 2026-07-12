from __future__ import annotations

import logging
import os
import re
import shlex
import subprocess
import sys
import threading
import time
from collections import deque
from pathlib import Path
from typing import IO, BinaryIO, Mapping, Sequence

from builder.core.errors import CommandError
from builder.utils.log import format_log_command


LOG = logging.getLogger(__name__)
_MMDEBSTRAP_TEMPDIR_RE = re.compile(r"^I: using (.+) as tempdir$")


class TeeLog:
    def __init__(self, *logs: IO[str], console: IO[str] | None = None) -> None:
        if not logs:
            raise ValueError("TeeLog requires at least one log stream")
        self.logs = logs
        self.log = logs[0]
        self.console = console or sys.stderr

    def write(self, value: str) -> int:
        written = 0
        for log in self.logs:
            current = log.write(value)
            log.flush()
            if log is self.log:
                written = current
        if self.console is not None:
            self.console.write(value)
            self.console.flush()
        return written

    def flush(self) -> None:
        for log in self.logs:
            log.flush()
        if self.console is not None:
            self.console.flush()

    def __getattr__(self, name: str):
        return getattr(self.log, name)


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
    heartbeat_interval: float | None = None,
    heartbeat_label: str | None = None,
) -> subprocess.CompletedProcess[str]:
    log_rendered = format_log_command(command)
    LOG.debug("running: %s", log_rendered)
    if log:
        log.write(f"$ {log_rendered}\n")
        log.flush()
    process_env = os.environ.copy()
    if env:
        process_env.update({str(key): str(value) for key, value in env.items()})
    if not (capture or log):
        result = subprocess.run(
            [str(item) for item in command],
            cwd=str(cwd) if cwd else None,
            env=process_env,
            text=True,
            check=False,
        )
        if check and result.returncode:
            raise CommandError(
                f"command failed with exit code {result.returncode}: {log_rendered}"
            )
        return result
    process = subprocess.Popen(
        [str(item) for item in command],
        cwd=str(cwd) if cwd else None,
        env=process_env,
        text=True,
        stdout=subprocess.PIPE if capture or log else None,
        stderr=subprocess.STDOUT if capture or log else None,
    )
    output: list[str] = []
    tail: deque[str] = deque(maxlen=12)
    last_chunk = ""
    log_lock = threading.Lock()
    stop_event = threading.Event()
    last_activity = [time.monotonic()]
    heartbeat = _start_heartbeat(
        log=log,
        tail=tail,
        lock=log_lock,
        stop_event=stop_event,
        last_activity=last_activity,
        interval=heartbeat_interval,
        label=heartbeat_label or "command",
    )
    assert process.stdout is not None
    try:
        with process.stdout:
            for chunk in process.stdout:
                last_chunk = chunk
                with log_lock:
                    last_activity[0] = time.monotonic()
                    if log:
                        log.write(chunk)
                        log.flush()
                    if capture:
                        output.append(chunk)
                    tail.extend(chunk.rstrip("\n").splitlines())
        returncode = process.wait()
        if log and last_chunk and not last_chunk.endswith("\n"):
            with log_lock:
                log.write("\n")
                log.flush()
    finally:
        stop_event.set()
        if heartbeat:
            heartbeat.join()
    stdout = "".join(output) if capture else None
    if capture and stdout:
        LOG.debug("output: %s", stdout.rstrip())
    if check and returncode:
        detail = ""
        if tail:
            detail = "\n" + "\n".join(tail)
        raise CommandError(
            f"command failed with exit code {returncode}: {log_rendered}{detail}"
        )
    return subprocess.CompletedProcess(
        [str(item) for item in command],
        returncode,
        stdout=stdout,
        stderr=None,
    )


def _drain_binary_stream(
    stream: BinaryIO,
    *,
    log: IO[str] | None,
    tail: deque[str],
    lock: threading.Lock,
    mmdebstrap_tailers: set[Path] | None = None,
    stop_event: threading.Event | None = None,
    tailer_threads: list[threading.Thread] | None = None,
    last_activity: list[float] | None = None,
) -> None:
    try:
        for chunk in iter(stream.readline, b""):
            text = chunk.decode(errors="replace")
            with lock:
                if last_activity is not None:
                    last_activity[0] = time.monotonic()
                if log:
                    try:
                        log.write(text)
                        log.flush()
                    except ValueError:
                        pass
                tail.extend(text.rstrip("\n").splitlines())
            if mmdebstrap_tailers is not None and stop_event is not None and tailer_threads is not None:
                for line in text.splitlines():
                    match = _MMDEBSTRAP_TEMPDIR_RE.match(line)
                    if not match:
                        continue
                    path = Path(match.group(1)) / "var/log/dpkg.log"
                    with lock:
                        if path in mmdebstrap_tailers:
                            continue
                        mmdebstrap_tailers.add(path)
                    thread = threading.Thread(
                        target=_tail_text_file,
                        kwargs={
                            "path": path,
                            "log": log,
                            "tail": tail,
                            "lock": lock,
                            "stop_event": stop_event,
                            "last_activity": last_activity,
                        },
                        daemon=True,
                    )
                    thread.start()
                    tailer_threads.append(thread)
    finally:
        stream.close()


def _tail_text_file(
    *,
    path: Path,
    log: IO[str] | None,
    tail: deque[str],
    lock: threading.Lock,
    stop_event: threading.Event,
    last_activity: list[float] | None = None,
) -> None:
    offset = 0
    while True:
        if path.is_file():
            with path.open("r", encoding="utf-8", errors="replace") as stream:
                size = path.stat().st_size
                if offset > size:
                    offset = 0
                stream.seek(offset)
                while True:
                    line = stream.readline()
                    if not line:
                        break
                    with lock:
                        if last_activity is not None:
                            last_activity[0] = time.monotonic()
                        if log:
                            try:
                                log.write(line)
                                log.flush()
                            except ValueError:
                                pass
                        tail.extend(line.rstrip("\n").splitlines())
                offset = stream.tell()
        if stop_event.is_set():
            if not path.exists() or offset >= path.stat().st_size:
                return
        time.sleep(0.25)


def _start_heartbeat(
    *,
    log: IO[str] | None,
    tail: deque[str],
    lock: threading.Lock,
    stop_event: threading.Event,
    last_activity: list[float],
    interval: float | None,
    label: str,
    output: Path | None = None,
) -> threading.Thread | None:
    if log is None or interval is None or interval <= 0:
        return None
    started_at = time.monotonic()

    def beat() -> None:
        while not stop_event.wait(interval):
            now = time.monotonic()
            with lock:
                idle_for = now - last_activity[0]
                if idle_for < interval:
                    continue
                parts = [
                    f"[heartbeat] {label} still running",
                    f"elapsed={_format_duration(now - started_at)}",
                    f"idle={_format_duration(idle_for)}",
                ]
                if output is not None and output.exists():
                    try:
                        parts.append(f"output_size={output.stat().st_size}")
                    except OSError:
                        pass
                line = " ".join(parts) + "\n"
                try:
                    log.write(line)
                    log.flush()
                except ValueError:
                    return
                tail.extend(line.rstrip("\n").splitlines())

    thread = threading.Thread(target=beat, daemon=True)
    thread.start()
    return thread


def _format_duration(seconds: float) -> str:
    seconds = max(0, int(seconds))
    minutes, remainder = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours}h{minutes:02d}m{remainder:02d}s"
    if minutes:
        return f"{minutes}m{remainder:02d}s"
    return f"{remainder}s"


def run_pipeline(
    producer: Sequence[str],
    consumer: Sequence[str],
    output: Path,
    *,
    env: Mapping[str, str] | None = None,
    log: IO[str] | None = None,
    tail_mmdebstrap_dpkg_log: bool = False,
    heartbeat_interval: float | None = None,
    heartbeat_label: str | None = None,
) -> None:
    log_producer_text = format_log_command(producer)
    log_consumer_text = format_log_command(consumer)
    LOG.debug("running pipeline: %s | %s", log_producer_text, log_consumer_text)
    if log:
        log.write(
            f"$ {log_producer_text} | {log_consumer_text} > {shlex.quote(str(output))}\n"
        )
        log.flush()
    process_env = os.environ.copy()
    if env:
        process_env.update({str(key): str(value) for key, value in env.items()})
    output.parent.mkdir(parents=True, exist_ok=True)
    error_tail: deque[str] = deque(maxlen=15)
    error_lock = threading.Lock()
    stop_event = threading.Event()
    last_activity = [time.monotonic()]
    mmdebstrap_tailers: set[Path] | None = set() if tail_mmdebstrap_dpkg_log else None
    tailer_threads: list[threading.Thread] = []
    with output.open("wb") as stream:
        first = subprocess.Popen(
            [str(item) for item in producer],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=process_env,
        )
        assert first.stdout is not None
        second = subprocess.Popen(
            [str(item) for item in consumer],
            stdin=first.stdout,
            stdout=stream,
            stderr=subprocess.PIPE,
            env=process_env,
        )
        first.stdout.close()
        heartbeat = _start_heartbeat(
            log=log,
            tail=error_tail,
            lock=error_lock,
            stop_event=stop_event,
            last_activity=last_activity,
            interval=heartbeat_interval,
            label=heartbeat_label or "pipeline",
            output=output,
        )
        drainers = []
        assert first.stderr is not None
        assert second.stderr is not None
        for error_pipe in (first.stderr, second.stderr):
            drainer = threading.Thread(
                target=_drain_binary_stream,
                kwargs={
                    "stream": error_pipe,
                    "log": log,
                    "tail": error_tail,
                    "lock": error_lock,
                    "mmdebstrap_tailers": mmdebstrap_tailers,
                    "stop_event": stop_event,
                    "tailer_threads": tailer_threads,
                    "last_activity": last_activity,
                },
                daemon=True,
            )
            drainer.start()
            drainers.append(drainer)
        second.wait()
        first.wait()
        for drainer in drainers:
            drainer.join()
        stop_event.set()
        for tailer in tailer_threads:
            tailer.join()
        if heartbeat:
            heartbeat.join()
    if log:
        log.flush()
    if first.returncode or second.returncode:
        output.unlink(missing_ok=True)
        tail = "\n".join(error_tail)
        raise CommandError(
            "pipeline failed "
            f"(producer={first.returncode}, consumer={second.returncode}): "
            f"{log_producer_text} | {log_consumer_text}"
            + (f"\n{tail}" if tail else "")
        )
