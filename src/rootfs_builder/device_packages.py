from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Iterable

from rootfs_builder.command import run
from rootfs_builder.config import BuildConfig
from rootfs_builder.errors import BuilderError


def _selected_files(base: Path, patterns: Iterable[str], where: str) -> list[Path]:
    selected: list[Path] = []
    resolved_base = base.resolve()
    for pattern in patterns:
        matches = sorted(base.glob(pattern))
        matches = [path for path in matches if path.is_file()]
        if not matches:
            raise BuilderError(f"device package selector matched nothing in {where}: {pattern}")
        for path in matches:
            resolved = path.resolve()
            try:
                resolved.relative_to(resolved_base)
            except ValueError as exc:
                raise BuilderError(f"device package escapes its package directory: {path}") from exc
            if resolved.suffix != ".deb":
                raise BuilderError(f"selected device package is not a .deb file: {path}")
            selected.append(resolved)
    return list(dict.fromkeys(selected))


def _deb_field(path: Path, field: str) -> str:
    result = run(["dpkg-deb", "--field", str(path), field], capture=True)
    value = (result.stdout or "").strip()
    if not value or "\n" in value:
        raise BuilderError(f"cannot read {field} from Debian package: {path}")
    return value


def resolve_device_packages(config: BuildConfig) -> list[dict[str, Any]]:
    selection = config.device.packages
    common = config.device.common_packages_directory
    candidates: list[tuple[str, Path, dict[str, Any]]] = []
    for category in ("wifi", "vendor", "debug"):
        patterns = getattr(selection, category)
        candidates.extend(
            (
                f"common:{category}",
                path,
                {
                    "source": "selector",
                    "install_action": selection.install_mode,
                },
            )
            for path in _selected_files(
                common / category,
                patterns,
                f"packages/{category}",
            )
        )
    candidates.extend(
        (
            "device",
            path,
            {
                "source": "selector",
                "install_action": selection.install_mode,
            },
        )
        for path in _selected_files(
            config.device.packages_directory,
            selection.device,
            f"devices/{config.device.name}/packages",
        )
    )
    for ref in selection.refs:
        candidates.extend(
            (
                ref.category,
                path,
                {
                    "source": "ref",
                    "install_action": ref.install_action,
                    "priority": ref.priority,
                    "selector": ref.path,
                },
            )
            for path in _selected_files(
                common,
                (ref.path,),
                f"packages/{ref.path}",
            )
        )
    packages: list[dict[str, Any]] = []
    names: dict[str, Path] = {}
    seen_paths: set[Path] = set()
    for category, path, extra in candidates:
        if path in seen_paths:
            continue
        seen_paths.add(path)
        package = _deb_field(path, "Package")
        version = _deb_field(path, "Version")
        architecture = _deb_field(path, "Architecture")
        if architecture not in {"all", config.architecture}:
            raise BuilderError(
                f"device package {package} has architecture {architecture}, "
                f"expected {config.architecture} or all: {path}"
            )
        if package in names:
            raise BuilderError(
                f"device package {package} is selected more than once: "
                f"{names[package]} and {path}"
            )
        names[package] = path
        packages.append(
            {
                "category": category,
                "path": str(path),
                "filename": path.name,
                "package": package,
                "version": version,
                "architecture": architecture,
                "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                **extra,
            }
        )
    return packages
