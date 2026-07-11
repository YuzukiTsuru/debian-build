from __future__ import annotations

import argparse
import json
import logging
from pathlib import Path
from typing import Any

from rootfs_builder import __version__
from rootfs_builder.archive import sha256_file, validate_archive
from rootfs_builder.bootstrap import bootstrap
from rootfs_builder.builder import build
from rootfs_builder.config import dump_effective_config, load_config
from rootfs_builder.customize import customize
from rootfs_builder.device_packages import resolve_device_packages
from rootfs_builder.errors import BuilderError
from rootfs_builder.firmware import firmware_plan
from rootfs_builder.hooks import hook_metadata
from rootfs_builder.host import doctor_summary, inspect_host
from rootfs_builder.image_build import build_image
from rootfs_builder.metadata import os_release, package_inventory, read_manifest
from rootfs_builder.overlay import resolve_layers


LOG = logging.getLogger("rootfs-builder")


def _path(value: str) -> Path:
    return Path(value).expanduser()


def _add_config(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-c", "--config", required=True, type=_path, help="YAML build configuration"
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
        "-c", "--config", type=_path, help="also check a target configuration"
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


def _configure_logging(verbosity: int) -> None:
    level = logging.WARNING
    if verbosity == 1:
        level = logging.INFO
    elif verbosity >= 2:
        level = logging.DEBUG
    logging.basicConfig(level=level, format="%(levelname)s: %(message)s")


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


def _command_doctor(arguments: argparse.Namespace) -> int:
    config = load_config(arguments.config) if arguments.config else None
    checks = inspect_host(config, stage=arguments.stage)
    if arguments.json:
        print(json.dumps([item.to_dict() for item in checks], indent=2))
    else:
        print(doctor_summary(checks))
    return 0 if all(item.ok for item in checks) else 1


def _command_validate(arguments: argparse.Namespace) -> int:
    config = load_config(arguments.config)
    details = _validate_local_inputs(config)
    if arguments.show_effective:
        print(dump_effective_config(config), end="")
    else:
        print(
            f"configuration is valid: {config.distribution} {config.suite} "
            f"{config.architecture}; device={config.device.name}; "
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
    config = load_config(arguments.config)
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


def main(argv: list[str] | None = None) -> int:
    arguments = parser().parse_args(argv)
    _configure_logging(arguments.verbose)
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
