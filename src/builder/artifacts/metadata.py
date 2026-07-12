from __future__ import annotations

import json
import os
import re
import shutil
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from builder import __version__
from builder.artifacts.archive import extract_member, sha256_file
from builder.core.config import BuildConfig, dump_effective_config
from builder.core.errors import ArchiveError


def sidecar_path(artifact: Path, kind: str) -> Path:
    return Path(f"{artifact}.{kind}")


def artifact_log_path(config: BuildConfig, artifact: Path) -> Path:
    artifact = artifact.resolve()
    for base in (config.output.prebuilt_directory, config.output.directory):
        try:
            relative = artifact.relative_to(base.resolve())
        except ValueError:
            continue
        return config.output.log_directory / ("-".join(relative.parts) + ".log")
    return config.output.log_directory / f"{artifact.name}.log"


def _copy_log(source: Path, target: Path) -> None:
    if source.resolve() == target.resolve():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    shutil.copyfile(source, temporary)
    os.replace(temporary, target)


def _parse_control(data: bytes | None) -> list[dict[str, str]]:
    if not data:
        return []
    paragraphs = re.split(r"\n\s*\n", data.decode("utf-8", errors="replace").strip())
    packages = []
    for paragraph in paragraphs:
        fields: dict[str, str] = {}
        current: str | None = None
        for line in paragraph.splitlines():
            if line.startswith((" ", "\t")) and current:
                fields[current] += "\n" + line[1:]
            elif ":" in line:
                current, value = line.split(":", 1)
                fields[current] = value.strip()
        if fields.get("Status") == "install ok installed" and fields.get("Package"):
            packages.append(
                {
                    "package": fields["Package"],
                    "version": fields.get("Version", ""),
                    "architecture": fields.get("Architecture", ""),
                }
            )
    return sorted(packages, key=lambda item: (item["package"], item["architecture"]))


def package_inventory(artifact: Path) -> list[dict[str, str]]:
    status = extract_member(artifact, {"var/lib/dpkg/status", "./var/lib/dpkg/status"})
    return _parse_control(status)


def os_release(artifact: Path) -> dict[str, str]:
    data = extract_member(
        artifact,
        {"etc/os-release", "./etc/os-release", "usr/lib/os-release", "./usr/lib/os-release"},
        limit=1024 * 1024,
    )
    result: dict[str, str] = {}
    if not data:
        return result
    for line in data.decode("utf-8", errors="replace").splitlines():
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
            result[key] = value.strip().strip('"').strip("'")
    return result


def _timestamp(epoch: int | None) -> str:
    when = datetime.fromtimestamp(epoch, timezone.utc) if epoch is not None else datetime.now(timezone.utc)
    return when.isoformat().replace("+00:00", "Z")


def write_metadata(
    artifact: Path,
    config: BuildConfig,
    *,
    stage: str,
    started_at: float,
    build_details: dict[str, Any],
    log_path: Path | None = None,
) -> dict[str, Any]:
    digest = sha256_file(artifact)
    packages = package_inventory(artifact)
    release = os_release(artifact)
    manifest = {
        "schema_version": 1,
        "builder": {"name": "rootfs-builder", "version": __version__},
        "artifact": {
            "filename": artifact.name,
            "sha256": digest,
            "size": artifact.stat().st_size,
            "format": config.output.format,
            "stage": stage,
        },
        "target": {
            "name": config.name,
            "distribution": config.distribution,
            "suite": config.suite,
            "architecture": config.architecture,
            "os_release": release,
        },
        "inputs": {
            "configuration_sha256": config.input_digest(),
            "mirror": config.effective_mirror,
            "snapshot": config.snapshot.compact_timestamp if config.snapshot else None,
            "components": list(config.components),
        },
        "package_count": len(packages),
        "created_at": _timestamp(config.output.source_date_epoch),
        "duration_seconds": round(time.monotonic() - started_at, 3),
        "build": build_details,
    }
    sidecars = {
        "manifest.json": json.dumps(manifest, indent=2, sort_keys=True) + "\n",
        "sha256": f"{digest}  {artifact.name}\n",
        "packages.txt": "".join(
            f"{item['package']}\t{item['version']}\t{item['architecture']}\n"
            for item in packages
        ),
        "config.yaml": dump_effective_config(config, redact=True),
    }
    written: list[Path] = []
    try:
        for kind, content in sidecars.items():
            target = sidecar_path(artifact, kind)
            temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            temp.write_text(content, encoding="utf-8")
            os.replace(temp, target)
            written.append(target)
        if log_path and log_path.is_file():
            target = sidecar_path(artifact, "build.log")
            temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
            shutil.copyfile(log_path, temp)
            os.replace(temp, target)
            written.append(target)
            log_target = artifact_log_path(config, artifact)
            _copy_log(log_path, log_target)
            written.append(log_target)
    except Exception:
        for path in written:
            path.unlink(missing_ok=True)
        raise
    return manifest


def read_manifest(artifact: Path) -> dict[str, Any] | None:
    path = sidecar_path(artifact, "manifest.json")
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ArchiveError(f"invalid manifest sidecar {path}: {exc}") from exc
    if not isinstance(value, dict):
        raise ArchiveError(f"invalid manifest sidecar {path}: expected an object")
    return value


def verify_input_metadata(
    artifact: Path,
    config: BuildConfig,
    *,
    allow_unverified: bool,
) -> dict[str, Any] | None:
    checksum_path = sidecar_path(artifact, "sha256")
    manifest = read_manifest(artifact)
    if not checksum_path.is_file() or manifest is None:
        if allow_unverified:
            return manifest
        raise ArchiveError(
            "base archive is missing rootfs-builder manifest/checksum sidecars; "
            "use --allow-unverified-base only for a trusted third-party archive"
        )
    expected = checksum_path.read_text(encoding="ascii", errors="replace").split()
    if not expected or not re.fullmatch(r"[0-9a-fA-F]{64}", expected[0]):
        raise ArchiveError(f"invalid checksum sidecar: {checksum_path}")
    actual = sha256_file(artifact)
    if actual.lower() != expected[0].lower():
        raise ArchiveError(f"base archive checksum mismatch: {artifact}")
    manifest_digest = manifest.get("artifact", {}).get("sha256")
    if manifest_digest != actual:
        raise ArchiveError("base archive manifest digest does not match the archive")
    target = manifest.get("target", {})
    expected_target = {
        "distribution": config.distribution,
        "suite": config.suite,
        "architecture": config.architecture,
    }
    mismatches = [
        f"{key}: manifest={target.get(key)!r}, config={value!r}"
        for key, value in expected_target.items()
        if target.get(key) != value
    ]
    if mismatches:
        raise ArchiveError("base archive target mismatch: " + "; ".join(mismatches))
    return manifest
