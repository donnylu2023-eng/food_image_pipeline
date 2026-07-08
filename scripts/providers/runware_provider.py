"""Runware image generation provider."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from providers.base import GenerateImageResult, failure_result, success_result

DEFAULT_API_URL = "https://api.runware.ai/v1"


def get_runware_api_key() -> str:
    project_root = Path(__file__).resolve().parents[2]
    load_dotenv(project_root / ".env")
    return os.getenv("RUNWARE_API_KEY", "").strip()


def get_runware_config(config: dict[str, Any]) -> dict[str, Any]:
    providers = config.get("providers", {})
    runware_cfg = providers.get("runware", {})
    if isinstance(runware_cfg, dict):
        return runware_cfg
    return {}


def resolve_runware_model(config: dict[str, Any]) -> str:
    runware_cfg = get_runware_config(config)
    return str(runware_cfg.get("model", "runware:100@1")).strip()


def resolve_runware_api_url(config: dict[str, Any]) -> str:
    runware_cfg = get_runware_config(config)
    return str(runware_cfg.get("api_url", DEFAULT_API_URL)).strip()


def build_runware_payload(config: dict[str, Any], prompt: str) -> dict[str, Any]:
    runware_cfg = get_runware_config(config)
    image_cfg = config.get("image", {})

    width = int(runware_cfg.get("width", 1024))
    height = int(runware_cfg.get("height", 1024))
    if "x" in str(image_cfg.get("size", "")):
        size_parts = str(image_cfg["size"]).lower().split("x")
        if len(size_parts) == 2:
            width = int(size_parts[0])
            height = int(size_parts[1])

    payload: dict[str, Any] = {
        "taskType": "imageInference",
        "taskUUID": str(uuid.uuid4()),
        "positivePrompt": prompt,
        "width": width,
        "height": height,
        "model": resolve_runware_model(config),
        "numberResults": 1,
    }

    if runware_cfg.get("steps") is not None:
        payload["steps"] = int(runware_cfg["steps"])

    output_format = runware_cfg.get("output_format")
    if output_format:
        payload["outputFormat"] = str(output_format).upper()

    return payload


def download_image_url(image_url: str) -> bytes:
    response = requests.get(image_url, timeout=120)
    response.raise_for_status()
    return response.content


def generate_image(
    config: dict[str, Any],
    *,
    prompt: str,
    reference_path: Path,
    container_path: Path,
) -> GenerateImageResult:
    model = resolve_runware_model(config)
    api_url = resolve_runware_api_url(config)
    api_key = get_runware_api_key()

    if not api_key:
        return failure_result(
            "RUNWARE_API_KEY is missing. Please add it to .env",
            provider="runware",
            model=model,
        )

    _ = (reference_path, container_path)

    try:
        payload = [build_runware_payload(config, prompt)]
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        }

        response = requests.post(
            api_url,
            json=payload,
            headers=headers,
            timeout=180,
        )

        if response.status_code != 200:
            return failure_result(
                f"Runware API returned status {response.status_code}: {response.text}",
                provider="runware",
                model=model,
            )

        data = response.json()
        if isinstance(data, dict) and data.get("errors"):
            return failure_result(
                str(data["errors"]),
                provider="runware",
                model=model,
            )

        items = data.get("data", []) if isinstance(data, dict) else data
        if not items:
            return failure_result(
                "Runware API returned empty data",
                provider="runware",
                model=model,
            )

        image_url = items[0].get("imageURL")
        if not image_url:
            return failure_result(
                "Runware API response missing imageURL",
                provider="runware",
                model=model,
            )

        image_bytes = download_image_url(image_url)
        return success_result(
            image_bytes,
            provider="runware",
            model=model,
            extra_meta={
                "imageURL": image_url,
                "taskUUID": payload[0]["taskUUID"],
            },
        )
    except Exception as exc:  # noqa: BLE001
        return failure_result(str(exc), provider="runware", model=model)
