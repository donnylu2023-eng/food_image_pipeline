"""Company internal Gemini Flash multimodal image generation provider."""

from __future__ import annotations

import base64
import os
import threading
import time
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from providers.base import GenerateImageResult, failure_result, success_result
from utils import ROOT

PROVIDER_NAME = "company_gemini"
FAILURE_KIND_RATE_LIMITED = "rate_limited"
FAILURE_KIND_TEMPORARY_API_ERROR = "temporary_api_error"
FAILURE_KIND_IMAGE_NOT_FOUND = "IMAGE_NOT_FOUND"
DEFAULT_MODEL = "Gemini-2.5-flash-image-preview"
DEFAULT_ENDPOINT = "/images/gemini_flash/generations"
DEFAULT_COOLDOWN_SECONDS = 30
DEFAULT_RETRY_COOLDOWN_SECONDS = 5
MAX_PROMPT_CHARS = 2000
RESPONSE_TEXT_PREVIEW_CHARS = 300
TEMPORARY_HTTP_STATUSES = {502, 503, 504}

_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_UNTIL = 0.0


def get_company_gemini_config(config: dict[str, Any]) -> dict[str, Any]:
    providers = config.get("providers", {})
    provider_cfg = providers.get(PROVIDER_NAME, {})
    return provider_cfg if isinstance(provider_cfg, dict) else {}


def resolve_cooldown_seconds(config: dict[str, Any], key: str, default: int) -> int:
    provider_cfg = get_company_gemini_config(config)
    raw_value = provider_cfg.get(key, default)
    try:
        seconds = int(raw_value)
    except (TypeError, ValueError):
        seconds = default
    return max(seconds, default)


def get_rate_limit_cooldown_seconds(config: dict[str, Any]) -> int:
    return resolve_cooldown_seconds(
        config,
        "rate_limit_cooldown_seconds",
        DEFAULT_COOLDOWN_SECONDS,
    )


def get_retry_cooldown_seconds(config: dict[str, Any]) -> int:
    return resolve_cooldown_seconds(
        config,
        "retry_cooldown_seconds",
        DEFAULT_RETRY_COOLDOWN_SECONDS,
    )


def mark_gemini_request_cooldown(config: dict[str, Any]) -> None:
    global _RATE_LIMIT_UNTIL
    cooldown = get_rate_limit_cooldown_seconds(config)
    with _RATE_LIMIT_LOCK:
        _RATE_LIMIT_UNTIL = max(_RATE_LIMIT_UNTIL, time.monotonic() + cooldown)


def wait_for_gemini_request_slot(config: dict[str, Any]) -> None:
    with _RATE_LIMIT_LOCK:
        wait_until = _RATE_LIMIT_UNTIL
    remaining = wait_until - time.monotonic()
    if remaining > 0:
        print(
            f"Gemini API cooldown: sleeping {remaining:.0f}s before next request"
        )
        time.sleep(remaining)


def sleep_before_retry_pass(config: dict[str, Any]) -> None:
    cooldown = get_retry_cooldown_seconds(config)
    print(f"company_gemini retry pass: sleeping {cooldown}s before retry")
    time.sleep(cooldown)


def is_rate_limited_failure_kind(failure_kind: str | None) -> bool:
    return failure_kind == FAILURE_KIND_RATE_LIMITED


def is_temporary_api_error_failure_kind(failure_kind: str | None) -> bool:
    return failure_kind == FAILURE_KIND_TEMPORARY_API_ERROR


def is_deferred_retry_failure_kind(failure_kind: str | None) -> bool:
    return failure_kind in {
        FAILURE_KIND_TEMPORARY_API_ERROR,
        FAILURE_KIND_RATE_LIMITED,
    }


def is_temporary_http_status(status_code: int) -> bool:
    return status_code in TEMPORARY_HTTP_STATUSES


def read_env_value(env_var_name: str) -> str:
    load_dotenv(ROOT / ".env")
    value = os.getenv(env_var_name, "").strip()
    if not value:
        raise RuntimeError(
            f"{env_var_name} is missing. Set it in .env or the environment."
        )
    return value


def resolve_company_gemini_model(config: dict[str, Any]) -> str:
    provider_cfg = get_company_gemini_config(config)
    config_model = str(provider_cfg.get("model", "")).strip()
    if config_model:
        return config_model

    load_dotenv(ROOT / ".env")
    env_model = os.getenv("COMPANY_AI_MODEL", "").strip()
    if env_model:
        return env_model

    return DEFAULT_MODEL


def resolve_company_gemini_endpoint(config: dict[str, Any]) -> str:
    provider_cfg = get_company_gemini_config(config)
    endpoint = str(provider_cfg.get("endpoint", DEFAULT_ENDPOINT)).strip()
    if not endpoint.startswith("/"):
        endpoint = f"/{endpoint}"
    return endpoint


def resolve_request_url(config: dict[str, Any]) -> str:
    provider_cfg = get_company_gemini_config(config)
    base_url_env = str(provider_cfg.get("base_url_env", "COMPANY_AI_BASE_URL")).strip()
    api_key_env = str(provider_cfg.get("api_key_env", "COMPANY_AI_API_KEY")).strip()
    _ = read_env_value(api_key_env)
    base_url = read_env_value(base_url_env).rstrip("/")
    return f"{base_url}{resolve_company_gemini_endpoint(config)}"


def is_gemini_3_pro_image_model(model: str) -> bool:
    normalized = model.lower().replace("_", "-").replace(" ", "-")
    return "3" in normalized and "pro" in normalized and "image" in normalized


def guess_mime_type_from_path(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".png":
        return "image/png"
    if suffix in {".jpg", ".jpeg"}:
        return "image/jpeg"
    if suffix == ".webp":
        return "image/webp"
    return "image/jpeg"


def load_image_bytes_from_local(path: Path) -> tuple[bytes, str]:
    image_bytes = path.read_bytes()
    return image_bytes, guess_mime_type_from_path(path)


def build_inline_data_part(image_bytes: bytes, mime_type: str) -> dict[str, Any]:
    return {
        "inline_data": {
            "mime_type": mime_type,
            "data": base64.b64encode(image_bytes).decode("ascii"),
        }
    }


def load_container_inline_data(container_path: Path) -> tuple[dict[str, Any], str, int]:
    if not container_path.exists():
        raise FileNotFoundError(str(container_path))
    image_bytes, mime_type = load_image_bytes_from_local(container_path)
    return build_inline_data_part(image_bytes, mime_type), mime_type, len(image_bytes)


def truncate_prompt(text: str, max_chars: int = MAX_PROMPT_CHARS) -> str:
    cleaned = " ".join(text.split())
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 3].rstrip() + "..."


def build_plate_multimodal_prompt(
    *,
    dish_name: str,
    dish_visual_desc: str = "",
    is_retry: bool = False,
    has_dish_reference: bool = True,
) -> str:
    lines = [
        f"Generate a standard square e-commerce food product photo for: {dish_name}.",
        "Image 1 is the fixed container reference (highest priority).",
        "Container: pure neutral white matte ceramic shallow plate, matching Image 1 exactly, "
        "low profile, wide opening, gently curved interior, softly rounded thick rim, "
        "no pattern, clean minimal.",
        "Strictly follow Image 1 for container color, matte ceramic material, shape, "
        "proportion, depth, rim thickness, angle, and 45-degree perspective.",
        "Do not change the container design.",
    ]
    if has_dish_reference:
        lines.extend(
            [
                "Image 2 is the dish reference. Use it only for dish content, ingredients, "
                "color, cooked state, and plating style.",
                "Ignore container, background, angle, and props from Image 2.",
            ]
        )
    else:
        lines.append(
            "Generate realistic dish content matching the dish name and standard plating."
        )
    if dish_visual_desc:
        lines.append(f"Dish visual notes: {dish_visual_desc}.")
    lines.extend(
        [
            "Not empty plate; not overfilled; no overflow.",
            "Realistic appetizing food with natural fresh colors.",
            "Avoid dull, dry, plastic, or overly AI-looking results.",
            "Output: square product photo, pure white background (#FFFFFF), seamless uniform white, "
            "no gray gradient, no scene backdrop.",
            "No shadow, drop shadow, cast shadow, or contact shadow under the plate on the background.",
            "45-degree product photography; not top-down, not straight overhead.",
            "Container centered in frame; dish must be strictly centered in the plate (mandatory): "
            "food visual mass aligned with plate geometric center, symmetric on all sides, "
            "even rim margin, no offset to any side or rim.",
            "Keep visible plate rim margin at about 10%; food must cover about 90% of the visible plate interior.",
            "If the reference dish is sparse or low portion, automatically increase food quantity moderately "
            "for an abundant full-plate look; stay centered. Not overfilled; no overflow.",
            "Do not leave the plate looking empty or sparse.",
            "Realistic appetizing food with natural fresh colors.",
            "Avoid dull, dry, plastic, or overly AI-looking results.",
            "No text, watermark, chopsticks, spoon, tablecloth, placemat, "
            "complex background, or extra props.",
            "Negative: no beige, cream, oatmeal, ivory, yellow, or warm-tinted plate; no glossy porcelain, "
            "no wrong container style, no wrong container color, "
            "no shadow under plate, no drop shadow, no cast shadow, no contact shadow, "
            "no gray background.",
        ]
    )
    if is_retry:
        lines.append(
            "Retry: strictly fix container mismatch, centering, food amount, and dish appearance."
        )
    return truncate_prompt(" ".join(lines))


def build_bowl_multimodal_prompt(
    *,
    dish_name: str,
    dish_visual_desc: str = "",
    is_retry: bool = False,
    has_dish_reference: bool = True,
) -> str:
    lines = [
        f"Generate a standard square e-commerce food product photo for: {dish_name}.",
        "Image 1 is the fixed pure white matte ceramic bowl reference (highest priority).",
        "Container: pure neutral white matte ceramic round bowl, matching Image 1 exactly, "
        "medium depth, relatively higher side walls, smooth curved interior, "
        "softly rounded thick rim, no pattern, clean minimal.",
        "Strictly follow Image 1 for container color, matte ceramic material, shape, "
        "proportion, depth, rim thickness, angle, and 45-degree perspective.",
        "Do not change the bowl design.",
    ]
    if has_dish_reference:
        lines.extend(
            [
                "Image 2 is the dish reference. Use it only for dish content, ingredients, "
                "color, cooked state, and plating style.",
                "Ignore bowl, background, angle, and props from Image 2.",
            ]
        )
    else:
        lines.append(
            "Generate realistic dish content matching the dish name and standard plating."
        )
    if dish_visual_desc:
        lines.append(f"Dish visual notes: {dish_visual_desc}.")
    lines.extend(
        [
            "Not empty bowl; not overfilled; no overflow.",
            "Realistic appetizing food with natural fresh colors.",
            "Avoid dull, dry, plastic, or overly AI-looking results.",
            "Output: square product photo, pure white background (#FFFFFF), seamless uniform white, "
            "no gray gradient, no scene backdrop.",
            "No shadow, drop shadow, cast shadow, or contact shadow under the bowl on the background.",
            "45-degree product photography; not top-down, not straight overhead.",
            "Bowl centered in frame; dish must be strictly centered in the bowl (mandatory): "
            "food visual mass aligned with bowl geometric center, symmetric on all sides, "
            "even rim margin, no offset to any side or rim.",
            "Food must cover 80-85% of the visible bowl interior area, with an abundant full-bowl appearance.",
            "Do not leave the bowl looking empty or sparse; keep only a narrow, even visible rim. Not overfilled; no overflow.",
            "Realistic appetizing food with natural fresh colors.",
            "Avoid dull, dry, plastic, or overly AI-looking results.",
            "No text, watermark, chopsticks, spoon, tablecloth, placemat, "
            "complex background, or extra props.",
            "Negative: no beige, cream, oatmeal, ivory, yellow, or warm-tinted bowl; no glossy porcelain, "
            "no wrong container style, no wrong container color, "
            "no shadow under bowl, no drop shadow, no cast shadow, no contact shadow, "
            "no gray background.",
        ]
    )
    if is_retry:
        lines.append(
            "Retry: strictly fix bowl mismatch, centering, food amount, and dish appearance."
        )
    return truncate_prompt(" ".join(lines))


def build_gemini_multimodal_prompt(
    *,
    dish_name: str,
    container_type: str | None,
    dish_visual_desc: str = "",
    is_retry: bool = False,
    has_dish_reference: bool = True,
) -> str:
    ctype = (container_type or "plate").strip().lower()
    if ctype == "bowl":
        return build_bowl_multimodal_prompt(
            dish_name=dish_name,
            dish_visual_desc=dish_visual_desc,
            is_retry=is_retry,
            has_dish_reference=has_dish_reference,
        )
    return build_plate_multimodal_prompt(
        dish_name=dish_name,
        dish_visual_desc=dish_visual_desc,
        is_retry=is_retry,
        has_dish_reference=has_dish_reference,
    )


def build_multimodal_contents(
    *,
    container_inline: dict[str, Any],
    dish_inline: dict[str, Any] | None,
    prompt_text: str,
) -> dict[str, Any]:
    parts: list[dict[str, Any]] = [container_inline]
    if dish_inline:
        parts.append(dish_inline)
    parts.append({"text": prompt_text})
    return {"role": "USER", "parts": parts}


def build_generation_config(config: dict[str, Any], model: str) -> dict[str, Any]:
    provider_cfg = get_company_gemini_config(config)
    aspect_ratio = str(provider_cfg.get("aspect_ratio", "1:1")).strip() or "1:1"
    generation_config: dict[str, Any] = {
        "response_modalities": ["TEXT", "IMAGE"],
        "image_config": {
            "aspect_ratio": aspect_ratio,
        },
    }
    if is_gemini_3_pro_image_model(model):
        generation_config["image_config"]["image_size"] = str(
            provider_cfg.get("image_size", "4K")
        ).strip() or "4K"
        generation_config["image_config"]["image_output_options"] = {
            "mime_type": str(provider_cfg.get("mime_type", "image/png")).strip()
            or "image/png",
        }
        generation_config["person_generation"] = str(
            provider_cfg.get("person_generation", "ALLOW_ALL")
        ).strip() or "ALLOW_ALL"
    return generation_config


def build_safety_settings(config: dict[str, Any]) -> dict[str, Any]:
    provider_cfg = get_company_gemini_config(config)
    configured = provider_cfg.get("safety_settings")
    if isinstance(configured, dict) and configured:
        return configured
    return {
        "method": "PROBABILITY",
        "category": "HARM_CATEGORY_DANGEROUS_CONTENT",
        "threshold": "BLOCK_MEDIUM_AND_ABOVE",
    }


def build_request_payload(
    config: dict[str, Any],
    *,
    contents: dict[str, Any],
    model: str,
) -> dict[str, Any]:
    provider_cfg = get_company_gemini_config(config)
    stream = bool(provider_cfg.get("stream", False))
    return {
        "model": model,
        "contents": contents,
        "generation_config": build_generation_config(config, model),
        "safety_settings": build_safety_settings(config),
        "stream": stream,
    }


def print_payload_structure_summary(
    payload: dict[str, Any],
    *,
    container_type: str,
    dish_sent: bool,
) -> None:
    contents = payload.get("contents", {})
    parts = contents.get("parts", [])
    print(f"Gemini contents parts count: {len(parts)}")
    print("Gemini container input mode: inline_data")
    print(f"Gemini container reference: SENT type={container_type}")
    print(f"Gemini dish reference: {'SENT' if dish_sent else 'NOT SENT'}")
    print(f"payload model: {payload.get('model')}")
    print(f"contents role: {contents.get('role')}")
    print(f"parts count: {len(parts)}")
    for index, part in enumerate(parts, start=1):
        if isinstance(part, dict) and ("inline_data" in part or "inlineData" in part):
            inline = part.get("inline_data") or part.get("inlineData") or {}
            mime_type = inline.get("mime_type") or inline.get("mimeType") or ""
            data_len = len(str(inline.get("data", "")))
            print(
                f"part {index} type=inline_data mime={mime_type} "
                f"base64_chars={data_len}"
            )
        elif isinstance(part, dict) and "text" in part:
            print(f"part {index} type=text")
        else:
            print(f"part {index} type=other")
    generation_config = payload.get("generation_config", {})
    print(f"generation_config: {list(generation_config.keys())}")
    print(f"stream: {payload.get('stream')}")


def get_inline_data(part: dict[str, Any]) -> dict[str, Any] | None:
    inline = part.get("inlineData") or part.get("inline_data")
    if isinstance(inline, dict) and inline.get("data"):
        return inline
    return None


def candidate_count(payload: dict[str, Any]) -> int:
    candidates = payload.get("candidates")
    if isinstance(candidates, list):
        return len(candidates)
    return 0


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


def compact_failure_summary(payload: dict[str, Any]) -> str:
    fields = extract_api_error_fields(payload)
    return (
        f"code={fields.get('code')}, "
        f"status={fields.get('status')}, "
        f"message={fields.get('message')}, "
        f"candidate_count={candidate_count(payload)}"
    )


def safe_http_error_summary(status_code: int, payload: dict[str, Any]) -> str:
    fields = extract_api_error_fields(payload)
    top_level_keys = list(payload.keys())[:20]
    error_value = payload.get("error")
    if isinstance(error_value, dict):
        error_repr = {
            "code": fields.get("code"),
            "status": fields.get("status"),
            "message": fields.get("message"),
            "cause": fields.get("cause"),
        }
    else:
        error_repr = error_value
    return (
        f"status_code={status_code}, "
        f"top_level_keys={top_level_keys}, "
        f"error={error_repr}, "
        f"candidate_count={candidate_count(payload)}"
    )


def print_response_text_preview(response_text: str) -> None:
    preview = (response_text or "")[:RESPONSE_TEXT_PREVIEW_CHARS]
    if preview:
        print(f"Gemini response text preview: {preview}")


def parse_response_payload(response: requests.Response) -> tuple[dict[str, Any], bool]:
    raw_text = response.text or ""
    try:
        parsed = response.json()
    except ValueError:
        print_response_text_preview(raw_text)
        return (
            {
                "code": response.status_code,
                "status": "INVALID_JSON",
                "message": "Response body is not valid JSON",
                "candidate_count": 0,
            },
            True,
        )

    if isinstance(parsed, dict):
        return parsed, False

    return (
        {
            "code": response.status_code,
            "status": "INVALID_PAYLOAD",
            "message": str(type(parsed)),
            "candidate_count": 0,
        },
        False,
    )


def print_gemini_not_found_summary(
    payload: dict[str, Any],
    *,
    status_code: int | None = None,
) -> None:
    print("Gemini response image: NOT FOUND")
    if status_code is not None and status_code >= 400:
        print(f"Gemini response summary: {safe_http_error_summary(status_code, payload)}")
    else:
        print(f"Gemini response summary: {compact_failure_summary(payload)}")


def is_rate_limit_response(status_code: int, payload: dict[str, Any]) -> bool:
    if status_code == 429:
        return True
    fields = extract_api_error_fields(payload)
    code = fields.get("code")
    if code == 429 or str(code) == "429":
        return True
    status = str(fields.get("status", "")).upper()
    if status == "RATE_LIMIT":
        return True
    message = str(fields.get("message", ""))
    lowered = message.lower()
    if "访问限制" in message or "rate limit" in lowered or "rate_limit" in lowered:
        return True
    cause = fields.get("cause")
    if isinstance(cause, str) and "limit" in cause.lower():
        return True
    return False


def extract_image_bytes_from_response(payload: dict[str, Any]) -> bytes:
    candidates = payload.get("candidates") or []
    for candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        content = candidate.get("content") or {}
        if not isinstance(content, dict):
            continue
        parts = content.get("parts") or []
        for part in parts:
            if not isinstance(part, dict):
                continue
            inline = get_inline_data(part)
            if inline:
                return base64.b64decode(str(inline["data"]))
    raise ValueError("No inline image data found in Gemini response")


def build_failure_extra_meta(endpoint: str) -> dict[str, str]:
    return {
        "endpoint": endpoint,
        "api_method": "gemini_flash.generations",
    }


def print_company_gemini_startup(config: dict[str, Any]) -> None:
    model = resolve_company_gemini_model(config)
    endpoint = resolve_company_gemini_endpoint(config)
    print(f"Gemini model: {model}")
    print(f"Gemini endpoint: {endpoint}")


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
    _ = (container_reference_url, reference_image_url, prompt, reference_path, dish_id)
    provider_cfg = get_company_gemini_config(config)
    model = resolve_company_gemini_model(config)
    endpoint = resolve_company_gemini_endpoint(config)
    api_key_env = str(provider_cfg.get("api_key_env", "COMPANY_AI_API_KEY")).strip()
    extra_meta = build_failure_extra_meta(endpoint)
    ctype = (container_type or "").strip().lower()

    try:
        container_inline, container_mime, container_bytes = load_container_inline_data(
            container_path
        )
    except FileNotFoundError:
        return failure_result(
            (
                f"Container asset not found: {container_path}. "
                "Please prepare assets/fixed_plate.png and assets/fixed_bowl.png."
            ),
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

    print("Gemini dish input mode: inline_data")
    print(f"Gemini container path: {container_path}")
    print(f"Gemini container mime: {container_mime}")
    print(f"Gemini container bytes: {container_bytes}")

    dish_inline = build_inline_data_part(dish_reference_bytes, dish_reference_mime)
    prompt_text = build_gemini_multimodal_prompt(
        dish_name=dish_name or "dish",
        container_type=ctype,
        dish_visual_desc=dish_visual_desc,
        is_retry=is_retry,
        has_dish_reference=True,
    )
    contents = build_multimodal_contents(
        container_inline=container_inline,
        dish_inline=dish_inline,
        prompt_text=prompt_text,
    )

    try:
        wait_for_gemini_request_slot(config)
        api_key = read_env_value(api_key_env)
        request_url = resolve_request_url(config)
        payload = build_request_payload(config, contents=contents, model=model)
        print_payload_structure_summary(
            payload,
            container_type=ctype or "plate",
            dish_sent=True,
        )
        response = requests.post(
            request_url,
            json=payload,
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {api_key}",
            },
            timeout=180,
        )
        response_payload, invalid_json = parse_response_payload(response)

        if is_rate_limit_response(response.status_code, response_payload):
            mark_gemini_request_cooldown(config)
            print_gemini_not_found_summary(
                response_payload,
                status_code=response.status_code,
            )
            error_prefix = "RATE_LIMIT"
            if invalid_json:
                error_prefix = "RATE_LIMIT: INVALID_JSON"
            return failure_result(
                (
                    f"{error_prefix}: Gemini API HTTP {response.status_code}: "
                    f"{compact_failure_summary(response_payload)}"
                ),
                provider=PROVIDER_NAME,
                model=model,
                extra_meta={
                    **extra_meta,
                    "failure_kind": FAILURE_KIND_RATE_LIMITED,
                },
            )

        if is_temporary_http_status(response.status_code) or (
            invalid_json and is_temporary_http_status(response.status_code)
        ):
            mark_gemini_request_cooldown(config)
            print_gemini_not_found_summary(
                response_payload,
                status_code=response.status_code,
            )
            error_prefix = "temporary_api_error"
            if invalid_json:
                error_prefix = "temporary_api_error: INVALID_JSON"
            return failure_result(
                (
                    f"{error_prefix}: Gemini API HTTP {response.status_code}: "
                    f"{compact_failure_summary(response_payload)}"
                ),
                provider=PROVIDER_NAME,
                model=model,
                extra_meta={
                    **extra_meta,
                    "failure_kind": FAILURE_KIND_TEMPORARY_API_ERROR,
                },
            )

        if response.status_code >= 400:
            print_gemini_not_found_summary(
                response_payload,
                status_code=response.status_code,
            )
            return failure_result(
                (
                    f"Gemini API HTTP {response.status_code}: "
                    f"{compact_failure_summary(response_payload)}"
                ),
                provider=PROVIDER_NAME,
                model=model,
                extra_meta=extra_meta,
            )

        if candidate_count(response_payload) == 0:
            print_gemini_not_found_summary(response_payload)
            return failure_result(
                f"IMAGE_NOT_FOUND: No candidates in Gemini response: "
                f"{compact_failure_summary(response_payload)}",
                provider=PROVIDER_NAME,
                model=model,
                extra_meta={
                    **extra_meta,
                    "failure_kind": FAILURE_KIND_IMAGE_NOT_FOUND,
                },
            )

        try:
            image_bytes = extract_image_bytes_from_response(response_payload)
        except ValueError:
            print_gemini_not_found_summary(response_payload)
            return failure_result(
                f"IMAGE_NOT_FOUND: No inline image data: "
                f"{compact_failure_summary(response_payload)}",
                provider=PROVIDER_NAME,
                model=model,
                extra_meta={
                    **extra_meta,
                    "failure_kind": FAILURE_KIND_IMAGE_NOT_FOUND,
                },
            )

        print("Gemini response image: FOUND")
        mime_type = None
        for candidate in response_payload.get("candidates") or []:
            content = candidate.get("content") or {}
            for part in content.get("parts") or []:
                inline = get_inline_data(part)
                if inline:
                    mime_type = inline.get("mimeType") or inline.get("mime_type")
                    break
            if mime_type:
                break

        success_meta = dict(extra_meta)
        if mime_type:
            success_meta["mime_type"] = mime_type
        return success_result(
            image_bytes,
            provider=PROVIDER_NAME,
            model=model,
            extra_meta=success_meta,
        )
    except requests.RequestException as exc:
        mark_gemini_request_cooldown(config)
        print("Gemini response image: NOT FOUND")
        print(
            "Gemini response summary: "
            f"status_code=, status=REQUEST_EXCEPTION, message={exc}, candidate_count=0"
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
        print("Gemini response image: NOT FOUND")
        print(
            "Gemini response summary: "
            f"status_code=, status=EXCEPTION, message={exc}, candidate_count=0"
        )
        return failure_result(
            str(exc),
            provider=PROVIDER_NAME,
            model=model,
            extra_meta=extra_meta,
        )
