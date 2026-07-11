from __future__ import annotations

import hashlib
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from rootfs_builder.config import BuildConfig
from rootfs_builder.errors import BuilderError


@dataclass(frozen=True)
class FirmwareSource:
    relative: str
    top_level_files_only: bool = False


FIRMWARE_SELECTIONS: dict[str, tuple[FirmwareSource, ...]] = {
    "PACKAGE_AIC8800_SDIO_FIRMWARE": (FirmwareSource("aic8800/sdio"),),
    "PACKAGE_AIC8800_USB_FIRMWARE": (FirmwareSource("aic8800/usb"),),
    "PACKAGE_RTL8723DS_FIRMWARE": (FirmwareSource("rtl8723ds"),),
    "PACKAGE_RTL8733BS_FIRMWARE": (FirmwareSource("rtl8733bs"),),
    "PACKAGE_RTL8821CS_FIRMWARE": (FirmwareSource("rtl8821cs"),),
    "PACKAGE_SSV6158_FIRMWARE": (FirmwareSource("ssv6158"),),
    "PACKAGE_XR819_FIRMWARE": (FirmwareSource("xr819"),),
    "PACKAGE_XR819A_FIRMWARE": (FirmwareSource("xr819a"),),
    "PACKAGE_XR819S_24M_FIRMWARE": (
        FirmwareSource("xr819s", top_level_files_only=True),
        FirmwareSource("xr819s/24M"),
    ),
    "PACKAGE_XR819S_40M_FIRMWARE": (
        FirmwareSource("xr819s", top_level_files_only=True),
        FirmwareSource("xr819s/40M"),
    ),
    "PACKAGE_XR829_24M_FIRMWARE": (
        FirmwareSource("xr829", top_level_files_only=True),
        FirmwareSource("xr829/24M"),
    ),
    "PACKAGE_XR829_40M_FIRMWARE": (
        FirmwareSource("xr829", top_level_files_only=True),
        FirmwareSource("xr829/40M"),
    ),
}


def _copy_source(source: Path, destination: Path, *, top_level_files_only: bool) -> list[Path]:
    if not source.is_dir():
        raise BuilderError(f"firmware source directory does not exist: {source}")
    copied: list[Path] = []
    destination.mkdir(parents=True, exist_ok=True)
    for entry in sorted(source.iterdir(), key=lambda item: item.name):
        if entry.is_dir():
            if top_level_files_only:
                continue
            target = destination / entry.name
            shutil.copytree(entry, target, dirs_exist_ok=True)
            copied.extend(path for path in target.rglob("*") if path.is_file())
        elif entry.is_file():
            target = destination / entry.name
            shutil.copy2(entry, target)
            copied.append(target)
    return copied


def _digest_files(files: list[Path], root: Path) -> str:
    digest = hashlib.sha256()
    for path in sorted(files):
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    return digest.hexdigest()


def firmware_plan(config: BuildConfig) -> list[dict[str, Any]]:
    firmware = config.device.firmware
    if firmware.directory is None:
        return []
    selections = firmware.wifi or ("PACKAGE_AIC8800_SDIO_FIRMWARE",)
    base = firmware.directory / "wifi-firmware"
    plan: list[dict[str, Any]] = []
    for selection in selections:
        sources = FIRMWARE_SELECTIONS.get(selection)
        if sources is None:
            raise BuilderError(f"unknown firmware selector: {selection}")
        plan.append(
            {
                "package": selection,
                "sources": [
                    {
                        "path": str(base / source.relative),
                        "top_level_files_only": source.top_level_files_only,
                    }
                    for source in sources
                ],
            }
        )
    return plan


def apply_firmware(rootfs: Path, config: BuildConfig) -> list[dict[str, Any]]:
    plan = firmware_plan(config)
    if not plan:
        return []
    destination = rootfs / "lib/firmware"
    report: list[dict[str, Any]] = []
    for item in plan:
        copied: list[Path] = []
        for source in item["sources"]:
            copied.extend(
                _copy_source(
                    Path(str(source["path"])),
                    destination,
                    top_level_files_only=bool(source["top_level_files_only"]),
                )
            )
        report.append(
            {
                "package": item["package"],
                "files": len(copied),
                "sha256": _digest_files(copied, destination) if copied else None,
            }
        )
    return report
