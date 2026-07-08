"""OpenAI-compatible image generation providers (openai, company_openai)."""

from __future__ import annotations

import base64
import os
import re
from pathlib import Path
from typing import Any, Callable

import requests
from dotenv import load_dotenv

from providers.base import GenerateImageResult, failure_result, success_result
from utils import ROOT, encode_image_file_for_data_url, get_api_key

PROVIDER_OPENAI = "openai"
PROVIDER_COMPANY_OPENAI = "company_openai"
DATA_URL_PATTERN = re.compile(r"^data:image/[^;]+;base64,(.+)$", re.DOTALL)


def resolve_openai_model(config: dict[str, Any]) -> str:
    return resolve_openai_compatible_model(config, PROVIDER_OPENAI)


def resolve_openai_compatible_model(config: dict[str, Any], provider_name: str) -> str:
    providers = config.get("providers", {})
    provider_cfg = providers.get(provider_name, {})
    if isinstance(provider_cfg, dict) and provider_cfg.get("model"):
        return str(provider_cfg["model"]).strip()
    if provider_name == PROVIDER_COMPANY_OPENAI:
        return "Gemini-3.1-Flash-Image-Preview"
    return "gpt-image-2"


def read_provider_env(env_var_name: str) -> str:
    load_dotenv(ROOT / ".env")
    value = os.getenv(env_var_name, "").strip()
    if not value:
        raise RuntimeError(
            f"{env_var_name} is missing. Set it in .env or the environment."
        )
    return value


def create_openai_client(config: dict[str, Any], provider_name: str):
    from openai import OpenAI

    if provider_name == PROVIDER_OPENAI:
        return OpenAI(api_key=get_api_key())

    provider_cfg = config.get("providers", {}).get(provider_name, {})
    if not isinstance(provider_cfg, dict):
        provider_cfg = {}

    api_key_env = str(provider_cfg.get("api_key_env", "COMPANY_AI_API_KEY")).strip()
    base_url_env = str(provider_cfg.get("base_url_env", "COMPANY_AI_BASE_URL")).strip()
    api_key = read_provider_env(api_key_env)
    base_url = read_provider_env(base_url_env)
    return OpenAI(api_key=api_key, base_url=base_url.rstrip("/"))


def decode_data_url(data_url: str) -> bytes:
    match = DATA_URL_PATTERN.match(data_url.strip())
    if not match:
        raise ValueError("Unsupported data URL format in image response")
    return base64.b64decode(match.group(1))


def download_image_url(url: str) -> bytes:
    response = requests.get(url, timeout=120)
    response.raise_for_status()
    return response.content


def decode_image_item(item: Any) -> bytes:
    if isinstance(item, dict):
        b64_data = item.get("b64_json") or item.get("base64")
        if b64_data:
            return base64.b64decode(b64_data)
        url = item.get("url")
        if url:
            if str(url).startswith("data:"):
                return decode_data_url(str(url))
            return download_image_url(str(url))
        raise ValueError("Image response item has no b64_json or url")

    b64_data = getattr(item, "b64_json", None)
    if b64_data:
        return base64.b64decode(b64_data)

    url = getattr(item, "url", None)
    if url:
        if str(url).startswith("data:"):
            return decode_data_url(str(url))
        return download_image_url(str(url))

    raise ValueError("Image response item has no b64_json or url")


def extract_image_bytes_from_response(response: Any) -> bytes:
    data = getattr(response, "data", None)
    if data:
        return decode_image_item(data[0])

    if isinstance(response, dict):
        if response.get("data"):
            return decode_image_item(response["data"][0])
        output = response.get("output") or response.get("images")
        if isinstance(output, list) and output:
            return decode_image_item(output[0])

    chat_bytes = extract_image_bytes_from_chat_response(response)
    if chat_bytes:
        return chat_bytes

    raise ValueError("Image API response did not contain image data")


def extract_image_bytes_from_chat_response(response: Any) -> bytes | None:
    choices = getattr(response, "choices", None)
    if not choices and isinstance(response, dict):
        choices = response.get("choices")
    if not choices:
        return None

    message = choices[0].message if hasattr(choices[0], "message") else choices[0].get("message")
    if not message:
        return None

    content = message.content if hasattr(message, "content") else message.get("content")
    if isinstance(content, str):
        if content.startswith("data:image"):
            return decode_data_url(content)
        match = DATA_URL_PATTERN.search(content)
        if match:
            return base64.b64decode(match.group(1))
        return None

    if not isinstance(content, list):
        return None

    for part in content:
        if not isinstance(part, dict):
            continue
        part_type = part.get("type")
        if part_type == "image_url":
            url = part.get("image_url", {}).get("url", "")
            if url.startswith("data:"):
                return decode_data_url(url)
            if url:
                return download_image_url(url)
        if part_type == "image":
            inline = part.get("image", {})
            b64_data = inline.get("data") or inline.get("base64")
            if b64_data:
                return base64.b64decode(b64_data)
        if part_type == "output_image":
            b64_data = part.get("b64_json") or part.get("base64")
            if b64_data:
                return base64.b64decode(b64_data)
    return None


def build_edit_kwargs(
    *,
    provider_name: str,
    model: str,
    prompt: str,
    image_cfg: dict[str, Any],
    include_quality: bool,
    include_size: bool,
) -> dict[str, Any]:
    kwargs: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "n": 1,
    }
    if include_size:
        size = str(image_cfg.get("size", "")).strip()
        if size:
            kwargs["size"] = size
    if include_quality and provider_name == PROVIDER_OPENAI:
        quality = str(image_cfg.get("quality", "")).strip()
        if quality:
            kwargs["quality"] = quality
    return kwargs


def request_images_edit(
    client: Any,
    *,
    provider_name: str,
    model: str,
    prompt: str,
    container_path: Path,
    reference_path: Path,
    image_cfg: dict[str, Any],
    include_quality: bool,
    include_size: bool,
) -> Any:
    kwargs = build_edit_kwargs(
        provider_name=provider_name,
        model=model,
        prompt=prompt,
        image_cfg=image_cfg,
        include_quality=include_quality,
        include_size=include_size,
    )
    with open(container_path, "rb") as container_file, open(reference_path, "rb") as ref_file:
        kwargs["image"] = [container_file, ref_file]
        return client.images.edit(**kwargs)


def request_images_generate(
    client: Any,
    *,
    provider_name: str,
    model: str,
    prompt: str,
    image_cfg: dict[str, Any],
    include_size: bool,
) -> Any:
    kwargs: dict[str, Any] = {
        "model": model,
        "prompt": prompt,
        "n": 1,
    }
    if include_size:
        size = str(image_cfg.get("size", "")).strip()
        if size:
            kwargs["size"] = size
    if provider_name == PROVIDER_OPENAI:
        quality = str(image_cfg.get("quality", "")).strip()
        if quality:
            kwargs["quality"] = quality
    return client.images.generate(**kwargs)


def request_chat_completions_image(
    client: Any,
    *,
    model: str,
    prompt: str,
    container_path: Path,
    reference_path: Path,
) -> Any:
    return client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": encode_image_file_for_data_url(container_path)},
                    },
                    {
                        "type": "image_url",
                        "image_url": {"url": encode_image_file_for_data_url(reference_path)},
                    },
                ],
            }
        ],
    )


def build_generation_attempts(
    provider_name: str,
) -> list[tuple[str, Callable[..., Any]]]:
    attempts: list[tuple[str, Callable[..., Any]]] = [
        ("images.edit", lambda **ctx: request_images_edit(include_quality=True, include_size=True, **ctx)),
        ("images.edit(no_quality)", lambda **ctx: request_images_edit(include_quality=False, include_size=True, **ctx)),
        ("images.edit(no_size)", lambda **ctx: request_images_edit(include_quality=False, include_size=False, **ctx)),
        ("images.generate", lambda **ctx: request_images_generate(include_size=True, **ctx)),
        ("images.generate(no_size)", lambda **ctx: request_images_generate(include_size=False, **ctx)),
    ]
    if provider_name == PROVIDER_COMPANY_OPENAI:
        attempts.append(
            ("chat.completions", lambda **ctx: request_chat_completions_image(**ctx)),
        )
    return attempts


def generate_image(
    config: dict[str, Any],
    *,
    prompt: str,
    reference_path: Path,
    container_path: Path,
    provider_name: str = PROVIDER_OPENAI,
) -> GenerateImageResult:
    model = resolve_openai_compatible_model(config, provider_name)
    image_cfg = config.get("image", {})
    errors: list[str] = []

    try:
        client = create_openai_client(config, provider_name)
    except Exception as exc:  # noqa: BLE001
        return failure_result(str(exc), provider=provider_name, model=model)

    context = {
        "client": client,
        "provider_name": provider_name,
        "model": model,
        "prompt": prompt,
        "container_path": container_path,
        "reference_path": reference_path,
        "image_cfg": image_cfg,
    }

    for label, attempt in build_generation_attempts(provider_name):
        try:
            response = attempt(**context)
            image_bytes = extract_image_bytes_from_response(response)
            return success_result(
                image_bytes,
                provider=provider_name,
                model=model,
                extra_meta={"api_method": label},
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{label}: {exc}")

    return failure_result(
        " | ".join(errors[-4:]) if errors else "All image API attempts failed",
        provider=provider_name,
        model=model,
    )
