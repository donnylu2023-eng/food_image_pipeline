"""Unified image generation provider router."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from providers.base import GenerateImageResult
from providers import (
    company_gemini_provider,
    company_gpt_image_edit_provider,
    jd_lingjing_provider,
    openai_provider,
    runware_provider,
)

SUPPORTED_PROVIDERS = (
    "openai",
    "company_openai",
    "company_gemini",
    "company_gpt_image_edit",
    "runware",
    "jd_lingjing",
)


def resolve_provider_name(config: dict[str, Any]) -> str:
    image_cfg = config.get("image", {})
    return str(image_cfg.get("provider", "openai")).strip().lower()


def resolve_model_name(config: dict[str, Any], provider: str | None = None) -> str:
    provider_name = provider or resolve_provider_name(config)
    if provider_name == "company_gemini":
        return company_gemini_provider.resolve_company_gemini_model(config)
    if provider_name == "company_gpt_image_edit":
        return company_gpt_image_edit_provider.resolve_model(config)

    providers = config.get("providers", {})
    provider_cfg = providers.get(provider_name, {})
    if isinstance(provider_cfg, dict):
        if provider_cfg.get("model"):
            return str(provider_cfg["model"]).strip()
        if provider_cfg.get("model_name"):
            return str(provider_cfg["model_name"]).strip()
    return ""


def generate_image(
    config: dict[str, Any],
    *,
    prompt: str,
    reference_path: Path,
    container_path: Path,
    container_reference_url: str | None = None,
    reference_image_url: str | None = None,
    container_type: str | None = None,
    is_retry: bool = False,
    dish_name: str = "",
    dish_visual_desc: str = "",
    dish_id: str = "",
    dish_reference_bytes: bytes | None = None,
    dish_reference_mime: str | None = None,
) -> GenerateImageResult:
    """Route image generation to the provider selected in config.yaml."""
    provider = resolve_provider_name(config)

    if provider in {"openai", "company_openai"}:
        return openai_provider.generate_image(
            config,
            prompt=prompt,
            reference_path=reference_path,
            container_path=container_path,
            provider_name=provider,
        )
    if provider == "company_gpt_image_edit":
        return company_gpt_image_edit_provider.generate_image(
            config,
            prompt=prompt,
            reference_path=reference_path,
            container_path=container_path,
            container_reference_url=container_reference_url,
            reference_image_url=reference_image_url,
            container_type=container_type,
            is_retry=is_retry,
            dish_name=dish_name,
            dish_visual_desc=dish_visual_desc,
            dish_reference_bytes=dish_reference_bytes,
            dish_reference_mime=dish_reference_mime,
        )
    if provider == "company_gemini":
        return company_gemini_provider.generate_image(
            config,
            prompt=prompt,
            reference_path=reference_path,
            container_path=container_path,
            container_reference_url=container_reference_url,
            reference_image_url=reference_image_url,
            container_type=container_type,
            is_retry=is_retry,
            dish_name=dish_name,
            dish_visual_desc=dish_visual_desc,
            dish_id=dish_id,
            dish_reference_bytes=dish_reference_bytes,
            dish_reference_mime=dish_reference_mime,
        )
    if provider == "runware":
        return runware_provider.generate_image(
            config,
            prompt=prompt,
            reference_path=reference_path,
            container_path=container_path,
        )
    if provider == "jd_lingjing":
        return jd_lingjing_provider.generate_image(
            config,
            prompt=prompt,
            reference_path=reference_path,
            container_path=container_path,
            container_reference_url=container_reference_url,
            reference_image_url=reference_image_url,
            container_type=container_type,
            is_retry=is_retry,
        )

    model = resolve_model_name(config, provider)
    return GenerateImageResult(
        success=False,
        image_bytes=None,
        error=(
            f"Unknown image provider '{provider}'. "
            f"Supported providers: {', '.join(SUPPORTED_PROVIDERS)}."
        ),
        meta={"provider": provider, "model": model},
    )
