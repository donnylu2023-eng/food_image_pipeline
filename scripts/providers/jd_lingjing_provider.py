"""JD Cloud Lingjing image generation provider (Doubao + Kling-V3 + Kling-V2 img2img)."""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

import requests
from dotenv import load_dotenv

from providers.base import GenerateImageResult, failure_result, success_result

SUBMIT_URL = "https://model.jdcloud.com/joycreator/openApi/submitTask"
QUERY_URL = "https://model.jdcloud.com/joycreator/openApi/queryTasKResult"
TASK_DONE_STATUS = 4

MODEL_FAMILY_DOUBAO = "doubao"
MODEL_FAMILY_KLING_V3 = "kling_v3"
MODEL_FAMILY_KLING_V2_IMG2IMG = "kling_v2_img2img"


def get_jd_lingjing_api_key() -> str:
    project_root = Path(__file__).resolve().parents[2]
    load_dotenv(project_root / ".env")
    return os.getenv("JD_LINGJING_API_KEY", "").strip()


def get_jd_lingjing_config(config: dict[str, Any]) -> dict[str, Any]:
    providers = config.get("providers", {})
    jd_cfg = providers.get("jd_lingjing", {})
    if isinstance(jd_cfg, dict):
        return jd_cfg
    return {}


def resolve_model_family(config: dict[str, Any]) -> str:
    jd_cfg = get_jd_lingjing_config(config)
    family = str(jd_cfg.get("model_family", MODEL_FAMILY_DOUBAO)).strip().lower()
    if family in {MODEL_FAMILY_KLING_V2_IMG2IMG, "kling_v2", "kling-v2-img2img"}:
        return MODEL_FAMILY_KLING_V2_IMG2IMG
    if family in {MODEL_FAMILY_KLING_V3, "kling-v3", "kling"}:
        return MODEL_FAMILY_KLING_V3
    return MODEL_FAMILY_DOUBAO


def resolve_jd_lingjing_model(config: dict[str, Any]) -> str:
    jd_cfg = get_jd_lingjing_config(config)
    model_family = resolve_model_family(config)
    if model_family == MODEL_FAMILY_KLING_V2_IMG2IMG:
        if jd_cfg.get("model_name"):
            return str(jd_cfg["model_name"]).strip()
        if jd_cfg.get("model"):
            return str(jd_cfg["model"]).strip()
        return "kling-v2"
    if jd_cfg.get("model"):
        return str(jd_cfg["model"]).strip()
    if model_family == MODEL_FAMILY_KLING_V3:
        return "Kling-V3"
    return "Doubao-Seedream-5.0-lite"


def resolve_api_id(jd_cfg: dict[str, Any], model_family: str) -> str:
    if jd_cfg.get("api_id"):
        return str(jd_cfg["api_id"]).strip()
    if model_family == MODEL_FAMILY_KLING_V2_IMG2IMG:
        return "554"
    if model_family == MODEL_FAMILY_KLING_V3:
        return "567"
    return "707"


def resolve_doubao_image_size(jd_cfg: dict[str, Any]) -> str:
    if jd_cfg.get("size"):
        return str(jd_cfg["size"]).strip()

    width = jd_cfg.get("width")
    height = jd_cfg.get("height")
    if width and height:
        return f"{int(width)}x{int(height)}"

    return "2048x2048"


KLING_V3_API_ID = "567"
KLING_V3_MODEL = "Kling-V3"
KLING_V3_RESOLUTION = "2k"


def resolve_kling_v3_resolution(jd_cfg: dict[str, Any]) -> str:
    """Kling-V3 docs require lowercase resolution values such as 1k / 2k."""
    raw = str(jd_cfg.get("resolution", KLING_V3_RESOLUTION)).strip().lower()
    if raw in {"1k", "2k"}:
        return raw
    return KLING_V3_RESOLUTION


KLING_V2_IMG2IMG_API_ID = "554"
KLING_V2_MODEL_NAME = "kling-v2"


def resolve_kling_v2_model_name(jd_cfg: dict[str, Any]) -> str:
    if jd_cfg.get("model_name"):
        return str(jd_cfg["model_name"]).strip()
    if jd_cfg.get("model"):
        return str(jd_cfg["model"]).strip()
    return KLING_V2_MODEL_NAME


def resolve_kling_v2_aspect_ratio(jd_cfg: dict[str, Any]) -> str:
    return str(jd_cfg.get("aspect_ratio", "1:1")).strip()


def sanitize_kling_v2_prompt(prompt: str) -> str:
    """Remove size/resolution wording that Kling-V2 rejects in prompt text."""
    text = prompt
    substitutions: list[tuple[re.Pattern[str], str]] = [
        (re.compile(r"2048\s*[×xX]\s*2048"), "正方形高清商品图"),
        (re.compile(r"输出\s*2048[^，。\n]*"), "输出正方形高清商品图"),
        (re.compile(r"务必保证\s*2048[^，。\n]*"), "务必保证正方形高清商品图"),
        (re.compile(r"正方形构图，2048[^。]*尺寸"), "正方形构图，高清商品图"),
        (re.compile(r"\b2048\b"), ""),
        (re.compile(r"输出尺寸[^。.\n]*"), ""),
        (re.compile(r"\bsize\b", re.I), ""),
        (re.compile(r"\bresolution\b", re.I), ""),
    ]
    for pattern, replacement in substitutions:
        text = pattern.sub(replacement, text)
    while "\n\n\n" in text:
        text = text.replace("\n\n\n", "\n\n")
    return text.strip()


def build_kling_v2_img2img_prompt_suffix(*, is_retry: bool = False) -> str:
    from utils import build_core_image_role_suffix

    return build_core_image_role_suffix(is_retry=is_retry)


def build_kling_v2_img2img_submit_payload(
    *,
    prompt: str,
    container_image_url: str,
    jd_cfg: dict[str, Any],
) -> dict[str, Any]:
    return {
        "apiId": str(jd_cfg.get("api_id", KLING_V2_IMG2IMG_API_ID)).strip(),
        "params": {
            "prompt": prompt,
            "model_name": resolve_kling_v2_model_name(jd_cfg),
            "taskNum": 1,
            "image": container_image_url,
            "aspect_ratio": resolve_kling_v2_aspect_ratio(jd_cfg),
        },
    }


def build_kling_v3_submit_payload(
    *,
    prompt: str,
    image_urls: list[str],
    jd_cfg: dict[str, Any],
) -> dict[str, Any]:
    """Temporary minimal text-to-image payload for Kling-V3 param debugging."""
    _ = image_urls
    return {
        "apiId": KLING_V3_API_ID,
        "params": {
            "text": prompt,
            "model": KLING_V3_MODEL,
            "resolution": resolve_kling_v3_resolution(jd_cfg),
        },
    }


def build_submit_payload(
    *,
    model_family: str,
    api_id: str,
    prompt: str,
    model: str,
    image_urls: list[str],
    jd_cfg: dict[str, Any],
    container_reference_url: str | None = None,
) -> dict[str, Any]:
    if model_family == MODEL_FAMILY_KLING_V2_IMG2IMG:
        _ = (api_id, model, image_urls)
        if not container_reference_url or not is_valid_http_url(container_reference_url):
            raise ValueError("Kling V2 img2img requires fixed container image URL")
        return build_kling_v2_img2img_submit_payload(
            prompt=prompt,
            container_image_url=container_reference_url,
            jd_cfg=jd_cfg,
        )

    if model_family == MODEL_FAMILY_KLING_V3:
        _ = api_id
        return build_kling_v3_submit_payload(
            prompt=prompt,
            image_urls=image_urls,
            jd_cfg=jd_cfg,
        )

    return {
        "apiId": api_id,
        "params": {
            "prompt": prompt,
            "model": model,
            "size": resolve_doubao_image_size(jd_cfg),
            "taskNum": 1,
            "image": image_urls,
            "type": False,
        },
    }


def print_payload_without_key(payload: dict[str, Any]) -> None:
    body = json.dumps(payload, ensure_ascii=False, indent=2)
    print(f"jd_lingjing payload_without_key:\n{body}")


def build_headers(api_key: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "x-jdcloud-request-id": str(uuid.uuid4()),
    }


def extract_inner_result(data: dict[str, Any]) -> dict[str, Any]:
    result = data.get("result") or {}
    if not isinstance(result, dict):
        return {}
    inner = result.get("result") or {}
    return inner if isinstance(inner, dict) else {}


def normalize_status(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def extract_task_results(inner: dict[str, Any]) -> list[Any]:
    task_results = inner.get("taskResults") or inner.get("taskResult") or []
    return task_results if isinstance(task_results, list) else []


def extract_image_url_from_first(first: dict[str, Any]) -> str | None:
    for key in ("url", "imageUrl", "imageURL"):
        value = first.get(key)
        if value and is_valid_http_url(str(value)):
            return str(value)
    return None


def is_valid_http_url(url: str) -> bool:
    return url.startswith("http://") or url.startswith("https://")


def build_payload_image_urls(
    *,
    container_reference_url: str | None,
    reference_image_url: str | None,
) -> list[str]:
    image_urls: list[str] = []
    if container_reference_url and is_valid_http_url(container_reference_url):
        image_urls.append(container_reference_url)
    if reference_image_url and is_valid_http_url(reference_image_url):
        image_urls.append(reference_image_url)
    return image_urls


def print_jd_lingjing_image_debug(
    *,
    model_family: str,
    container_type: str | None,
    container_reference_url: str | None,
    reference_image_url: str | None,
    image_urls: list[str],
) -> None:
    print(f"jd_lingjing model_family: {model_family}")

    if model_family == MODEL_FAMILY_KLING_V2_IMG2IMG:
        if container_reference_url and is_valid_http_url(container_reference_url):
            ctype = (container_type or "unknown").strip().lower()
            print(f"jd_lingjing image reference: fixed container SENT type={ctype}")
        else:
            print("jd_lingjing image reference: fixed container NOT SENT")
        print("jd_lingjing image parameter type: string")
        return

    if container_reference_url and is_valid_http_url(container_reference_url):
        ctype = (container_type or "unknown").strip().lower()
        print(f"jd_lingjing container reference: SENT type={ctype}")
    else:
        print("jd_lingjing container reference: NOT SENT")

    if reference_image_url and is_valid_http_url(reference_image_url):
        print("jd_lingjing dish reference: SENT")
    else:
        print("jd_lingjing dish reference: NOT SENT")

    print(f"jd_lingjing payload image count={len(image_urls)}")


def build_missing_url_error(
    *,
    task_status: Any,
    sub_status: Any,
    task_results: list[Any],
    first_result: dict[str, Any],
    query_data: dict[str, Any],
) -> str:
    first_keys = list(first_result.keys()) if first_result else []
    preview = json.dumps(query_data, ensure_ascii=False)
    if len(preview) > 500:
        preview = preview[:500] + "..."

    parts = [
        f"taskStatus={task_status}",
        f"subStatus={sub_status}",
        f"task_results_keys={first_keys}",
    ]

    for key in ("errorReason", "exactDesc", "errMsg", "error", "exactError"):
        value = first_result.get(key)
        if value:
            parts.append(f"{key}={value}")

    parts.append(f"raw_response_preview={preview}")
    return "; ".join(parts)


def extract_gen_task_id(data: dict[str, Any]) -> str | None:
    inner = extract_inner_result(data)
    gen_task_id = inner.get("genTaskId")
    if gen_task_id:
        return str(gen_task_id)
    return None


def download_image_url(image_url: str) -> bytes:
    response = requests.get(image_url, timeout=120)
    response.raise_for_status()
    return response.content


def submit_task(*, api_key: str, payload: dict[str, Any]) -> dict[str, Any]:
    response = requests.post(
        SUBMIT_URL,
        headers=build_headers(api_key),
        json=payload,
        timeout=180,
    )
    response.raise_for_status()
    return response.json()


def query_task_result(*, api_key: str, gen_task_id: str) -> dict[str, Any]:
    payload = {"genTaskId": gen_task_id}
    response = requests.post(
        QUERY_URL,
        headers=build_headers(api_key),
        json=payload,
        timeout=180,
    )
    response.raise_for_status()
    return response.json()


def generate_with_jd_lingjing(
    config: dict[str, Any],
    *,
    prompt: str,
    container_reference_url: str | None = None,
    reference_image_url: str | None = None,
    container_type: str | None = None,
    is_retry: bool = False,
) -> GenerateImageResult:
    jd_cfg = get_jd_lingjing_config(config)
    model_family = resolve_model_family(config)
    model = resolve_jd_lingjing_model(config)
    api_id = resolve_api_id(jd_cfg, model_family)
    poll_interval = float(jd_cfg.get("poll_interval_seconds", 5))
    max_poll_seconds = float(jd_cfg.get("max_poll_seconds", 180))

    api_key = get_jd_lingjing_api_key()
    if not api_key:
        return failure_result(
            "JD_LINGJING_API_KEY is missing. Please add it to .env",
            provider="jd_lingjing",
            model=model,
        )

    try:
        image_urls = build_payload_image_urls(
            container_reference_url=container_reference_url,
            reference_image_url=reference_image_url,
        )
        print_jd_lingjing_image_debug(
            model_family=model_family,
            container_type=container_type,
            container_reference_url=container_reference_url,
            reference_image_url=reference_image_url,
            image_urls=image_urls,
        )

        submit_prompt = prompt
        if model_family == MODEL_FAMILY_KLING_V2_IMG2IMG:
            if not container_reference_url or not is_valid_http_url(container_reference_url):
                return failure_result(
                    "Kling V2 img2img requires fixed container image URL (fixed_plate_url/fixed_bowl_url)",
                    provider="jd_lingjing",
                    model=model,
                    extra_meta={"model_family": model_family},
                )
            cleaned_prompt = sanitize_kling_v2_prompt(prompt)
            submit_prompt = (
                f"{cleaned_prompt}\n\n"
                f"{build_kling_v2_img2img_prompt_suffix(is_retry=is_retry)}"
            )

        submit_payload = build_submit_payload(
            model_family=model_family,
            api_id=api_id,
            prompt=submit_prompt,
            model=model,
            image_urls=image_urls,
            jd_cfg=jd_cfg,
            container_reference_url=container_reference_url,
        )
        if model_family in {MODEL_FAMILY_KLING_V3, MODEL_FAMILY_KLING_V2_IMG2IMG}:
            print_payload_without_key(submit_payload)
        submit_data = submit_task(api_key=api_key, payload=submit_payload)

        if submit_data.get("error"):
            return failure_result(
                str(submit_data["error"]),
                provider="jd_lingjing",
                model=model,
                extra_meta={"model_family": model_family},
            )

        gen_task_id = extract_gen_task_id(submit_data)
        if not gen_task_id:
            return failure_result(
                "JD Lingjing submitTask response missing genTaskId",
                provider="jd_lingjing",
                model=model,
                extra_meta={"model_family": model_family},
            )

        deadline = time.time() + max_poll_seconds
        poll_start = time.time()
        last_inner: dict[str, Any] = {}

        while time.time() < deadline:
            query_data = query_task_result(api_key=api_key, gen_task_id=gen_task_id)

            if query_data.get("error"):
                return failure_result(
                    str(query_data["error"]),
                    provider="jd_lingjing",
                    model=model,
                    extra_meta={"genTaskId": gen_task_id, "model_family": model_family},
                )

            inner = query_data.get("result", {}).get("result", {})
            if not isinstance(inner, dict):
                inner = {}
            last_inner = inner

            task_status = inner.get("taskStatus")
            task_results = extract_task_results(inner)

            first_result: dict[str, Any] = {}
            if task_results and isinstance(task_results[0], dict):
                first_result = task_results[0]

            sub_status = first_result.get("subStatus")
            image_url = extract_image_url_from_first(first_result)

            elapsed = int(time.time() - poll_start)
            print(
                f"jd_lingjing polling genTaskId {gen_task_id}: "
                f"taskStatus={task_status}, subStatus={sub_status}, elapsed={elapsed}s"
            )

            if normalize_status(task_status) == TASK_DONE_STATUS:
                if image_url:
                    print("jd_lingjing image url received, downloading image...")
                    image_bytes = download_image_url(image_url)
                    print("jd_lingjing image downloaded successfully")
                    return success_result(
                        image_bytes,
                        provider="jd_lingjing",
                        model=model,
                        extra_meta={
                            "genTaskId": gen_task_id,
                            "imageURL": image_url,
                            "model_family": model_family,
                        },
                    )

                return failure_result(
                    build_missing_url_error(
                        task_status=task_status,
                        sub_status=sub_status,
                        task_results=task_results,
                        first_result=first_result,
                        query_data=query_data,
                    ),
                    provider="jd_lingjing",
                    model=model,
                    extra_meta={"genTaskId": gen_task_id, "model_family": model_family},
                )

            if inner.get("success") is False or inner.get("error"):
                error_message = (
                    inner.get("exactError")
                    or inner.get("error")
                    or "JD Lingjing task failed"
                )
                return failure_result(
                    str(error_message),
                    provider="jd_lingjing",
                    model=model,
                    extra_meta={"genTaskId": gen_task_id, "model_family": model_family},
                )

            time.sleep(poll_interval)

        print(
            f"jd_lingjing task timed out after {int(max_poll_seconds)}s "
            f"(genTaskId={gen_task_id}), marking failed and continuing"
        )
        return failure_result(
            (
                f"JD Lingjing task timed out after {int(max_poll_seconds)}s "
                f"(genTaskId={gen_task_id}, taskStatus={last_inner.get('taskStatus')})"
            ),
            provider="jd_lingjing",
            model=model,
            extra_meta={"genTaskId": gen_task_id, "model_family": model_family},
        )
    except Exception as exc:  # noqa: BLE001
        return failure_result(
            str(exc),
            provider="jd_lingjing",
            model=model,
            extra_meta={"model_family": model_family},
        )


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
) -> GenerateImageResult:
    _ = (reference_path, container_path)
    return generate_with_jd_lingjing(
        config,
        prompt=prompt,
        container_reference_url=container_reference_url,
        reference_image_url=reference_image_url,
        container_type=container_type,
        is_retry=is_retry,
    )
