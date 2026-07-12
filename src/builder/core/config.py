from __future__ import annotations

import hashlib
import json
import re
import uuid as uuid_module
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping
from urllib.parse import urlsplit, urlunsplit

import yaml

from builder.core.defaults import DISTRIBUTIONS, SUPPORTED_ARCHITECTURES
from builder.core.errors import ConfigError


_NAME_RE = re.compile(r"^[a-z_][a-z0-9_-]*[$]?$", re.ASCII)
_UNIT_RE = re.compile(r"^[A-Za-z0-9@_.:-]+$")
_PACKAGE_RE = re.compile(r"^[a-z0-9][a-z0-9+.-]*(?::[a-z0-9]+)?(?:=[^\s]+)?$")
_ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_FIRMWARE_RE = re.compile(r"^PACKAGE_[A-Z0-9_]+_FIRMWARE$")
_FORMATS = {"tar.zst", "tar.xz"}
_PACKAGE_INSTALL_ACTIONS = {"install", "unpack", "first-boot", "select"}
_SIZE_RE = re.compile(r"^(\d+)(B|KiB|MiB|GiB|TiB)?$", re.IGNORECASE)


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    return dict(value)


def _list(value: Any, where: str) -> list[Any]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{where} must be a list")
    return list(value)


def _str_list(value: Any, where: str) -> list[str]:
    values = _list(value, where)
    if not all(isinstance(item, str) and item.strip() for item in values):
        raise ConfigError(f"{where} must contain non-empty strings")
    return values


def _unknown(data: Mapping[str, Any], allowed: set[str], where: str) -> None:
    keys = sorted(set(data) - allowed)
    if keys:
        raise ConfigError(f"unknown {where} field(s): {', '.join(keys)}")


def _boolean(value: Any, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false")
    return value


def _integer(value: Any, where: str, minimum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ConfigError(f"{where} must be an integer")
    if minimum is not None and value < minimum:
        raise ConfigError(f"{where} must be at least {minimum}")
    return value


def _relative_or_absolute_path(value: str, base: Path) -> Path:
    path = Path(value).expanduser()
    return path.resolve() if path.is_absolute() else (base / path).resolve()


@dataclass(frozen=True)
class SnapshotConfig:
    timestamp: str
    url: str | None = None
    check_valid_until: bool = False

    @property
    def compact_timestamp(self) -> str:
        raw = self.timestamp.strip()
        if re.fullmatch(r"\d{8}T\d{6}Z", raw):
            return raw
        normalized = raw.replace("Z", "+00:00")
        try:
            value = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ConfigError(
                "snapshot.timestamp must be ISO-8601 or YYYYMMDDTHHMMSSZ"
            ) from exc
        if value.tzinfo is None:
            value = value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


@dataclass(frozen=True)
class AptConfig:
    retries: int = 3
    proxy: str | None = None
    keep_cache: bool = False
    extra_options: tuple[str, ...] = ()


@dataclass(frozen=True)
class PackagesConfig:
    base: tuple[str, ...] = ()
    additional: tuple[str, ...] = ()


@dataclass(frozen=True)
class GroupConfig:
    name: str
    gid: int | None = None
    system: bool = False


@dataclass(frozen=True)
class UserConfig:
    name: str
    uid: int | None = None
    primary_group: str | None = None
    groups: tuple[str, ...] = ()
    shell: str = "/bin/sh"
    home: str | None = None
    create_home: bool = True
    system: bool = False
    locked: bool = True
    password_hash: str | None = None
    authorized_keys: tuple[str, ...] = ()


@dataclass(frozen=True)
class ServicesConfig:
    enable: tuple[str, ...] = ()
    disable: tuple[str, ...] = ()


@dataclass(frozen=True)
class SystemConfig:
    hostname: str | None = None
    timezone: str | None = None
    locale: str | None = None
    groups: tuple[GroupConfig, ...] = ()
    users: tuple[UserConfig, ...] = ()
    services: ServicesConfig = field(default_factory=ServicesConfig)


@dataclass(frozen=True)
class DevicePackagesConfig:
    device: tuple[str, ...] = ()
    refs: tuple["DevicePackageRefConfig", ...] = ()
    install_mode: str = "install"


@dataclass(frozen=True)
class DevicePackageRefConfig:
    path: str
    install_action: str
    source: str = "common"
    priority: int = 3
    category: str = "ref"


@dataclass(frozen=True)
class OverlayLayerConfig:
    name: str
    path: Path
    exclude: tuple[str, ...] = ()


@dataclass(frozen=True)
class FirmwareConfig:
    path: Path | None = None
    wifi: tuple[str, ...] = ()


@dataclass(frozen=True)
class DeviceConfig:
    name: str
    root: Path
    definition_path: Path
    definition_sha256: str
    overlays: Path
    overlay_layers: tuple[OverlayLayerConfig, ...]
    firmware: FirmwareConfig
    common_packages_directory: Path
    packages_directory: Path
    architectures: tuple[str, ...]
    packages: DevicePackagesConfig


@dataclass(frozen=True)
class HooksConfig:
    pre_overlay: tuple[Path, ...] = ()
    post_overlay: tuple[Path, ...] = ()
    chroot: tuple[Path, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class ImageConfig:
    enabled: bool = False
    size: int | None = None
    minimum_size: int = 512 * 1024**2
    free_space: int = 256 * 1024**2
    label: str = "rootfs"
    block_size: int = 4096
    reserved_percent: int = 0
    uuid: str | None = None


@dataclass(frozen=True)
class OutputConfig:
    directory: Path
    prebuilt_directory: Path
    log_directory: Path
    performance_directory: Path
    format: str = "tar.zst"
    compression_level: int = 10
    work_directory: Path = Path("out/work/rootfs-builder")
    cache_directory: Path = Path(".cache/rootfs-builder")
    use_cache: bool = True
    keep_workdir_on_failure: bool = False
    source_date_epoch: int | None = None
    image: ImageConfig = field(default_factory=ImageConfig)


@dataclass(frozen=True)
class BuildConfig:
    source_path: Path
    version: int
    name: str
    distribution: str
    suite: str
    architecture: str
    mirror: str
    components: tuple[str, ...]
    keyring: Path
    variant: str
    snapshot: SnapshotConfig | None
    apt: AptConfig
    packages: PackagesConfig
    system: SystemConfig
    device: DeviceConfig
    hooks: HooksConfig
    output: OutputConfig
    entry_path: Path | None = None
    rootfs_distribution: str | None = None
    rootfs_profile: str | None = None

    @property
    def effective_mirror(self) -> str:
        if not self.snapshot:
            return self.mirror
        if self.snapshot.url:
            return self.snapshot.url.format(timestamp=self.snapshot.compact_timestamp)
        defaults = DISTRIBUTIONS[self.distribution]
        return defaults.snapshot_template.format(
            timestamp=self.snapshot.compact_timestamp
        )

    def artifact_path(self, stage: str) -> Path:
        suffix = self.output.format
        if stage == "base":
            return self.prebuilt_target_directory() / f"rootfs.{suffix}"
        profile = self.rootfs_profile or self.name
        return self.output.directory / (
            f"{self.device.name}-{self.distribution}-{self.suite}-"
            f"{profile}-{self.architecture}-{stage}.{suffix}"
        )

    def prebuilt_target_directory(self) -> Path:
        return (
            self.output.prebuilt_directory
            / self.distribution
            / self.suite
            / (self.rootfs_profile or self.name)
            / self.architecture
        )

    def image_path(self, stage: str = "custom") -> Path:
        profile = self.rootfs_profile or self.name
        return self.output.directory / (
            f"{self.device.name}-{self.distribution}-{self.suite}-"
            f"{profile}-{self.architecture}-{stage}.img"
        )

    def effective_dict(self, *, redact: bool = False) -> dict[str, Any]:
        result = asdict(self)

        def paths(value: Any) -> Any:
            if isinstance(value, Path):
                return str(value)
            if isinstance(value, dict):
                return {key: paths(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [paths(item) for item in value]
            return value

        result = paths(result)
        if redact:
            proxy = result.get("apt", {}).get("proxy")
            if proxy:
                result["apt"]["proxy"] = _redact_url(proxy)
            for user in result.get("system", {}).get("users", []):
                if user.get("password_hash"):
                    user["password_hash"] = "<redacted>"
                if user.get("authorized_keys"):
                    user["authorized_keys"] = ["<redacted>"]
        return result

    def input_digest(self) -> str:
        payload = self.effective_dict(redact=False)
        payload.pop("source_path", None)
        return hashlib.sha256(
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()


def _redact_url(value: str) -> str:
    try:
        parts = urlsplit(value)
    except ValueError:
        return "<redacted>"
    if "@" not in parts.netloc:
        return value
    host = parts.netloc.rsplit("@", 1)[1]
    return urlunsplit((parts.scheme, f"<redacted>@{host}", parts.path, parts.query, parts.fragment))


def _parse_snapshot(value: Any) -> SnapshotConfig | None:
    if value is None:
        return None
    data = _mapping(value, "snapshot")
    _unknown(data, {"timestamp", "url", "check_valid_until"}, "snapshot")
    timestamp = data.get("timestamp")
    if not isinstance(timestamp, str) or not timestamp.strip():
        raise ConfigError("snapshot.timestamp is required")
    url = data.get("url")
    if url is not None and (not isinstance(url, str) or not url.startswith(("http://", "https://"))):
        raise ConfigError("snapshot.url must be an HTTP(S) URL")
    check = _boolean(data.get("check_valid_until", False), "snapshot.check_valid_until")
    result = SnapshotConfig(timestamp=timestamp, url=url, check_valid_until=check)
    result.compact_timestamp
    return result


def _parse_apt(value: Any) -> AptConfig:
    data = _mapping(value, "apt")
    _unknown(data, {"retries", "proxy", "keep_cache", "extra_options"}, "apt")
    retries = _integer(data.get("retries", 3), "apt.retries", 0)
    proxy = data.get("proxy")
    if proxy is not None and not isinstance(proxy, str):
        raise ConfigError("apt.proxy must be a string")
    keep = _boolean(data.get("keep_cache", False), "apt.keep_cache")
    return AptConfig(
        retries=retries,
        proxy=proxy,
        keep_cache=keep,
        extra_options=tuple(_str_list(data.get("extra_options"), "apt.extra_options")),
    )


def _validate_packages(values: list[str], where: str) -> tuple[str, ...]:
    for package in values:
        if not _PACKAGE_RE.fullmatch(package):
            raise ConfigError(f"invalid package expression in {where}: {package!r}")
    return tuple(dict.fromkeys(values))


def _parse_packages(value: Any) -> PackagesConfig:
    data = _mapping(value, "packages")
    _unknown(data, {"base", "additional"}, "packages")
    return PackagesConfig(
        base=_validate_packages(_str_list(data.get("base"), "packages.base"), "packages.base"),
        additional=_validate_packages(
            _str_list(data.get("additional"), "packages.additional"),
            "packages.additional",
        ),
    )


def _parse_group(value: Any, index: int) -> GroupConfig:
    data = _mapping(value, f"system.groups[{index}]")
    _unknown(data, {"name", "gid", "system"}, f"system.groups[{index}]")
    name = data.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise ConfigError(f"invalid system.groups[{index}].name")
    gid = data.get("gid")
    if gid is not None:
        gid = _integer(gid, f"system.groups[{index}].gid", 0)
    return GroupConfig(
        name=name,
        gid=gid,
        system=_boolean(data.get("system", False), f"system.groups[{index}].system"),
    )


def _parse_user(value: Any, index: int) -> UserConfig:
    where = f"system.users[{index}]"
    data = _mapping(value, where)
    _unknown(
        data,
        {
            "name", "uid", "primary_group", "groups", "shell", "home",
            "create_home", "system", "locked", "password_hash", "authorized_keys",
        },
        where,
    )
    name = data.get("name")
    if not isinstance(name, str) or not _NAME_RE.fullmatch(name):
        raise ConfigError(f"invalid {where}.name")
    uid = data.get("uid")
    if uid is not None:
        uid = _integer(uid, f"{where}.uid", 0)
    primary = data.get("primary_group")
    if primary is not None and (not isinstance(primary, str) or not _NAME_RE.fullmatch(primary)):
        raise ConfigError(f"invalid {where}.primary_group")
    groups = _str_list(data.get("groups"), f"{where}.groups")
    if any(not _NAME_RE.fullmatch(group) for group in groups):
        raise ConfigError(f"invalid group name in {where}.groups")
    shell = data.get("shell", "/bin/sh")
    home = data.get("home")
    if not isinstance(shell, str) or not shell.startswith("/"):
        raise ConfigError(f"{where}.shell must be an absolute path")
    if home is not None and (not isinstance(home, str) or not home.startswith("/")):
        raise ConfigError(f"{where}.home must be an absolute path")
    password_hash = data.get("password_hash")
    if password_hash is not None and not isinstance(password_hash, str):
        raise ConfigError(f"{where}.password_hash must be a string")
    return UserConfig(
        name=name,
        uid=uid,
        primary_group=primary,
        groups=tuple(dict.fromkeys(groups)),
        shell=shell,
        home=home,
        create_home=_boolean(data.get("create_home", True), f"{where}.create_home"),
        system=_boolean(data.get("system", False), f"{where}.system"),
        locked=_boolean(data.get("locked", True), f"{where}.locked"),
        password_hash=password_hash,
        authorized_keys=tuple(_str_list(data.get("authorized_keys"), f"{where}.authorized_keys")),
    )


def _parse_system(value: Any) -> SystemConfig:
    data = _mapping(value, "system")
    _unknown(data, {"hostname", "timezone", "locale", "groups", "users", "services"}, "system")
    hostname = data.get("hostname")
    if hostname is not None and (
        not isinstance(hostname, str)
        or len(hostname) > 253
        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]*", hostname)
    ):
        raise ConfigError("invalid system.hostname")
    timezone_name = data.get("timezone")
    locale = data.get("locale")
    for field_name, field_value in (("timezone", timezone_name), ("locale", locale)):
        if field_value is not None and (
            not isinstance(field_value, str)
            or not field_value.strip()
            or ".." in field_value
            or field_value.startswith("/")
        ):
            raise ConfigError(f"invalid system.{field_name}")
    groups = tuple(_parse_group(item, i) for i, item in enumerate(_list(data.get("groups"), "system.groups")))
    users = tuple(_parse_user(item, i) for i, item in enumerate(_list(data.get("users"), "system.users")))
    if len({group.name for group in groups}) != len(groups):
        raise ConfigError("system.groups contains duplicate names")
    if len({user.name for user in users}) != len(users):
        raise ConfigError("system.users contains duplicate names")
    services_data = _mapping(data.get("services"), "system.services")
    _unknown(services_data, {"enable", "disable"}, "system.services")
    enable = _str_list(services_data.get("enable"), "system.services.enable")
    disable = _str_list(services_data.get("disable"), "system.services.disable")
    for unit in enable + disable:
        if not _UNIT_RE.fullmatch(unit):
            raise ConfigError(f"invalid systemd unit name: {unit!r}")
    overlap = sorted(set(enable) & set(disable))
    if overlap:
        raise ConfigError(f"services cannot be both enabled and disabled: {', '.join(overlap)}")
    return SystemConfig(
        hostname=hostname,
        timezone=timezone_name,
        locale=locale,
        groups=groups,
        users=users,
        services=ServicesConfig(tuple(enable), tuple(disable)),
    )


def _package_patterns(value: Any, where: str) -> tuple[str, ...]:
    patterns = _str_list(value, where)
    for pattern in patterns:
        path = PurePosixPath(pattern)
        if (
            path.is_absolute()
            or ".." in path.parts
            or "\\" in pattern
            or "**" in pattern
            or not pattern.endswith(".deb")
        ):
            raise ConfigError(
                f"{where} contains unsafe pattern {pattern!r}; use a relative .deb name or glob"
            )
    return tuple(dict.fromkeys(patterns))


def _safe_relative_path(value: str, where: str) -> str:
    path = PurePosixPath(value)
    if path.is_absolute() or ".." in path.parts or "\\" in value:
        raise ConfigError(f"{where} contains unsafe path {value!r}")
    return path.as_posix()


def _safe_package_source(value: Any, where: str) -> str:
    if value is None:
        return "common"
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value):
        raise ConfigError(f"{where} must be a safe package source name")
    return value


def _device_input_path(value: str, input_root: Path, device_directory: Path) -> Path:
    path = Path(value).expanduser()
    if path.is_absolute():
        return path.resolve()
    candidate = (input_root / path).resolve()
    if candidate.exists():
        return candidate
    return (device_directory / path).resolve()


def _parse_overlay_layers(
    value: Any,
    input_root: Path,
    device_directory: Path,
    name: str,
) -> tuple[OverlayLayerConfig, ...]:
    data = _mapping(value, f"device {name}.overlays")
    _unknown(data, {"layers"}, f"device {name}.overlays")
    layers: list[OverlayLayerConfig] = []
    for index, item in enumerate(_list(data.get("layers"), f"device {name}.overlays.layers")):
        where = f"device {name}.overlays.layers[{index}]"
        if isinstance(item, str):
            path = _device_input_path(item, input_root, device_directory)
            layer_name = path.name or f"layer-{index + 1}"
            exclude: tuple[str, ...] = ()
        else:
            layer_data = _mapping(item, where)
            _unknown(layer_data, {"path", "name", "exclude"}, where)
            path_value = layer_data.get("path")
            if not isinstance(path_value, str) or not path_value:
                raise ConfigError(f"{where}.path must be a path")
            path = _device_input_path(path_value, input_root, device_directory)
            layer_name_value = layer_data.get("name", path.name or f"layer-{index + 1}")
            if not isinstance(layer_name_value, str) or not layer_name_value.strip():
                raise ConfigError(f"{where}.name must be a non-empty string")
            layer_name = layer_name_value
            exclude = tuple(
                dict.fromkeys(
                    _safe_relative_path(pattern, f"{where}.exclude")
                    for pattern in _str_list(layer_data.get("exclude"), f"{where}.exclude")
                )
            )
        if not path.is_dir():
            raise ConfigError(f"overlay layer directory does not exist: {path}")
        layers.append(OverlayLayerConfig(name=f"extra:{layer_name}", path=path, exclude=exclude))
    return tuple(layers)


def _parse_firmware(
    value: Any,
    input_root: Path,
    device_directory: Path,
    name: str,
) -> FirmwareConfig:
    data = _mapping(value, f"device {name}.firmware")
    _unknown(data, {"path", "wifi"}, f"device {name}.firmware")
    path_value = data.get("path")
    firmware_path: Path | None = None
    if path_value is not None:
        if not isinstance(path_value, str) or not path_value:
            raise ConfigError(f"device {name}.firmware.path must be a path")
        firmware_path = _device_input_path(path_value, input_root, device_directory)
        if not firmware_path.is_dir():
            raise ConfigError(f"firmware overlay directory does not exist: {firmware_path}")
        if not (firmware_path / "wifi-firmware").is_dir():
            raise ConfigError(f"firmware overlay is missing wifi-firmware: {firmware_path}")
    wifi = tuple(dict.fromkeys(_str_list(data.get("wifi"), f"device {name}.firmware.wifi")))
    for item in wifi:
        if not _FIRMWARE_RE.fullmatch(item):
            raise ConfigError(f"invalid firmware selector: {item!r}")
    if wifi and firmware_path is None:
        raise ConfigError(f"device {name}.firmware.path is required when wifi is set")
    return FirmwareConfig(path=firmware_path, wifi=wifi)


def _parse_package_install_action(value: Any, where: str, default: str) -> str:
    if value is None:
        return default
    if value == "first_boot":
        return "first-boot"
    if not isinstance(value, str) or value not in _PACKAGE_INSTALL_ACTIONS:
        raise ConfigError(
            f"{where} must be one of: {', '.join(sorted(_PACKAGE_INSTALL_ACTIONS))}"
        )
    return value


def _parse_package_refs(
    value: Any,
    name: str,
    default_install_action: str,
) -> tuple[DevicePackageRefConfig, ...]:
    refs: list[DevicePackageRefConfig] = []
    for index, item in enumerate(_list(value, f"device {name}.packages.refs")):
        where = f"device {name}.packages.refs[{index}]"
        if isinstance(item, str):
            path = _package_patterns([item], where)[0]
            refs.append(
                DevicePackageRefConfig(
                    path=path,
                    install_action=default_install_action,
                    source="common",
                )
            )
            continue
        data = _mapping(item, where)
        _unknown(data, {"path", "source", "install", "priority", "category"}, where)
        path_value = data.get("path")
        if not isinstance(path_value, str) or not path_value:
            raise ConfigError(f"{where}.path must be a package path")
        path = _package_patterns([path_value], f"{where}.path")[0]
        source = _safe_package_source(data.get("source"), f"{where}.source")
        install_action = _parse_package_install_action(
            data.get("install"),
            f"{where}.install",
            default_install_action,
        )
        priority = _integer(data.get("priority", 3), f"{where}.priority", 1)
        if priority > 5:
            raise ConfigError(f"{where}.priority must be at most 5")
        category = data.get("category", "ref")
        if not isinstance(category, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]+", category):
            raise ConfigError(f"{where}.category must be a safe label")
        refs.append(
            DevicePackageRefConfig(
                path=path,
                install_action=install_action,
                source=source,
                priority=priority,
                category=category,
            )
        )
    return tuple(refs)


def _parse_device(
    value: Any,
    base: Path,
    *,
    architecture: str,
    distribution: str,
) -> DeviceConfig:
    data = _mapping(value, "device")
    _unknown(data, {"root", "name"}, "device")
    name = data.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ConfigError("device.name is required and must be a safe directory name")
    root_value = data.get("root", "../devices")
    if not isinstance(root_value, str) or not root_value:
        raise ConfigError("device.root must be a path")
    root = _relative_or_absolute_path(root_value, base)
    device_directory = root / name
    definition_path = device_directory / "device.yaml"
    if not definition_path.is_file():
        raise ConfigError(f"device definition does not exist: {definition_path}")
    try:
        definition_raw = yaml.safe_load(definition_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"cannot parse {definition_path}: {exc}") from exc
    definition = _mapping(definition_raw, f"device {name}")
    _unknown(
        definition,
        {
            "version", "name", "architectures", "overlays", "firmware",
            "packages", "rootfs",
        },
        f"device {name}",
    )
    if _integer(definition.get("version", 1), f"device {name}.version") != 1:
        raise ConfigError(f"unsupported device definition version: {definition.get('version')}")
    if definition.get("name", name) != name:
        raise ConfigError(
            f"device definition name {definition.get('name')!r} does not match directory {name!r}"
        )
    architectures = tuple(
        _str_list(definition.get("architectures"), f"device {name}.architectures")
    )
    if not architectures or any(item not in SUPPORTED_ARCHITECTURES for item in architectures):
        raise ConfigError(f"device {name}.architectures must list supported target architectures")
    if architecture not in architectures:
        raise ConfigError(f"device {name} does not support architecture {architecture}")
    package_data = _mapping(definition.get("packages"), f"device {name}.packages")
    _unknown(
        package_data,
        {"device", "install_mode", "refs"},
        f"device {name}.packages",
    )
    install_mode = package_data.get("install_mode", "install")
    if install_mode not in {"install", "unpack"}:
        raise ConfigError(f"device {name}.packages.install_mode must be install or unpack")
    refs = _parse_package_refs(package_data.get("refs"), name, install_mode)
    overlays = device_directory / "overlays"
    input_root = root.parent
    extra_layers = _parse_overlay_layers(
        definition.get("overlays"), input_root, device_directory, name
    )
    firmware = _parse_firmware(
        definition.get("firmware"), input_root, device_directory, name
    )
    common_packages_directory = root.parent / "packages"
    packages_directory = device_directory / "packages"
    if not overlays.is_dir():
        raise ConfigError(f"device overlays directory does not exist: {overlays}")
    if not packages_directory.is_dir():
        raise ConfigError(f"device packages directory does not exist: {packages_directory}")
    return DeviceConfig(
        name=name,
        root=root,
        definition_path=definition_path,
        definition_sha256=hashlib.sha256(definition_path.read_bytes()).hexdigest(),
        overlays=overlays,
        overlay_layers=(
            *extra_layers,
            *(
                (
                    OverlayLayerConfig(
                        name="firmware",
                        path=firmware.path,
                        exclude=("firmware.sh", "wifi-firmware"),
                    ),
                )
                if firmware.path is not None
                else ()
            ),
            OverlayLayerConfig(name=f"device:{name}", path=overlays),
        ),
        firmware=firmware,
        common_packages_directory=common_packages_directory,
        packages_directory=packages_directory,
        architectures=architectures,
        packages=DevicePackagesConfig(
            device=_package_patterns(package_data.get("device"), f"device {name}.packages.device"),
            refs=refs,
            install_mode=install_mode,
        ),
    )


def _parse_hooks(value: Any, base: Path) -> HooksConfig:
    data = _mapping(value, "hooks")
    _unknown(data, {"pre_overlay", "post_overlay", "chroot", "environment"}, "hooks")

    def hook_paths(name: str) -> tuple[Path, ...]:
        return tuple(
            _relative_or_absolute_path(path, base)
            for path in _str_list(data.get(name), f"hooks.{name}")
        )

    environment = _mapping(data.get("environment"), "hooks.environment")
    for key, item in environment.items():
        if not isinstance(key, str) or not _ENV_RE.fullmatch(key):
            raise ConfigError(f"invalid hooks.environment key: {key!r}")
        if not isinstance(item, (str, int, float, bool)):
            raise ConfigError(f"hooks.environment.{key} must be a scalar")
    return HooksConfig(
        pre_overlay=hook_paths("pre_overlay"),
        post_overlay=hook_paths("post_overlay"),
        chroot=hook_paths("chroot"),
        environment={str(key): str(item) for key, item in environment.items()},
    )


def parse_size(value: Any, where: str, *, allow_auto: bool = False) -> int | None:
    if allow_auto and value == "auto":
        return None
    if isinstance(value, int) and not isinstance(value, bool):
        if value <= 0:
            raise ConfigError(f"{where} must be greater than zero")
        return value
    if not isinstance(value, str):
        expected = "'auto' or a size" if allow_auto else "a size"
        raise ConfigError(f"{where} must be {expected}")
    match = _SIZE_RE.fullmatch(value.strip())
    if not match:
        raise ConfigError(
            f"{where} must use bytes or a KiB/MiB/GiB/TiB suffix"
        )
    amount = int(match.group(1))
    factors = {
        "b": 1,
        "kib": 1024,
        "mib": 1024**2,
        "gib": 1024**3,
        "tib": 1024**4,
    }
    result = amount * factors[(match.group(2) or "B").lower()]
    if result <= 0:
        raise ConfigError(f"{where} must be greater than zero")
    return result


def _parse_image(value: Any) -> ImageConfig:
    data = _mapping(value, "output.image")
    _unknown(
        data,
        {
            "enabled", "size", "minimum_size", "free_space", "label",
            "block_size", "reserved_percent", "uuid",
        },
        "output.image",
    )
    label = data.get("label", "rootfs")
    if not isinstance(label, str) or not label or len(label.encode("utf-8")) > 16:
        raise ConfigError("output.image.label must be 1-16 bytes")
    block_size = _integer(data.get("block_size", 4096), "output.image.block_size")
    if block_size not in {1024, 2048, 4096}:
        raise ConfigError("output.image.block_size must be 1024, 2048, or 4096")
    reserved = _integer(
        data.get("reserved_percent", 0), "output.image.reserved_percent", 0
    )
    if reserved > 50:
        raise ConfigError("output.image.reserved_percent cannot exceed 50")
    filesystem_uuid = data.get("uuid")
    if filesystem_uuid is not None:
        if not isinstance(filesystem_uuid, str):
            raise ConfigError("output.image.uuid must be a UUID string")
        try:
            filesystem_uuid = str(uuid_module.UUID(filesystem_uuid))
        except ValueError as exc:
            raise ConfigError("output.image.uuid must be a UUID string") from exc
    minimum_size = parse_size(
        data.get("minimum_size", "512MiB"), "output.image.minimum_size"
    )
    free_space = parse_size(
        data.get("free_space", "256MiB"), "output.image.free_space"
    )
    assert minimum_size is not None and free_space is not None
    return ImageConfig(
        enabled=_boolean(data.get("enabled", False), "output.image.enabled"),
        size=parse_size(data.get("size", "auto"), "output.image.size", allow_auto=True),
        minimum_size=minimum_size,
        free_space=free_space,
        label=label,
        block_size=block_size,
        reserved_percent=reserved,
        uuid=filesystem_uuid,
    )


def _parse_output(value: Any, base: Path) -> OutputConfig:
    data = _mapping(value, "output")
    _unknown(
        data,
        {
            "directory", "prebuilt_directory", "log_directory", "performance_directory", "format",
            "compression_level", "work_directory", "cache_directory", "use_cache",
            "keep_workdir_on_failure", "source_date_epoch", "image",
        },
        "output",
    )
    format_name = data.get("format", "tar.zst")
    if format_name not in _FORMATS:
        raise ConfigError(f"output.format must be one of: {', '.join(sorted(_FORMATS))}")
    default_level = 10 if format_name == "tar.zst" else 6
    level = _integer(
        data.get("compression_level", default_level),
        "output.compression_level",
        0,
    )
    maximum = 19 if format_name == "tar.zst" else 9
    if level > maximum:
        raise ConfigError(f"output.compression_level cannot exceed {maximum} for {format_name}")
    epoch = data.get("source_date_epoch")
    if epoch is not None:
        epoch = _integer(epoch, "output.source_date_epoch", 0)

    def path_field(name: str, default: str) -> Path:
        item = data.get(name, default)
        if not isinstance(item, str) or not item:
            raise ConfigError(f"output.{name} must be a path")
        return _relative_or_absolute_path(item, base)

    return OutputConfig(
        directory=path_field("directory", "../out/dist"),
        prebuilt_directory=path_field("prebuilt_directory", "../prebuilt"),
        log_directory=path_field("log_directory", "../out/logs"),
        performance_directory=path_field("performance_directory", "../out/perf"),
        format=format_name,
        compression_level=level,
        work_directory=path_field("work_directory", "../out/work/rootfs-builder"),
        cache_directory=path_field("cache_directory", "../.cache/rootfs-builder"),
        use_cache=_boolean(data.get("use_cache", True), "output.use_cache"),
        keep_workdir_on_failure=_boolean(
            data.get("keep_workdir_on_failure", False),
            "output.keep_workdir_on_failure",
        ),
        source_date_epoch=epoch,
        image=_parse_image(data.get("image")),
    )


def _read_yaml_mapping(source: Path, where: str) -> dict[str, Any]:
    try:
        raw = yaml.safe_load(source.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(f"cannot parse {source}: {exc}") from exc
    return _mapping(raw, where)


def _device_entry_root(source: Path) -> Path:
    # Standard layout: <repo>/devices/<device>/device.yaml.
    if source.parent.parent.name == "devices":
        return source.parent.parent.parent
    return source.parent


def _parse_device_rootfs_profile(
    source: Path,
    data: Mapping[str, Any],
    distribution: str | None,
    profile: str | None,
    rootfs_config: str | Path | None,
) -> tuple[str, str, Path]:
    rootfs = _mapping(data.get("rootfs"), "device.rootfs")
    if not rootfs:
        raise ConfigError("device.rootfs cannot be empty")
    unknown = sorted(set(rootfs) - set(DISTRIBUTIONS))
    if unknown:
        raise ConfigError(f"unknown device.rootfs distribution(s): {', '.join(unknown)}")
    input_root = _device_entry_root(source)
    if rootfs_config is not None:
        explicit_config = _device_input_path(str(rootfs_config), input_root, source.parent)
        selected_profile = profile or _profile_name_from_path(explicit_config)
        selected_distribution = distribution
        if selected_distribution is None and explicit_config.is_file():
            explicit_data = _read_yaml_mapping(explicit_config, "rootfs profile configuration")
            value = explicit_data.get("distribution")
            if isinstance(value, str) and value:
                selected_distribution = value
        return selected_distribution or next(iter(rootfs)), selected_profile, explicit_config
    selected_distribution = distribution or next(iter(rootfs))
    if selected_distribution not in rootfs:
        raise ConfigError(
            f"unknown rootfs distribution {selected_distribution!r}; "
            f"available: {', '.join(rootfs)}"
        )
    distribution_data = _mapping(
        rootfs.get(selected_distribution),
        f"device.rootfs.{selected_distribution}",
    )
    _unknown(
        distribution_data,
        {"default", "profiles"},
        f"device.rootfs.{selected_distribution}",
    )
    profiles_raw = _mapping(
        distribution_data.get("profiles"),
        f"device.rootfs.{selected_distribution}.profiles",
    )
    if not profiles_raw:
        raise ConfigError(f"device.rootfs.{selected_distribution}.profiles cannot be empty")
    profiles: dict[str, Path] = {}
    for name, value in profiles_raw.items():
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
            raise ConfigError(f"invalid device.rootfs profile name: {name!r}")
        if not isinstance(value, str) or not value:
            raise ConfigError(
                f"device.rootfs.{selected_distribution}.profiles.{name} must be a path"
            )
        profiles[name] = _device_input_path(value, input_root, source.parent)
    default = distribution_data.get("default", next(iter(profiles)))
    if not isinstance(default, str) or default not in profiles:
        raise ConfigError(
            f"device.rootfs.{selected_distribution}.default must name an existing profile"
        )
    selected = profile or default
    if selected not in profiles:
        raise ConfigError(
            f"unknown {selected_distribution} rootfs profile {selected!r}; "
            f"available: {', '.join(sorted(profiles))}"
        )
    return selected_distribution, selected, profiles[selected]


def _profile_name_from_path(path: Path) -> str:
    return path.stem


def _parse_device_architecture(
    source: Path,
    data: Mapping[str, Any],
    architecture: str | None,
) -> str:
    name = data.get("name", source.parent.name)
    architectures = tuple(_str_list(data.get("architectures"), f"device {name}.architectures"))
    if not architectures or any(item not in SUPPORTED_ARCHITECTURES for item in architectures):
        raise ConfigError(f"device {name}.architectures must list supported target architectures")
    selected = architecture or architectures[0]
    if selected not in architectures:
        raise ConfigError(
            f"device {name} does not support architecture {selected}; "
            f"available: {', '.join(architectures)}"
        )
    return selected


def _load_device_entry(
    source: Path,
    data: Mapping[str, Any],
    rootfs_distribution: str | None,
    rootfs_profile: str | None,
    rootfs_config: str | Path | None,
    architecture: str | None,
) -> BuildConfig:
    selected_distribution, selected_profile, rootfs_config = _parse_device_rootfs_profile(
        source,
        data,
        rootfs_distribution,
        rootfs_profile,
        rootfs_config,
    )
    selected_architecture = _parse_device_architecture(source, data, architecture)
    if not rootfs_config.is_file():
        raise ConfigError(f"rootfs profile configuration does not exist: {rootfs_config}")
    rootfs_data = _read_yaml_mapping(rootfs_config, "configuration")
    if "device" in rootfs_data:
        raise ConfigError("rootfs profile must not set device; select devices via device.yaml")
    if rootfs_data.get("distribution") != selected_distribution:
        raise ConfigError(
            f"rootfs profile {selected_distribution}/{selected_profile} points to "
            f"{rootfs_data.get('distribution')!r} configuration: {rootfs_config}"
        )
    rootfs_data["device"] = {
        "root": str(source.parent.parent),
        "name": source.parent.name,
    }
    config = _load_build_config(rootfs_config, rootfs_data, selected_architecture)
    return replace(
        config,
        entry_path=source,
        rootfs_distribution=selected_distribution,
        rootfs_profile=selected_profile,
    )


def _load_build_config(
    source: Path,
    data: Mapping[str, Any],
    architecture: str,
) -> BuildConfig:
    _unknown(
        data,
        {
            "version", "name", "distribution", "suite", "mirror",
            "components", "keyring", "variant", "snapshot", "apt", "packages",
            "system", "device", "hooks", "output",
        },
        "configuration",
    )
    version = _integer(data.get("version", 1), "version", 1)
    if version != 1:
        raise ConfigError(f"unsupported configuration version: {version}")
    distribution = data.get("distribution")
    if distribution not in DISTRIBUTIONS:
        raise ConfigError(f"distribution must be one of: {', '.join(DISTRIBUTIONS)}")
    defaults = DISTRIBUTIONS[distribution]
    suite = data.get("suite", defaults.suite)
    if suite not in defaults.supported_suites:
        raise ConfigError(
            f"unsupported {distribution} suite {suite!r}; supported: "
            f"{', '.join(defaults.supported_suites)}"
        )
    if architecture not in SUPPORTED_ARCHITECTURES:
        raise ConfigError(
            f"architecture must be one of: {', '.join(SUPPORTED_ARCHITECTURES)}"
        )
    name = data.get("name", "rootfs")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", name):
        raise ConfigError("name may only contain letters, digits, '.', '_' and '-'")
    mirror = data.get("mirror", defaults.mirror)
    if not isinstance(mirror, str) or not mirror.startswith(("http://", "https://", "file:")):
        raise ConfigError("mirror must be an HTTP(S) or file URL")
    components = _str_list(data.get("components", list(defaults.components)), "components")
    if not components:
        raise ConfigError("components cannot be empty")
    keyring_value = data.get("keyring", defaults.keyring)
    if not isinstance(keyring_value, str) or not keyring_value:
        raise ConfigError("keyring must be a path")
    keyring = _relative_or_absolute_path(keyring_value, source.parent)
    variant = data.get("variant", "minbase")
    if not isinstance(variant, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", variant):
        raise ConfigError("invalid variant")
    device = _parse_device(
        data.get("device"),
        source.parent,
        architecture=architecture,
        distribution=distribution,
    )
    return BuildConfig(
        source_path=source,
        version=version,
        name=name,
        distribution=distribution,
        suite=suite,
        architecture=architecture,
        mirror=mirror,
        components=tuple(dict.fromkeys(components)),
        keyring=keyring,
        variant=variant,
        snapshot=_parse_snapshot(data.get("snapshot")),
        apt=_parse_apt(data.get("apt")),
        packages=_parse_packages(data.get("packages")),
        system=_parse_system(data.get("system")),
        device=device,
        hooks=_parse_hooks(data.get("hooks"), source.parent),
        output=_parse_output(data.get("output"), source.parent),
    )


def load_config(
    path: str | Path,
    *,
    rootfs_distribution: str | None = None,
    rootfs_profile: str | None = None,
    rootfs_config: str | Path | None = None,
    architecture: str | None = None,
) -> BuildConfig:
    source = Path(path).expanduser().resolve()
    if not source.is_file():
        raise ConfigError(f"configuration file does not exist: {source}")
    data = _read_yaml_mapping(source, "configuration")
    return _load_device_entry(
        source,
        data,
        rootfs_distribution,
        rootfs_profile,
        rootfs_config,
        architecture,
    )


def dump_effective_config(config: BuildConfig, *, redact: bool = True) -> str:
    data = config.effective_dict(redact=redact)
    data.pop("source_path", None)
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True)
