from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from builder.build.bootstrap import BuildResult, bootstrap
from builder.core.config import BuildConfig
from builder.build.customize import customize


@dataclass(frozen=True)
class FullBuildResult:
    base: BuildResult
    custom: BuildResult


def build(
    config: BuildConfig,
    *,
    base_output: Path | None = None,
    output: Path | None = None,
    force: bool = False,
    create_image: bool | None = None,
    image_output: Path | None = None,
) -> FullBuildResult:
    base = bootstrap(config, output=base_output, force=force)
    custom = customize(
        config,
        base.artifact,
        output=output,
        force=force,
        allow_unverified_base=False,
        create_image=create_image,
        image_output=image_output,
    )
    return FullBuildResult(base=base, custom=custom)
