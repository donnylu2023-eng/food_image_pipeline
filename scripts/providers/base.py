"""Shared types for image providers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass
class GenerateImageResult:
    success: bool
    image_bytes: bytes | None = None
    error: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def success_result(
    image_bytes: bytes,
    *,
    provider: str,
    model: str,
    extra_meta: dict[str, Any] | None = None,
) -> GenerateImageResult:
    meta = {"provider": provider, "model": model}
    if extra_meta:
        meta.update(extra_meta)
    return GenerateImageResult(
        success=True,
        image_bytes=image_bytes,
        error=None,
        meta=meta,
    )


def failure_result(
    error: str,
    *,
    provider: str,
    model: str,
    extra_meta: dict[str, Any] | None = None,
) -> GenerateImageResult:
    meta = {"provider": provider, "model": model}
    if extra_meta:
        meta.update(extra_meta)
    return GenerateImageResult(
        success=False,
        image_bytes=None,
        error=error,
        meta=meta,
    )
