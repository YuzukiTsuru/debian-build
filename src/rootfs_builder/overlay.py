from __future__ import annotations

import hashlib
import os
import shutil
import stat
from pathlib import Path, PurePosixPath
from typing import Any, Iterable

from rootfs_builder.config import BuildConfig
from rootfs_builder.errors import BuilderError


def _lexical_link_is_safe(relative: PurePosixPath, target: str) -> bool:
    target_path = PurePosixPath(target)
    parts = (
        target_path.parts[1:]
        if target_path.is_absolute()
        else relative.parent.parts + target_path.parts
    )
    depth = 0
    for part in parts:
        if part in {"", ".", "/"}:
            continue
        if part == "..":
            depth -= 1
            if depth < 0:
                return False
        else:
            depth += 1
    return True


def _excluded(relative: PurePosixPath, excludes: tuple[PurePosixPath, ...]) -> bool:
    return any(
        relative == exclude
        or relative.parts[: len(exclude.parts)] == exclude.parts
        for exclude in excludes
    )


def _normalize_excludes(excludes: Iterable[str] = ()) -> tuple[PurePosixPath, ...]:
    return tuple(PurePosixPath(item) for item in excludes)


def _entries(layer: Path, excludes: Iterable[str] = ()) -> list[Path]:
    exclude_paths = _normalize_excludes(excludes)
    result: list[Path] = []
    for root, directories, files in os.walk(layer, topdown=True, followlinks=False):
        root_path = Path(root)
        root_relative = PurePosixPath(root_path.relative_to(layer).as_posix())
        if root_relative != PurePosixPath(".") and _excluded(root_relative, exclude_paths):
            directories[:] = []
            continue
        directories.sort()
        files.sort()
        # os.walk lists directory symlinks in directories; keep them as entries but
        # prevent traversal.
        symlink_dirs = [name for name in directories if (root_path / name).is_symlink()]
        directories[:] = [name for name in directories if name not in symlink_dirs]
        for name in [*symlink_dirs, *directories, *files]:
            path = root_path / name
            relative = PurePosixPath(path.relative_to(layer).as_posix())
            if not _excluded(relative, exclude_paths):
                result.append(path)
    return sorted(result, key=lambda item: (len(item.relative_to(layer).parts), str(item)))


def validate_layer(layer: Path, excludes: Iterable[str] = ()) -> dict[str, Any]:
    if not layer.is_dir():
        raise BuilderError(f"overlay layer is not a directory: {layer}")
    digest = hashlib.sha256()
    count = 0
    for source in _entries(layer, excludes):
        relative = PurePosixPath(source.relative_to(layer).as_posix())
        if any(part in {"", ".", ".."} for part in relative.parts):
            raise BuilderError(f"unsafe overlay path: {relative}")
        mode = source.lstat().st_mode
        digest.update(str(relative).encode() + b"\0")
        digest.update(oct(stat.S_IMODE(mode)).encode() + b"\0")
        count += 1
        if stat.S_ISLNK(mode):
            target = os.readlink(source)
            if not _lexical_link_is_safe(relative, target):
                raise BuilderError(f"overlay symlink escapes rootfs: {relative} -> {target}")
            digest.update(b"link\0" + target.encode() + b"\0")
        elif stat.S_ISREG(mode):
            digest.update(b"file\0")
            with source.open("rb") as stream:
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(chunk)
        elif stat.S_ISDIR(mode):
            digest.update(b"dir\0")
        else:
            raise BuilderError(
                f"overlay contains unsupported special file: {relative}"
            )
    return {"entries": count, "sha256": digest.hexdigest()}


def resolve_layers(config: BuildConfig) -> list[dict[str, Any]]:
    layers: list[dict[str, Any]] = []
    for layer in config.device.overlay_layers:
        details = validate_layer(layer.path, layer.exclude)
        layers.append(
            {
                "name": layer.name,
                "path": str(layer.path),
                "exclude": list(layer.exclude),
                **details,
            }
        )
    return layers


def _remove(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.is_dir():
        shutil.rmtree(path)


def _ensure_safe_parents(rootfs: Path, relative: Path) -> None:
    current = rootfs
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise BuilderError(
                "overlay destination traverses a rootfs symlink; use its canonical "
                f"path instead: {relative} (at {current.relative_to(rootfs)})"
            )
        if current.exists() and not current.is_dir():
            _remove(current)
            current.mkdir(mode=0o755)
        elif not current.exists():
            current.mkdir(mode=0o755)


def apply_layers(rootfs: Path, layers: list[dict[str, Any]]) -> list[dict[str, str]]:
    conflicts: list[dict[str, str]] = []
    owners: dict[str, str] = {}
    for layer in layers:
        name = str(layer["name"])
        source_root = Path(str(layer["path"]))
        excludes = tuple(str(item) for item in layer.get("exclude", []))
        for source in _entries(source_root, excludes):
            relative = source.relative_to(source_root)
            relative_text = relative.as_posix()
            _ensure_safe_parents(rootfs, relative)
            destination = rootfs / relative
            source_mode = source.lstat().st_mode
            destination_exists = destination.exists() or destination.is_symlink()
            if (
                destination.is_symlink()
                and stat.S_ISDIR(source_mode)
            ):
                raise BuilderError(
                    "overlay directory would replace a rootfs symlink; use its "
                    f"canonical path instead: {relative_text}"
                )
            both_directories = (
                destination_exists
                and destination.is_dir()
                and not destination.is_symlink()
                and stat.S_ISDIR(source_mode)
            )
            if destination_exists and not both_directories:
                conflicts.append(
                    {
                        "path": relative_text,
                        "previous_layer": owners.get(relative_text, "base-rootfs"),
                        "winning_layer": name,
                    }
                )
                _remove(destination)
            if stat.S_ISDIR(source_mode):
                destination.mkdir(parents=False, exist_ok=True)
                shutil.copystat(source, destination, follow_symlinks=False)
            elif stat.S_ISLNK(source_mode):
                os.symlink(os.readlink(source), destination)
            elif stat.S_ISREG(source_mode):
                shutil.copy2(source, destination, follow_symlinks=False)
            else:  # validate_layer already rejects this; retain a defensive check.
                raise BuilderError(f"unsupported overlay entry: {source}")
            owners[relative_text] = name
    return conflicts
