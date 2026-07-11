class BuilderError(Exception):
    """A user-facing build error."""


class ConfigError(BuilderError):
    """The build configuration is invalid."""


class HostCapabilityError(BuilderError):
    """The host cannot safely execute the requested build."""


class CommandError(BuilderError):
    """An external command failed."""


class ArchiveError(BuilderError):
    """An archive is invalid or unsafe."""
