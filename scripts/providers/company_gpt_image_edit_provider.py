"""Company internal gpt-image edits API provider."""

from __future__ import annotations

import base64
import os
import time
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import requests
from dotenv import load_dotenv
from PIL import Image

from providers.base import GenerateImageResult, failure_result, success_result
from utils import ROOT, encode_image_bytes_for_data_url, encode_image_file_for_data_url

PROVIDER_NAME = "company_gpt_image_edit"
EDITS_ENDPOINT = "/images/edits"
DEFAULT_MODEL = "gpt-image-1"
DEFAULT_SIZE = "1024x1024"
DEFAULT_QUALITY = "high"
DEFAULT_INPUT_FIDELITY = "high"
DEFAULT_TIMEOUT_SECONDS = 180
RESPONSE_TEXT_PREVIEW_CHARS = 300

FAILURE_KIND_RATE_LIMITED = "rate_limited"
FAILURE_KIND_TEMPORARY_API_ERROR = "temporary_api_error"
FAILURE_KIND_IMAGE_NOT_FOUND = "IMAGE_NOT_FOUND"

TEMPORARY_HTTP_STATUSES = {502, 503, 504}
USER_AGENT = "food_image_pipeline/1.0"


def get_provider_config(config: dict[str, Any]) -> dict[str, Any]:
    providers = config.get("providers", {})
    provider_cfg = providers.get(PROVIDER_NAME, {})
    return provider_cfg if isinstance(provider_cfg, dict) else {}


def read_env_value(env_var_name: str) -> str:
    load_dotenv(ROOT / ".env")
    value = os.getenv(env_var_name, "").strip()
    if not value:
        raise RuntimeError(
            f"{env_var_name} is missing. Set it in .env or the environment."
        )
    return value


def resolve_model(config: dict[str, Any]) -> str:
    provider_cfg = get_provider_config(config)
    config_model = str(provider_cfg.get("model", "")).strip()
    if config_model:
        return config_model

    load_dotenv(ROOT / ".env")
    env_model = os.getenv("COMPANY_AI_MODEL", "").strip()
    if env_model:
        return env_model
    return DEFAULT_MODEL


def resolve_edits_url(config: dict[str, Any]) -> str:
    provider_cfg = get_provider_config(config)
    base_url_env = str(provider_cfg.get("base_url_env", "COMPANY_AI_BASE_URL")).strip()
    base_url = read_env_value(base_url_env).rstrip("/")
    endpoint = str(provider_cfg.get("endpoint", EDITS_ENDPOINT)).strip()
    if not endpoint.startswith("/"):
        endpoint = f"/{endpoint}"
    return f"{base_url}{endpoint}"


def resolve_timeout_seconds(config: dict[str, Any]) -> int:
    provider_cfg = get_provider_config(config)
    try:
        return int(provider_cfg.get("timeout_seconds", DEFAULT_TIMEOUT_SECONDS))
    except (TypeError, ValueError):
        return DEFAULT_TIMEOUT_SECONDS


def is_deferred_retry_failure_kind(failure_kind: str | None) -> bool:
    return failure_kind in {
        FAILURE_KIND_TEMPORARY_API_ERROR,
        FAILURE_KIND_RATE_LIMITED,
    }


def guess_mime_type_from_url(url: str) -> str:
    path = urlparse(url).path.lower()
    if path.endswith(".png"):
        return "image/png"
    if path.endswith(".jpg") or path.endswith(".jpeg"):
        return "image/jpeg"
    if path.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def bytes_to_data_url(image_bytes: bytes, mime_type: str) -> str:
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def download_image_bytes(url: str) -> tuple[bytes, str]:
    response = requests.get(
        url,
        timeout=120,
        headers={"User-Agent": USER_AGENT},
    )
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "").split(";")[0].strip()
    if content_type.startswith("image/"):
        mime_type = content_type
    else:
        mime_type = guess_mime_type_from_url(url)
    return response.content, mime_type


def load_dish_reference_data_url(
    *,
    reference_image_url: str | None,
) -> str | None:
    if reference_image_url and reference_image_url.startswith(("http://", "https://")):
        image_bytes, mime_type = download_image_bytes(reference_image_url)
        return bytes_to_data_url(image_bytes, mime_type)
    return None


def build_plate_edit_prompt(
    *,
    dish_name: str,
    dish_visual_desc: str = "",
    is_retry: bool = False,
) -> str:
    lines = [
        f"Generate a realistic appetizing e-commerce food product photo for: {dish_name}.",
        "Image 1 is the fixed container template and has the highest priority.",
        "Keep the exact container from Image 1 unchanged: do not redraw, resize, recolor, "
        "rotate, replace, or redesign the container in any way.",
        "Only add the food inside the container; the container shape, matte ceramic material, "
        "color, rim, depth, and 45-degree viewing angle must remain pixel-consistent with Image 1.",
        "The container must stay exactly centered in the frame, matching Image 1 position and scale.",
        "The container must occupy about 70% of the image width and height, centered with equal "
        "white margins on all four sides; never let the container touch or extend beyond the image edges.",
        "Image 2 is the dish reference image, used only for food content, ingredients, "
        "colors, cooking state, and plating cues.",
        "Ignore the container size, composition, background, props, and camera angle in Image 2.",
    ]
    if dish_visual_desc:
        lines.append(f"Dish visual notes: {dish_visual_desc}.")
    lines.extend(
        [
            "Pure white background (#FFFFFF), seamless uniform white, no gray gradient or scene backdrop.",
            "No shadow, drop shadow, cast shadow, or contact shadow under the container on the background.",
            "45-degree overhead product photography, not top-down.",
            "The container must be centered in the image.",
            "The food must be strictly centered inside the container (mandatory): "
            "visual mass aligned with container geometric center, symmetric on all sides, "
            "even rim margin, no offset to any side.",
            "The food must fill 75% to 80% of the plate's total visible area (area ratio, not diameter); "
            "the food should look large, abundant, and substantial, leaving only a thin even rim of empty plate around it.",
            "If the reference dish is sparse or low portion, automatically increase food quantity moderately "
            "for an abundant full-plate look; stay centered.",
            "The plate must not look empty or sparse.",
            "No empty plate feeling.",
            "No overflow outside the container.",
            "No chopsticks, spoon, fork, tablecloth, placemat, text, watermark, or extra props.",
            "Make the dish look fresh, realistic, clear, and appetizing.",
            "Negative: no pure white plate, no glossy white porcelain, "
            "no wrong container style, no wrong container color, "
            "no shadow under plate, no drop shadow, no cast shadow, no contact shadow, "
            "no gray background.",
        ]
    )
    if is_retry:
        lines.extend(
            [
                "RETRY: strictly preserve Image 1 container.",
                "Do not change container angle or style.",
                "Strictly center the food inside the container; fix any offset or asymmetric placement.",
                "Match e-commerce food product photography standards.",
            ]
        )
    return " ".join(lines)


def build_bowl_edit_prompt(
    *,
    dish_name: str,
    dish_visual_desc: str = "",
    is_retry: bool = False,
) -> str:
    lines = [
        f"Generate a realistic appetizing e-commerce food product photo for: {dish_name}.",
        "Image 1 is the fixed container template and has the highest priority.",
        "Keep the exact container from Image 1 unchanged: do not redraw, resize, recolor, "
        "rotate, replace, or redesign the container in any way.",
        "Only add the food inside the container; the container shape, matte ceramic material, "
        "color, rim, depth, and 45-degree viewing angle must remain pixel-consistent with Image 1.",
        "The container must stay exactly centered in the frame, matching Image 1 position and scale.",
        "The container must occupy about 70% of the image width and height, centered with equal "
        "white margins on all four sides; never let the container touch or extend beyond the image edges.",
        "Image 2 is the dish reference image, used only for food content, ingredients, "
        "colors, cooking state, and plating cues.",
        "Ignore the container size, composition, background, props, and camera angle in Image 2.",
    ]
    if dish_visual_desc:
        lines.append(f"Dish visual notes: {dish_visual_desc}.")
    lines.extend(
        [
            "Pure white background (#FFFFFF), seamless uniform white, no gray gradient or scene backdrop.",
            "No shadow, drop shadow, cast shadow, or contact shadow under the container on the background.",
            "45-degree overhead product photography, not top-down.",
            "The container must be centered in the image.",
            "The food must be strictly centered inside the container (mandatory): "
            "visual mass aligned with container geometric center, symmetric on all sides, "
            "even rim margin, no offset to any side.",
            "Food should fill about 80% to 85% of the visible inner area of the container; "
            "the container must not look empty or sparse.",
            "No empty bowl feeling.",
            "No overflow outside the container.",
            "No chopsticks, spoon, fork, tablecloth, placemat, text, watermark, or extra props.",
            "Make the dish look fresh, realistic, clear, and appetizing.",
            "Negative: no pure white bowl, no glossy white porcelain, "
            "no wrong container style, no wrong container color, "
            "no shadow under bowl, no drop shadow, no cast shadow, no contact shadow, "
            "no gray background.",
        ]
    )
    if is_retry:
        lines.extend(
            [
                "RETRY: strictly preserve Image 1 container.",
                "Do not change container angle or style.",
                "Strictly center the food inside the container; fix any offset or asymmetric placement.",
                "Match e-commerce food product photography standards.",
            ]
        )
    return " ".join(lines)


def build_edit_prompt(
    *,
    dish_name: str,
    container_type: str | None,
    dish_visual_desc: str = "",
    is_retry: bool = False,
) -> str:
    ctype = (container_type or "plate").strip().lower()
    if ctype == "bowl":
        return build_bowl_edit_prompt(
            dish_name=dish_name,
            dish_visual_desc=dish_visual_desc,
            is_retry=is_retry,
        )
    return build_plate_edit_prompt(
        dish_name=dish_name,
        dish_visual_desc=dish_visual_desc,
        is_retry=is_retry,
    )


def build_request_payload(
    config: dict[str, Any],
    *,
    prompt: str,
    image_data_urls: list[str],
    model: str,
) -> dict[str, Any]:
    provider_cfg = get_provider_config(config)
    payload: dict[str, Any] = {
        "image": image_data_urls,
        "prompt": prompt,
        "model": model,
    }
    # Some compatible edit endpoints only accept the four fields shown above
    # plus response_format. Set an optional field to null in YAML to omit it.
    optional_fields = {
        "size": DEFAULT_SIZE,
        "quality": DEFAULT_QUALITY,
        "input_fidelity": DEFAULT_INPUT_FIDELITY,
        "n": 1,
    }
    for field_name, default_value in optional_fields.items():
        value = provider_cfg.get(field_name, default_value)
        if value is not None and str(value).strip():
            payload[field_name] = value
    response_format = str(provider_cfg.get("response_format", "b64_json")).strip()
    if response_format:
        payload["response_format"] = response_format
    return payload


def decode_b64_json(data: str) -> bytes:
    return base64.b64decode(data)


def download_image_from_url(url: str) -> bytes:
    response = requests.get(url, timeout=120, headers={"User-Agent": USER_AGENT})
    response.raise_for_status()
    return response.content


def extract_image_bytes_from_payload(payload: dict[str, Any]) -> bytes:
    if payload.get("b64_json"):
        return decode_b64_json(str(payload["b64_json"]))

    data = payload.get("data")
    if isinstance(data, list) and data:
        first = data[0]
        if isinstance(first, dict):
            if first.get("b64_json"):
                return decode_b64_json(str(first["b64_json"]))
            if first.get("url"):
                return download_image_from_url(str(first["url"]))

    if payload.get("url"):
        return download_image_from_url(str(payload["url"]))

    raise ValueError("IMAGE_NOT_FOUND: no b64_json or url in response")


def extract_api_error_fields(payload: dict[str, Any]) -> dict[str, Any]:
    nested = payload.get("error")
    if isinstance(nested, dict):
        return {
            "code": nested.get("code", payload.get("code")),
            "status": nested.get("status", payload.get("status")),
            "message": nested.get("message", payload.get("message")),
            "cause": nested.get("cause", payload.get("cause")),
        }
    return {
        "code": payload.get("code"),
        "status": payload.get("status"),
        "message": payload.get("message"),
        "cause": payload.get("cause"),
    }


def safe_response_summary(status_code: int, payload: dict[str, Any]) -> str:
    fields = extract_api_error_fields(payload)
    top_level_keys = list(payload.keys())[:20]
    data = payload.get("data")
    data_count = len(data) if isinstance(data, list) else 0
    return (
        f"status_code={status_code}, "
        f"top_level_keys={top_level_keys}, "
        f"error={payload.get('error')}, "
        f"data_count={data_count}, "
        f"code={fields.get('code')}, "
        f"status={fields.get('status')}, "
        f"message={fields.get('message')}"
    )


def parse_response_payload(response: requests.Response) -> tuple[dict[str, Any], bool]:
    raw_text = response.text or ""
    try:
        parsed = response.json()
    except ValueError:
        preview = raw_text[:RESPONSE_TEXT_PREVIEW_CHARS]
        if preview:
            print(f"gpt-image edit response text preview: {preview}")
        return (
            {
                "status": "INVALID_JSON",
                "message": "Response body is not valid JSON",
            },
            True,
        )
    if isinstance(parsed, dict):
        return parsed, False
    return {"status": "INVALID_PAYLOAD", "message": str(type(parsed))}, False


def classify_http_failure(
    status_code: int,
    payload: dict[str, Any],
) -> str | None:
    fields = extract_api_error_fields(payload)
    if status_code == 429 or str(fields.get("status", "")).upper() == "RATE_LIMIT":
        return FAILURE_KIND_RATE_LIMITED
    if status_code in TEMPORARY_HTTP_STATUSES:
        return FAILURE_KIND_TEMPORARY_API_ERROR
    if str(fields.get("status", "")).upper() == "INVALID_JSON":
        return FAILURE_KIND_TEMPORARY_API_ERROR
    return None


def sleep_before_retry_pass(config: dict[str, Any]) -> None:
    provider_cfg = get_provider_config(config)
    try:
        seconds = int(provider_cfg.get("retry_cooldown_seconds", 5))
    except (TypeError, ValueError):
        seconds = 30
    print(f"company_gpt_image_edit retry pass: sleeping {seconds}s before retry")
    time.sleep(seconds)


def print_startup(config: dict[str, Any]) -> None:
    provider_cfg = get_provider_config(config)
    print(f"gpt-image edit endpoint: {resolve_edits_url(config)}")
    print(f"gpt-image edit model: {resolve_model(config)}")
    print(f"gpt-image edit size: {provider_cfg.get('size', DEFAULT_SIZE)}")
    print(f"gpt-image edit quality: {provider_cfg.get('quality', DEFAULT_QUALITY)}")
    print(
        "gpt-image edit input_fidelity: "
        f"{provider_cfg.get('input_fidelity', DEFAULT_INPUT_FIDELITY)}"
    )


def print_request_debug(
    *,
    edits_url: str,
    model: str,
    payload: dict[str, Any],
    container_attached: bool,
    dish_attached: bool,
) -> None:
    print(f"provider: {PROVIDER_NAME}")
    print(f"endpoint: {edits_url}")
    print(f"model: {model}")
    print(f"container reference attached: {container_attached}")
    print(f"dish reference attached: {dish_attached}")
    print(f"image count: {len(payload.get('image', []))}")
    print(f"stream: n/a")
    print(f"size: {payload.get('size')}")
    print(f"quality: {payload.get('quality')}")
    print(f"input_fidelity: {payload.get('input_fidelity')}")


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
    dish_reference_bytes: bytes | None = None,
    dish_reference_mime: str | None = None,
) -> GenerateImageResult:
    _ = (prompt, container_reference_url, reference_image_url, reference_path)
    provider_cfg = get_provider_config(config)
    model = resolve_model(config)
    edits_url = resolve_edits_url(config)
    api_key_env = str(provider_cfg.get("api_key_env", "COMPANY_AI_API_KEY")).strip()
    timeout_seconds = resolve_timeout_seconds(config)
    extra_meta = {
        "provider": PROVIDER_NAME,
        "model": model,
        "endpoint": edits_url,
        "api_method": "images.edits",
    }

    if not container_path.exists():
        return failure_result(
            f"Container asset not found: {container_path}",
            provider=PROVIDER_NAME,
            model=model,
            extra_meta=extra_meta,
        )

    if not dish_reference_bytes or not dish_reference_mime:
        return failure_result(
            "reference_url_missing",
            provider=PROVIDER_NAME,
            model=model,
            extra_meta={
                **extra_meta,
                "fail_reason": "reference_url_missing",
            },
        )

    dish_data_url = encode_image_bytes_for_data_url(
        dish_reference_bytes,
        dish_reference_mime,
    )
    container_data_url = encode_image_file_for_data_url(container_path)
    final_prompt = build_edit_prompt(
        dish_name=dish_name or "dish",
        container_type=container_type,
        dish_visual_desc=dish_visual_desc,
        is_retry=is_retry,
    )
    payload = build_request_payload(
        config,
        prompt=final_prompt,
        image_data_urls=[container_data_url, dish_data_url],
        model=model,
    )

    try:
        api_key = read_env_value(api_key_env)
        print_request_debug(
            edits_url=edits_url,
            model=model,
            payload=payload,
            container_attached=True,
            dish_attached=True,
        )
        response = requests.post(
            edits_url,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            timeout=timeout_seconds,
        )
        response_payload, invalid_json = parse_response_payload(response)
        print(f"gpt-image edit response summary: {safe_response_summary(response.status_code, response_payload)}")

        failure_kind = classify_http_failure(response.status_code, response_payload)
        if invalid_json and response.status_code >= 500:
            failure_kind = FAILURE_KIND_TEMPORARY_API_ERROR

        if failure_kind:
            print("gpt-image edit response image: NOT FOUND")
            prefix = failure_kind
            if invalid_json:
                prefix = f"{failure_kind}: INVALID_JSON"
            return failure_result(
                (
                    f"{prefix}: HTTP {response.status_code}: "
                    f"{safe_response_summary(response.status_code, response_payload)}"
                ),
                provider=PROVIDER_NAME,
                model=model,
                extra_meta={**extra_meta, "failure_kind": failure_kind},
            )

        if response.status_code >= 400:
            print("gpt-image edit response image: NOT FOUND")
            return failure_result(
                (
                    f"HTTP {response.status_code}: "
                    f"{safe_response_summary(response.status_code, response_payload)}"
                ),
                provider=PROVIDER_NAME,
                model=model,
                extra_meta=extra_meta,
            )

        try:
            image_bytes = extract_image_bytes_from_payload(response_payload)
        except ValueError as exc:
            print("gpt-image edit response image: NOT FOUND")
            return failure_result(
                str(exc),
                provider=PROVIDER_NAME,
                model=model,
                extra_meta={
                    **extra_meta,
                    "failure_kind": FAILURE_KIND_IMAGE_NOT_FOUND,
                },
            )

        # Normalize to PNG bytes for downstream pipeline.
        with Image.open(BytesIO(image_bytes)) as image:
            buffer = BytesIO()
            image.convert("RGB").save(buffer, format="PNG")
            image_bytes = buffer.getvalue()

        print("gpt-image edit response image: FOUND")
        return success_result(
            image_bytes,
            provider=PROVIDER_NAME,
            model=model,
            extra_meta=extra_meta,
        )
    except requests.RequestException as exc:
        print("gpt-image edit response image: NOT FOUND")
        print(
            "gpt-image edit response summary: "
            f"status_code=, status=REQUEST_EXCEPTION, message={exc}"
        )
        return failure_result(
            f"temporary_api_error: {exc}",
            provider=PROVIDER_NAME,
            model=model,
            extra_meta={
                **extra_meta,
                "failure_kind": FAILURE_KIND_TEMPORARY_API_ERROR,
            },
        )
    except Exception as exc:  # noqa: BLE001
        print("gpt-image edit response image: NOT FOUND")
        return failure_result(
            str(exc),
            provider=PROVIDER_NAME,
            model=model,
            extra_meta=extra_meta,
        )
