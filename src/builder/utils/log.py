from __future__ import annotations

import copy
import logging
import os
import shlex
import sys
from typing import TextIO
from urllib.parse import urlsplit, urlunsplit

from builder.core.config import BuildConfig, dump_effective_config


RESET = "\033[0m"

STYLES = {
    "bold": "\033[1m",
    "dim": "\033[2m",
    "green": "\033[32m",
    "yellow": "\033[33m",
    "red": "\033[31m",
    "bold_red": "\033[1;31m",
}

LEVEL_STYLES = {
    logging.DEBUG: "dim",
    logging.INFO: "green",
    logging.WARNING: "yellow",
    logging.ERROR: "red",
    logging.CRITICAL: "bold_red",
}

DEFAULT_FORMAT = "%(levelname)s: %(message)s"
SENSITIVE_OPTIONS = {"--password", "--pass", "--passwd"}
SENSITIVE_ENV_NAMES = {
    "PASSWORD",
    "PASSWD",
    "SECRET",
    "TOKEN",
    "AUTH",
    "PRIVATE_KEY",
}
PROXY_ENV_NAMES = {
    "http_proxy",
    "https_proxy",
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "all_proxy",
}


def colorize(text: str, style: str, *, enabled: bool = True) -> str:
    if not enabled:
        return text
    prefix = STYLES.get(style)
    if not prefix:
        return text
    return f"{prefix}{text}{RESET}"


def should_color(stream: TextIO, color: bool | None = None) -> bool:
    if color is not None:
        return color
    if "NO_COLOR" in os.environ:
        return False
    if os.environ.get("CLICOLOR") == "0":
        return False
    if _truthy_env("FORCE_COLOR") or _truthy_env("CLICOLOR_FORCE"):
        return True
    isatty = getattr(stream, "isatty", None)
    return bool(isatty and isatty())


def level_from_verbosity(verbosity: int) -> int:
    if verbosity <= 0:
        return logging.WARNING
    if verbosity == 1:
        return logging.INFO
    return logging.DEBUG


class ColorFormatter(logging.Formatter):
    def __init__(
        self,
        fmt: str = DEFAULT_FORMAT,
        *,
        color: bool = False,
    ) -> None:
        super().__init__(fmt)
        self.color = color

    def format(self, record: logging.LogRecord) -> str:
        if not self.color:
            return super().format(record)
        copied = copy.copy(record)
        style = LEVEL_STYLES.get(copied.levelno)
        if style:
            copied.levelname = colorize(copied.levelname, style, enabled=True)
        return super().format(copied)


def configure_logging(
    verbosity: int,
    *,
    stream: TextIO | None = None,
    color: bool | None = None,
) -> None:
    output = stream or sys.stderr
    handler = logging.StreamHandler(output)
    handler.setFormatter(ColorFormatter(color=should_color(output, color)))
    logging.basicConfig(
        level=level_from_verbosity(verbosity),
        handlers=[handler],
        force=True,
    )


def _truthy_env(name: str) -> bool:
    value = os.environ.get(name)
    return bool(value and value != "0")


def redact_value(name: str, value: str) -> str:
    if name in PROXY_ENV_NAMES:
        return _redact_url(value)
    if name.upper() in SENSITIVE_ENV_NAMES:
        return "<redacted>"
    return value


def redact_command(command) -> list[str]:
    result = []
    redact_next = False
    for raw in command:
        item = str(raw)
        if redact_next:
            result.append("<redacted>")
            redact_next = False
            continue
        if item in SENSITIVE_OPTIONS:
            result.append(item)
            redact_next = True
            continue
        matched_option = False
        for option in SENSITIVE_OPTIONS:
            prefix = f"{option}="
            if item.startswith(prefix):
                result.append(f"{prefix}<redacted>")
                matched_option = True
                break
        if matched_option:
            continue
        if "=" in item:
            key, value = item.split("=", 1)
            redacted = redact_value(key, value)
            result.append(f"{key}={redacted}")
        else:
            result.append(item)
    return result


def format_log_command(command) -> str:
    return shlex.join(redact_command(command))


def write_log_section(log: TextIO, title: str) -> None:
    log.write(f"\n== {title} ==\n")
    log.flush()


def write_log_kv(log: TextIO, key: str, value) -> None:
    log.write(f"{key}: {_format_log_value(value)}\n")
    log.flush()


def write_build_context(
    log: TextIO,
    stage: str,
    config: BuildConfig,
    *,
    values: dict[str, object] | None = None,
    command=None,
    include_effective_config: bool = True,
) -> None:
    write_log_section(log, f"{stage} context")
    write_log_kv(log, "entry", config.entry_path or config.source_path)
    write_log_kv(log, "config", config.source_path)
    write_log_kv(log, "rootfs_distribution", config.rootfs_distribution)
    write_log_kv(log, "rootfs_profile", config.rootfs_profile)
    write_log_kv(log, "target", f"{config.distribution}:{config.suite}:{config.architecture}")
    write_log_kv(log, "name", config.name)
    write_log_kv(log, "device", config.device.name)
    write_log_kv(log, "mirror", config.effective_mirror)
    write_log_kv(log, "components", ", ".join(config.components))
    write_log_kv(log, "base_packages", len(config.packages.base))
    write_log_kv(log, "additional_packages", len(config.packages.additional))
    write_log_kv(log, "overlay_layers", len(config.device.overlay_layers))
    write_log_kv(log, "device_package_refs", len(config.device.packages.refs))
    write_log_kv(log, "image_enabled", config.output.image.enabled)
    if values:
        for key, value in values.items():
            write_log_kv(log, key, value)
    if command:
        write_log_kv(log, "command", format_log_command(command))
    if include_effective_config:
        write_log_section(log, "effective config")
        effective_config = dump_effective_config(config, redact=True)
        log.write(effective_config)
        if not effective_config.endswith("\n"):
            log.write("\n")
        log.flush()


def _format_log_value(value) -> str:
    if value is None:
        return "none"
    if isinstance(value, (list, tuple, set)):
        return ", ".join(str(item) for item in value) if value else "none"
    if isinstance(value, dict):
        return ", ".join(f"{key}={item}" for key, item in value.items()) if value else "none"
    return str(value)


def _redact_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        return "<redacted>"
    if "@" not in parts.netloc:
        return value
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit(
        (parts.scheme, f"<redacted>@{host}", parts.path, parts.query, parts.fragment)
    )
