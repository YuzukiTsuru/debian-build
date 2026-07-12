from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path
from typing import Any

import yaml

from builder import __version__
from builder.artifacts.archive import sha256_file, validate_archive
from builder.build.bootstrap import bootstrap
from builder.build.pipeline import build
from builder.core.config import dump_effective_config, load_config
from builder.build.customize import customize
from builder.inputs.device_packages import resolve_device_packages
from builder.core.errors import BuilderError
from builder.inputs.firmware import firmware_plan
from builder.inputs.hooks import hook_metadata
from builder.runtime.host import doctor_summary, inspect_host
from builder.build.image import build_image
from builder.artifacts.metadata import os_release, package_inventory, read_manifest
from builder.inputs.overlay import resolve_layers
from builder.utils.log import colorize, configure_logging, should_color


LOG = logging.getLogger("rootfs-builder")


def _path(value: str) -> Path:
    return Path(value).expanduser()


def _add_config(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-c",
        "--config",
        required=True,
        type=_path,
        help="YAML device configuration",
    )
    parser.add_argument(
        "--rootfs-distribution",
        help="rootfs distribution name from the selected device.yaml",
    )
    parser.add_argument(
        "--rootfs-profile",
        help="rootfs profile name from the selected device.yaml",
    )


def parser() -> argparse.ArgumentParser:
    result = argparse.ArgumentParser(
        prog="rootfs-builder",
        description="Build auditable Debian and Ubuntu root filesystems without sudo.",
    )
    result.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    result.add_argument(
        "-v", "--verbose", action="count", default=0, help="increase log verbosity"
    )
    commands = result.add_subparsers(dest="command", required=True)

    doctor = commands.add_parser("doctor", help="check host build capabilities")
    doctor.add_argument(
        "-c",
        "--config",
        type=_path,
        help="also check a target device configuration",
    )
    doctor.add_argument(
        "--rootfs-distribution",
        help="rootfs distribution name from the selected device.yaml",
    )
    doctor.add_argument(
        "--rootfs-profile",
        help="rootfs profile name from the selected device.yaml",
    )
    doctor.add_argument(
        "--stage", choices=("bootstrap", "customize", "image", "all"), default="all"
    )
    doctor.add_argument("--json", action="store_true", help="print JSON")

    validate = commands.add_parser(
        "validate", help="validate configuration and local inputs"
    )
    _add_config(validate)
    validate.add_argument("--check-host", action="store_true")
    validate.add_argument(
        "--stage", choices=("bootstrap", "customize", "image", "all"), default="all"
    )
    validate.add_argument("--show-effective", action="store_true")

    boot = commands.add_parser(
        "bootstrap", help="create a reusable base rootfs archive"
    )
    _add_config(boot)
    boot.add_argument("-o", "--output", type=_path)
    boot.add_argument("--force", action="store_true")

    custom = commands.add_parser(
        "customize", help="customize an existing rootfs archive"
    )
    _add_config(custom)
    custom.add_argument("--base", required=True, type=_path)
    custom.add_argument("-o", "--output", type=_path)
    custom.add_argument("--force", action="store_true")
    custom_image = custom.add_mutually_exclusive_group()
    custom_image.add_argument(
        "--image", dest="create_image", action="store_const", const=True
    )
    custom_image.add_argument(
        "--no-image", dest="create_image", action="store_const", const=False
    )
    custom.set_defaults(create_image=None)
    custom.add_argument("--image-output", type=_path)
    custom.add_argument(
        "--allow-unverified-base",
        action="store_true",
        help="accept a trusted archive without rootfs-builder sidecars",
    )

    full = commands.add_parser(
        "build", help="run bootstrap and customize in sequence"
    )
    _add_config(full)
    full.add_argument("--base-output", type=_path)
    full.add_argument("-o", "--output", type=_path)
    full.add_argument("--force", action="store_true")
    full_image = full.add_mutually_exclusive_group()
    full_image.add_argument(
        "--image", dest="create_image", action="store_const", const=True
    )
    full_image.add_argument(
        "--no-image", dest="create_image", action="store_const", const=False
    )
    full.set_defaults(create_image=None)
    full.add_argument("--image-output", type=_path)

    image = commands.add_parser(
        "image", help="convert a rootfs archive to a sparse ext4 image"
    )
    _add_config(image)
    image.add_argument("--rootfs", required=True, type=_path)
    image.add_argument("-o", "--output", type=_path)
    image.add_argument("--force", action="store_true")
    image.add_argument(
        "--allow-unverified-rootfs",
        action="store_true",
        help="accept a trusted archive without rootfs-builder sidecars",
    )

    inspect = commands.add_parser(
        "inspect", help="inspect an archive and its metadata"
    )
    inspect.add_argument("archive", type=_path)
    inspect.add_argument("--json", action="store_true", help="print JSON")
    return result


def _validate_local_inputs(config) -> dict[str, Any]:
    layers = resolve_layers(config)
    hooks = {
        "pre_overlay": hook_metadata(config.hooks.pre_overlay),
        "post_overlay": hook_metadata(config.hooks.post_overlay),
        "chroot": hook_metadata(config.hooks.chroot),
    }
    device_packages = resolve_device_packages(config)
    firmware = firmware_plan(config)
    return {
        "overlays": layers,
        "hooks": hooks,
        "device_packages": device_packages,
        "firmware": firmware,
    }


def _load_config_argument(arguments: argparse.Namespace):
    return load_config(
        arguments.config,
        rootfs_distribution=getattr(arguments, "rootfs_distribution", None),
        rootfs_profile=getattr(arguments, "rootfs_profile", None),
    )


def _command_doctor(arguments: argparse.Namespace) -> int:
    config = _load_config_argument(arguments) if arguments.config else None
    checks = inspect_host(config, stage=arguments.stage)
    if arguments.json:
        print(json.dumps([item.to_dict() for item in checks], indent=2))
    else:
        print(doctor_summary(checks))
    return 0 if all(item.ok for item in checks) else 1


def _command_validate(arguments: argparse.Namespace) -> int:
    config = _load_config_argument(arguments)
    details = _validate_local_inputs(config)
    if arguments.show_effective:
        print(dump_effective_config(config), end="")
    else:
        print(
            f"configuration is valid: {config.distribution} {config.suite} "
            f"{config.architecture}; device={config.device.name}; "
            f"rootfs={config.rootfs_distribution}/{config.rootfs_profile}; "
            f"{len(details['device_packages'])} local package(s)"
        )
    if arguments.check_host:
        checks = inspect_host(config, stage=arguments.stage)
        print(doctor_summary(checks))
        if not all(item.ok for item in checks):
            return 1
    return 0


def _command_inspect(arguments: argparse.Namespace) -> int:
    archive = arguments.archive.resolve()
    structure = validate_archive(archive)
    packages = package_inventory(archive)
    details = {
        "archive": str(archive),
        "sha256": sha256_file(archive),
        "size": archive.stat().st_size,
        "structure": structure,
        "os_release": os_release(archive),
        "packages": packages,
        "manifest": read_manifest(archive),
    }
    if arguments.json:
        print(json.dumps(details, indent=2, sort_keys=True))
    else:
        release = details["os_release"]
        print(f"archive: {archive}")
        print(f"sha256: {details['sha256']}")
        print(
            f"system: {release.get('PRETTY_NAME', release.get('ID', 'unknown'))}"
        )
        print(f"packages: {len(packages)}")
        print(f"manifest: {'present' if details['manifest'] else 'missing'}")
    return 0


def dispatch(arguments: argparse.Namespace) -> int:
    if arguments.command == "doctor":
        return _command_doctor(arguments)
    if arguments.command == "validate":
        return _command_validate(arguments)
    if arguments.command == "inspect":
        return _command_inspect(arguments)
    config = _load_config_argument(arguments)
    if arguments.command == "bootstrap":
        result = bootstrap(config, output=arguments.output, force=arguments.force)
        print(result.artifact)
        return 0
    if arguments.command == "customize":
        result = customize(
            config,
            arguments.base,
            output=arguments.output,
            force=arguments.force,
            allow_unverified_base=arguments.allow_unverified_base,
            create_image=arguments.create_image,
            image_output=arguments.image_output,
        )
        print(result.artifact)
        if result.image:
            print(result.image)
        return 0
    if arguments.command == "build":
        result = build(
            config,
            base_output=arguments.base_output,
            output=arguments.output,
            force=arguments.force,
            create_image=arguments.create_image,
            image_output=arguments.image_output,
        )
        print(f"base: {result.base.artifact}")
        print(f"custom: {result.custom.artifact}")
        if result.custom.image:
            print(f"image: {result.custom.image}")
        return 0
    if arguments.command == "image":
        result = build_image(
            config,
            arguments.rootfs,
            output=arguments.output,
            force=arguments.force,
            allow_unverified=arguments.allow_unverified_rootfs,
        )
        print(result.image)
        return 0
    raise AssertionError(f"unhandled command: {arguments.command}")


def _select(prompt: str, options: list[str], *, default: int = 0) -> str:
    return _select_entries(
        prompt,
        [(option, option) for option in options],
        default=default,
    )


def _select_entries(
    prompt: str,
    entries: list[tuple[str, str]],
    *,
    default: int = 0,
) -> str:
    if not entries:
        raise BuilderError(f"no options available for {prompt}")
    print(prompt)
    for index, (label, _value) in enumerate(entries, 1):
        suffix = " [default]" if index - 1 == default else ""
        print(f"  {index}. {label}{suffix}")
    while True:
        raw = input("> ").strip()
        if not raw:
            return entries[default][1]
        if raw.isdigit() and 1 <= int(raw) <= len(entries):
            return entries[int(raw) - 1][1]
        print(f"enter a number from 1 to {len(entries)}")


def _yes_no(prompt: str, *, default: bool = False) -> bool:
    suffix = "Y/n" if default else "y/N"
    raw = input(f"{prompt} [{suffix}] ").strip().lower()
    if not raw:
        return default
    return raw in {"y", "yes"}


def _device_paths(root: Path = Path("devices")) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(path / "device.yaml" for path in root.iterdir() if (path / "device.yaml").is_file())


def _device_rootfs_choices(path: Path) -> tuple[str, list[tuple[str, list[tuple[str, str]]]]]:
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        raise BuilderError(f"cannot parse {path}: {exc}") from exc
    rootfs = data.get("rootfs") or {}
    if not isinstance(rootfs, dict) or not rootfs:
        raise BuilderError(f"device has no rootfs profiles: {path}")
    choices: list[tuple[str, list[tuple[str, str]]]] = []
    color_enabled = should_color(sys.stdout)
    for distribution, details in rootfs.items():
        if not isinstance(details, dict):
            continue
        profiles = details.get("profiles") or {}
        if not isinstance(profiles, dict):
            profiles = {}
        entries: list[tuple[str, str]] = []
        for profile, raw_path in profiles.items():
            label = str(profile)
            reason = _rootfs_profile_issue(path, str(distribution), str(raw_path))
            if reason:
                label = colorize(f"{label} ({reason})", "red", enabled=color_enabled)
            entries.append((label, str(profile)))
        if entries:
            choices.append((str(distribution), entries))
    if not choices:
        raise BuilderError(f"device has no rootfs profiles: {path}")
    return choices[0][0], choices


def _rootfs_profile_issue(device: Path, distribution: str, raw_path: str) -> str | None:
    root = device.parent.parent.parent if device.parent.parent.name == "devices" else device.parent
    path = (root / raw_path).resolve()
    if not path.is_file():
        return "missing"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        device_data = yaml.safe_load(device.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError:
        return "invalid"
    if data.get("distribution") != distribution:
        return "distribution mismatch"
    architectures = device_data.get("architectures") or []
    if data.get("architecture") not in architectures:
        return "arch mismatch"
    return None


def _interactive_argv() -> list[str]:
    devices = _device_paths()
    labels = [path.parent.name for path in devices]
    device_label = _select("Select device:", labels)
    device = devices[labels.index(device_label)]
    default_distribution, distributions = _device_rootfs_choices(device)
    distribution_names = [name for name, _profiles in distributions]
    distribution = _select(
        "Select rootfs distribution:",
        distribution_names,
        default=distribution_names.index(default_distribution),
    )
    _, profiles = distributions[distribution_names.index(distribution)]
    device_data = yaml.safe_load(device.read_text(encoding="utf-8")) or {}
    default_profile = (
        (device_data.get("rootfs") or {}).get(distribution, {}).get("default")
        or profiles[0][1]
    )
    profile_values = [value for _label, value in profiles]
    profile = _select_entries(
        "Select rootfs profile:",
        profiles,
        default=profile_values.index(default_profile) if default_profile in profile_values else 0,
    )
    command = _select(
        "Select action:",
        ["validate", "doctor", "bootstrap", "build", "customize", "image"],
    )
    result = [
        command,
        "-c",
        str(device),
        "--rootfs-distribution",
        distribution,
        "--rootfs-profile",
        profile,
    ]
    if command in {"bootstrap", "build"} and _yes_no("Replace existing outputs with --force?"):
        result.append("--force")
    if command == "customize":
        config = load_config(
            device,
            rootfs_distribution=distribution,
            rootfs_profile=profile,
        )
        base = input(f"Base archive [{config.artifact_path('base')}]: ").strip()
        result.extend(["--base", base or str(config.artifact_path("base"))])
        if _yes_no("Replace existing outputs with --force?"):
            result.append("--force")
    if command == "image":
        config = load_config(
            device,
            rootfs_distribution=distribution,
            rootfs_profile=profile,
        )
        rootfs = input(f"Rootfs archive [{config.artifact_path('base')}]: ").strip()
        result.extend(["--rootfs", rootfs or str(config.artifact_path("base"))])
        if _yes_no("Replace existing image with --force?"):
            result.append("--force")
    return result


def main(argv: list[str] | None = None) -> int:
    raw_argv = list(sys.argv[1:] if argv is None else argv)
    if not raw_argv:
        raw_argv = _interactive_argv()
    arguments = parser().parse_args(raw_argv)
    configure_logging(arguments.verbose)
    try:
        return dispatch(arguments)
    except BuilderError as exc:
        LOG.error("%s", exc)
        return 2
    except KeyboardInterrupt:
        LOG.error("interrupted")
        return 130
    except Exception:
        LOG.exception("unexpected internal error")
        return 3
