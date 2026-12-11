"""Shared helpers for the food image pipeline."""

from __future__ import annotations

import base64
import csv
import json
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from io import BytesIO
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import pandas as pd
import requests
import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
CONFIG_ENV = "FOOD_PIPELINE_CONFIG"
REQUIRED_COLUMNS = ("dish_id", "dish_name", "container_type")
VALID_CONTAINERS = {"plate", "bowl"}
URL_REFERENCE_PROVIDERS = frozenset(
    {"company_gemini", "company_gpt_image_edit", "jd_lingjing"}
)
REFERENCE_DOWNLOAD_USER_AGENT = "food_image_pipeline/1.0"


def load_config() -> dict[str, Any]:
    config_path = Path(os.getenv(CONFIG_ENV, "").strip() or ROOT / "config.yaml")
    with open(config_path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def resolve_path(relative: str) -> Path:
    return ROOT / relative


def get_api_key() -> str:
    load_dotenv(ROOT / ".env")
    api_key = os.getenv("OPENAI_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError(
            "OPENAI_API_KEY is missing. Set it in .env or the environment."
        )
    return api_key


def utc_now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def format_dish_id(value: Any) -> str:
    if pd.isna(value):
        raise ValueError("dish_id cannot be empty")
    if isinstance(value, str):
        text = value.strip()
        if text.isdigit():
            return f"{int(text):04d}"
        return text
    return f"{int(value):04d}"


def resolve_local_image_path(path_value: str) -> Path | None:
    text = str(path_value or "").strip()
    if not text or text.startswith("http://") or text.startswith("https://"):
        return None
    candidate = Path(text)
    if not candidate.is_absolute():
        candidate = ROOT / candidate
    if candidate.exists() and candidate.is_file():
        return candidate
    return None


def load_dishes(
    config: dict[str, Any],
    *,
    excel_path: str | Path | None = None,
) -> pd.DataFrame:
    if excel_path is not None:
        path = Path(excel_path)
        excel_path = path if path.is_absolute() else resolve_path(str(excel_path))
    else:
        excel_path = resolve_path(config["paths"]["excel"])
    df = pd.read_excel(excel_path)
    missing = [col for col in REQUIRED_COLUMNS if col not in df.columns]
    if missing:
        raise ValueError(f"dishes.xlsx missing columns: {', '.join(missing)}")
    if df.empty:
        raise ValueError("dishes.xlsx is empty")

    records: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        dish_id = format_dish_id(row["dish_id"])
        dish_name = str(row["dish_name"]).strip()
        container_type = str(row["container_type"]).strip().lower()
        if not dish_name:
            raise ValueError(f"dish {dish_id}: dish_name is empty")
        if container_type not in VALID_CONTAINERS:
            raise ValueError(
                f"dish {dish_id}: invalid container_type '{container_type}'"
            )
        reference_url = ""
        if "reference_url" in df.columns:
            raw_url = row["reference_url"]
            if not pd.isna(raw_url):
                reference_url = str(raw_url).strip()

        dish_visual_desc = ""
        if "dish_visual_desc" in df.columns:
            raw_desc = row["dish_visual_desc"]
            if not pd.isna(raw_desc):
                dish_visual_desc = str(raw_desc).strip()

        records.append(
            {
                "dish_id": dish_id,
                "dish_name": dish_name,
                "container_type": container_type,
                "reference_url": reference_url,
                "dish_visual_desc": dish_visual_desc,
            }
        )
    return pd.DataFrame(records)


@dataclass
class DishReferenceImageResult:
    source: str
    source_value: str
    mime_type: str
    image_bytes: bytes

    @property
    def byte_size(self) -> int:
        return len(self.image_bytes)


REFERENCE_URL_MISSING = "reference_url_missing"
REFERENCE_URL_DOWNLOAD_FAILED = "reference_url_download_failed"
NON_RETRY_REFERENCE_FAIL_REASONS = frozenset(
    {REFERENCE_URL_MISSING, REFERENCE_URL_DOWNLOAD_FAILED}
)


class ReferenceUrlMissingError(Exception):
    fail_reason = REFERENCE_URL_MISSING

    def __init__(self, message: str = REFERENCE_URL_MISSING) -> None:
        super().__init__(message)
        self.message = message


class ReferenceUrlDownloadFailedError(Exception):
    fail_reason = REFERENCE_URL_DOWNLOAD_FAILED

    def __init__(self, message: str = REFERENCE_URL_DOWNLOAD_FAILED) -> None:
        super().__init__(message)
        self.message = message


def get_reference_image_config(config: dict[str, Any]) -> dict[str, Any]:
    ref_cfg = config.get("reference_image", {})
    return ref_cfg if isinstance(ref_cfg, dict) else {}


def reference_download_timeout(config: dict[str, Any]) -> int:
    ref_cfg = get_reference_image_config(config)
    try:
        return max(int(ref_cfg.get("download_timeout_seconds", 30)), 1)
    except (TypeError, ValueError):
        return 30


def guess_mime_type_from_url(url: str) -> str:
    path = urlparse(url).path.lower()
    if path.endswith(".png"):
        return "image/png"
    if path.endswith(".jpg") or path.endswith(".jpeg"):
        return "image/jpeg"
    if path.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def download_reference_url_bytes(
    config: dict[str, Any],
    *,
    dish_id: str,
    reference_url: str,
) -> tuple[bytes, str]:
    timeout = reference_download_timeout(config)
    try:
        response = requests.get(
            reference_url,
            timeout=timeout,
            headers={"User-Agent": REFERENCE_DOWNLOAD_USER_AGENT},
        )
    except requests.RequestException as exc:
        print(f"download failed for {dish_id}: {exc}")
        raise ReferenceUrlDownloadFailedError(
            f"{REFERENCE_URL_DOWNLOAD_FAILED}: {exc}"
        ) from exc

    if response.status_code != 200:
        print(
            f"download failed for {dish_id}: "
            f"status_code={response.status_code}"
        )
        raise ReferenceUrlDownloadFailedError(
            f"{REFERENCE_URL_DOWNLOAD_FAILED}: HTTP {response.status_code}"
        )

    content_type = response.headers.get("Content-Type", "").split(";")[0].strip().lower()
    if not content_type.startswith("image/"):
        print(
            f"download failed for {dish_id}: "
            f"invalid Content-Type={content_type or 'missing'}"
        )
        raise ReferenceUrlDownloadFailedError(
            f"{REFERENCE_URL_DOWNLOAD_FAILED}: invalid Content-Type"
        )

    image_bytes = response.content
    if not image_bytes:
        print(f"download failed for {dish_id}: empty response body")
        raise ReferenceUrlDownloadFailedError(
            f"{REFERENCE_URL_DOWNLOAD_FAILED}: empty response body"
        )

    print(f"download success for {dish_id}")
    return image_bytes, content_type


def print_dish_reference_resolution_log(
    *,
    dish_id: str,
    dish_name: str,
    container_type: str,
    source: str,
    source_value: str,
    mime_type: str,
    byte_size: int,
) -> None:
    print(f"dish_id: {dish_id}")
    print(f"dish_name: {dish_name}")
    print(f"container_type: {container_type}")
    print(f"dish reference source: {source}")
    print(f"dish reference source_value: {source_value}")
    print(f"dish reference mime: {mime_type}")
    print(f"dish reference bytes: {byte_size}")


def resolve_dish_reference_image(
    config: dict[str, Any],
    *,
    dish_id: str,
    dish_name: str,
    container_type: str,
    reference_url: str = "",
) -> DishReferenceImageResult:
    url_value = resolve_http_image_url(reference_url)
    if not url_value:
        explicit_local = resolve_local_image_path(reference_url)
        if explicit_local is not None:
            image_bytes = explicit_local.read_bytes()
            suffix = explicit_local.suffix.lower()
            mime_type = "image/png" if suffix == ".png" else "image/jpeg"
            result = DishReferenceImageResult(
                source="local_file",
                source_value=str(explicit_local),
                mime_type=mime_type,
                image_bytes=image_bytes,
            )
            print_dish_reference_resolution_log(
                dish_id=dish_id,
                dish_name=dish_name,
                container_type=container_type,
                source=result.source,
                source_value=result.source_value,
                mime_type=result.mime_type,
                byte_size=result.byte_size,
            )
            return result
        local_path = reference_path(config, dish_id)
        if local_path.exists() and local_path.is_file():
            image_bytes = local_path.read_bytes()
            suffix = local_path.suffix.lower()
            mime_type = "image/png" if suffix == ".png" else "image/jpeg"
            result = DishReferenceImageResult(
                source="local_file",
                source_value=str(local_path),
                mime_type=mime_type,
                image_bytes=image_bytes,
            )
            print_dish_reference_resolution_log(
                dish_id=dish_id,
                dish_name=dish_name,
                container_type=container_type,
                source=result.source,
                source_value=result.source_value,
                mime_type=result.mime_type,
                byte_size=result.byte_size,
            )
            return result
        raise ReferenceUrlMissingError(REFERENCE_URL_MISSING)

    image_bytes, mime_type = download_reference_url_bytes(
        config,
        dish_id=dish_id,
        reference_url=url_value,
    )
    result = DishReferenceImageResult(
        source="reference_url",
        source_value=url_value,
        mime_type=mime_type,
        image_bytes=image_bytes,
    )
    print_dish_reference_resolution_log(
        dish_id=dish_id,
        dish_name=dish_name,
        container_type=container_type,
        source=result.source,
        source_value=result.source_value,
        mime_type=result.mime_type,
        byte_size=result.byte_size,
    )
    return result


def resolve_dish_reference(
    config: dict[str, Any],
    row: Any,
) -> tuple[DishReferenceImageResult | None, str | None]:
    """Return (dish_reference_result, fail_reason)."""
    dish_id = str(row.get("dish_id", "")).strip()
    dish_name = str(row.get("dish_name", "")).strip()
    container_type = str(row.get("container_type", "")).strip()
    reference_url = str(row.get("reference_url", "") or "").strip()

    try:
        result = resolve_dish_reference_image(
            config,
            dish_id=dish_id,
            dish_name=dish_name,
            container_type=container_type,
            reference_url=reference_url,
        )
        return result, None
    except ReferenceUrlMissingError as exc:
        return None, exc.message
    except ReferenceUrlDownloadFailedError as exc:
        return None, exc.message


def provider_uses_reference_url(config: dict[str, Any]) -> bool:
    provider = str(config.get("image", {}).get("provider", "openai")).strip().lower()
    return provider in URL_REFERENCE_PROVIDERS


def reference_path(config: dict[str, Any], dish_id: str) -> Path:
    pattern = config["reference_image_pattern"]
    return resolve_path(pattern.format(dish_id=dish_id))


def clean_reference_path(config: dict[str, Any], dish_id: str) -> Path:
    pattern = config.get("reference_clean_image_pattern", "references_clean/{dish_id}.jpg")
    return resolve_path(pattern.format(dish_id=dish_id))


def resolve_reference_image_url(reference_url: Any) -> str | None:
    return resolve_http_image_url(reference_url)


def resolve_failed_retry_delay_seconds(config: dict[str, Any]) -> float:
    return float(config.get("image", {}).get("failed_retry_delay_seconds", 5))


def container_asset_path(config: dict[str, Any], container_type: str) -> Path:
    return resolve_path(config["assets"][container_type])


def resolve_http_image_url(url_value: Any) -> str | None:
    if url_value is None:
        return None
    url = str(url_value).strip()
    if url.startswith("http://") or url.startswith("https://"):
        return url
    return None


def resolve_container_reference_url(
    config: dict[str, Any],
    container_type: str,
) -> tuple[str | None, str | None]:
    normalized = str(container_type).strip().lower()
    if normalized not in VALID_CONTAINERS:
        return None, (
            f"invalid container_type '{container_type}': expected plate or bowl"
        )

    assets = config.get("assets", {})
    if normalized == "plate":
        return resolve_http_image_url(assets.get("fixed_plate_url")), None
    return resolve_http_image_url(assets.get("fixed_bowl_url")), None


def build_prompt(config: dict[str, Any], dish_name: str, container_type: str) -> str:
    template = config["prompts"][container_type]
    return template.format(dish_name=dish_name).strip()


def build_core_generation_prompt(
    dish_name: str,
    container_type: str,
    dish_visual_desc: str = "",
) -> str:
    container_label = "fixed_plate" if container_type == "plate" else "fixed_bowl"
    parts = [
        f"Standard food product photo: {dish_name}.",
        f"Container: {container_label}.",
    ]
    if dish_visual_desc:
        parts.append(f"Dish visual: {dish_visual_desc}.")
    container_desc = (
        "light warm beige matte ceramic shallow plate, low profile, wide opening, "
        "softly rounded thick rim"
        if container_type == "plate"
        else "light warm beige matte ceramic round bowl, medium depth, "
        "relatively higher side walls, softly rounded thick rim"
    )
    parts.extend(
        [
            f"Fixed container template: {container_desc}, no pattern, clean minimal.",
            "Image 1 only controls container color, material, shape, proportion, depth, "
            "rim thickness, and angle (highest priority).",
            "Image 2 only controls dish content, ingredients, color, texture.",
            "Ignore any container, background, or angle from Image 2.",
            "Dish must be strictly centered in container; visual mass aligned with container geometric center; "
            "symmetric on all sides; "
            + (
                "keep visible plate rim margin at about 10%, food covers about 90% of visible interior; "
                "if reference dish is sparse, automatically increase food quantity moderately; "
                "plate must not look empty."
                if container_type == "plate"
                else "food fills 80-85% of visible interior; bowl must not look empty."
            ),
            "Pure white background (#FFFFFF), seamless and uniform, no gray gradient or scene backdrop.",
            "No shadow, drop shadow, cast shadow, or contact shadow under the container on the background.",
            "45-degree product photography, realistic appetizing look.",
        ]
    )
    return " ".join(parts)


def build_core_image_role_suffix(
    *, container_type: str = "plate", is_retry: bool = False
) -> str:
    fill_rule = (
        "symmetric ~10% rim margin; food covers ~90% of visible interior; "
        "if reference is sparse, auto-increase portion; plate must not look empty"
        if container_type == "plate"
        else "symmetric rim margin; 80-85% fill; bowl must not look empty"
    )
    base = (
        "Image 1 = fixed matte beige ceramic container reference (highest priority). "
        "Image 2 = cleaned dish-body reference only. "
        "Match Image 1 container color, material, shape, proportion, depth, rim, angle exactly. "
        "Match Image 2 dish content closely. "
        "Ignore container/background/angle from Image 2. "
        f"Strictly center dish in container (mandatory); {fill_rule}; "
        "pure white background (#FFFFFF); no shadow under container; 45-degree shot."
    )
    if is_retry:
        return (
            f"{base} "
            "RETRY: strictly fix container mismatch, wrong container type, "
            "off-center dish, wrong food amount, and dish content drift from reference."
        )
    return base


def build_image_edit_suffix(container_type: str) -> str:
    container_label = "fixed_plate" if container_type == "plate" else "fixed_bowl"
    empty_container = "mostly empty plate" if container_type == "plate" else "mostly empty bowl"
    no_pure_white = "no pure white plate" if container_type == "plate" else "no pure white bowl"
    if container_type == "plate":
        fill_part = (
            "盘沿可见留白约 10%（菜品约占可见内部区域 90%）；"
            "若参考菜品份量偏少或显得稀疏，自动适度增加食材数量/份数使盘面饱满；"
            "不能空盘，不能过满、不能堆得失真、不能溢出。"
        )
    else:
        fill_part = (
            "菜量稳定控制在容器可见内部区域 80%–85%，自然铺满主要承载区域，碗不能过空；"
            "不能只有一小撮菜，不能空碗，不能过满、不能堆得失真、不能溢出。"
        )
    return (
        f"Image 1 是固定容器参考图（{container_label}），优先级最高；"
        "容器为浅米白/暖米白/米杏色哑光陶瓷，必须严格遵循 Image 1 的容器颜色、材质、"
        "形状、比例、深浅、沿口宽度、厚度、可见内沿、透视关系、椭圆张角、"
        "镜头角度与 45 度俯拍视角；"
        "容器角度必须与 Image 1 完全一致，不能更平、不能更俯、不能更顶视、不能角度漂移；"
        "不允许更换容器款式。"
        "Image 2 是菜品参考图，仅参考菜品内容、食材、颜色、熟制状态和摆盘气质；"
        "若 Image 2 的容器或拍摄角度与 Image 1 冲突，必须忽略 Image 2 的容器和角度，"
        "只保留菜品内容；不要参考 Image 2 的背景和额外道具。"
        "餐品必须在容器中严格居中展示（硬性要求）；容器位于画面正中心；"
        "菜品视觉重心与容器几何中心重合，上下左右完全对称居中；四周边沿留白均匀对称；"
        f"{fill_part}"
        "输出 2048×2048、均匀纯白背景（#FFFFFF）、无灰底无渐变无场景底、"
        "盘子/碗下方无任何阴影/投影/接触阴影/落地阴影、45 度俯拍、真实商品摄影风格。"
        "食欲感：真实熟食摄影质感，食材清晰可辨、纹理自然、色泽新鲜饱满、明快自然、"
        "富有食欲；光泽/油润/湿润/汤汁自然可信；整体温润诱人可口；"
        "避免灰暗、发白、发干、寡淡、塑料感、假食物质感、过度 AI 感；"
        "可提升食欲感，但不能过饱和、不能颜色失真。"
        "禁止：筷子、勺子、桌布、餐垫、文字、水印、复杂背景、额外道具、错误容器、"
        "纯白容器、亮白瓷、错误容器颜色或款式、容器下方阴影、接触阴影、投影、落地阴影、"
        "大面积空容器、明显偏上/偏下/偏左/偏右、角度漂移、顶视图、正俯视。"
        f"Negative: {no_pure_white}, no glossy white porcelain, no wrong container style, "
        f"no wrong container color, no tiny food portion, no sparse food, no {empty_container}, "
        "no overfilled container, no food overflow, no off-center food, "
        "no food shifted to one side, no food outside the container, "
        "no wrong container type, no top-down view, no angle drift, "
        "no shadow under container, no drop shadow, no cast shadow, no contact shadow, "
        "no gray background, no gradient background, "
        "no dull food, no washed-out food, no fake food texture, "
        "no plastic-looking food, no oversaturated colors, no unnatural highlights, "
        "no blurry ingredients, no artificial-looking dish."
    )


def build_retry_strengthen_suffix() -> str:
    return (
        "CRITICAL RETRY INSTRUCTIONS (highest priority):\n"
        "- Image 1 only controls container; Image 2 only controls dish content.\n"
        "- Strictly follow Image 1 container color, matte beige ceramic material, "
        "shape, proportion, depth, rim, and angle.\n"
        "- Closely match Image 2 dish ingredients, color, texture, and plating.\n"
        "- Ignore container/background/angle from Image 2.\n"
        "- Strictly center dish in container (mandatory); visual mass aligned with container center; "
        "symmetric on all sides; plate: ~10% rim margin / ~90% fill, auto-increase portion if sparse; "
        "bowl: 80%-85% fill; container must not look empty.\n"
        "- Pure white background (#FFFFFF), seamless uniform white, no shadow under container, "
        "45-degree product photography, appetizing and realistic."
    )


def build_retry_prompt(
    config: dict[str, Any],
    dish_name: str,
    container_type: str,
    failure_reasons: list[str],
    *,
    dish_visual_desc: str = "",
) -> str:
    _ = config
    base = build_core_generation_prompt(dish_name, container_type, dish_visual_desc)
    fixes = "\n".join(f"- {reason}" for reason in failure_reasons)
    return (
        f"{base}\n\n"
        "Previous output failed QC. Fix these issues:\n"
        f"{fixes}\n\n"
        f"{build_retry_strengthen_suffix()}"
    )


def candidate_filename(dish_id: str, attempt: int, candidate_idx: int) -> str:
    return f"{dish_id}_attempt{attempt}_cand{candidate_idx}.png"


def parse_candidate_filename(filename: str) -> dict[str, Any] | None:
    stem = Path(filename).stem
    parts = stem.split("_")
    if len(parts) != 3:
        return None
    dish_id, attempt_part, cand_part = parts
    if not attempt_part.startswith("attempt") or not cand_part.startswith("cand"):
        return None
    return {
        "dish_id": dish_id,
        "attempt": int(attempt_part.replace("attempt", "")),
        "candidate_idx": int(cand_part.replace("cand", "")),
    }


def ensure_output_dirs(config: dict[str, Any]) -> None:
    for key in (
        "output_candidates",
        "output_passed",
        "output_failed",
        "output_review",
        "logs_dir",
    ):
        resolve_path(config["paths"][key]).mkdir(parents=True, exist_ok=True)


def append_csv_log(log_name: str, fieldnames: list[str], row: dict[str, Any]) -> None:
    config = load_config()
    log_path = resolve_path(config["paths"]["logs_dir"]) / log_name
    log_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not log_path.exists() or log_path.stat().st_size == 0
    with open(log_path, "a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        if write_header:
            writer.writeheader()
        writer.writerow({key: row.get(key, "") for key in fieldnames})


GENERATION_STATUS_FIELDS = [
    "task_time",
    "dish_id",
    "dish_name",
    "provider",
    "status",
    "reason",
    "output_path",
]


def append_skipped_dish_ids(config: dict[str, Any], dish_ids: list[str]) -> None:
    if not dish_ids:
        return
    log_path = resolve_path(config["paths"]["logs_dir"]) / "skipped_dish_ids.txt"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "a", encoding="utf-8") as handle:
        for dish_id in dish_ids:
            handle.write(f"{format_dish_id(dish_id)}\n")


class GenerationStatusRecorder:
    """Record per-dish generation outcomes for panel-triggered runs."""

    def __init__(self, config: dict[str, Any], provider: str, *, enabled: bool) -> None:
        self.config = config
        self.provider = provider
        self.enabled = enabled
        self.task_time = utc_now() if enabled else ""
        self._skipped_this_task: list[str] = []

    def record(
        self,
        *,
        dish_id: str,
        dish_name: str,
        status: str,
        reason: str = "",
        output_path: str = "",
    ) -> None:
        if not self.enabled:
            return
        append_csv_log(
            "generation_status.csv",
            GENERATION_STATUS_FIELDS,
            {
                "task_time": self.task_time,
                "dish_id": format_dish_id(dish_id),
                "dish_name": dish_name,
                "provider": self.provider,
                "status": status,
                "reason": reason,
                "output_path": output_path,
            },
        )
        if status == "skipped":
            self._skipped_this_task.append(format_dish_id(dish_id))

    def flush(self) -> None:
        if not self.enabled:
            return
        append_skipped_dish_ids(self.config, self._skipped_this_task)


def read_csv_log(log_name: str) -> list[dict[str, str]]:
    config = load_config()
    log_path = resolve_path(config["paths"]["logs_dir"]) / log_name
    if not log_path.exists():
        return []
    with open(log_path, encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def image_to_base64(path: Path) -> str:
    return base64.b64encode(path.read_bytes()).decode("ascii")


def save_base64_image(b64_data: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(base64.b64decode(b64_data))


def encode_image_bytes_for_data_url(image_bytes: bytes, mime_type: str) -> str:
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return f"data:{mime_type};base64,{encoded}"


def encode_image_file_for_data_url(path: Path) -> str:
    suffix = path.suffix.lower()
    mime = "image/jpeg" if suffix in {".jpg", ".jpeg"} else "image/png"
    return f"data:{mime};base64,{image_to_base64(path)}"


def list_candidate_images(config: dict[str, Any]) -> list[Path]:
    candidates_dir = resolve_path(config["paths"]["output_candidates"])
    return sorted(candidates_dir.glob("*.png"))


def get_failed_generation_dish_ids(attempt: int = 0) -> set[str]:
    rows = read_csv_log("generation_log.csv")
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}

    for row in rows:
        if str(row.get("attempt", "0")) != str(attempt):
            continue
        key = (row["dish_id"], str(row.get("candidate_idx", "1")))
        grouped.setdefault(key, []).append(row)

    failed: set[str] = set()
    for (dish_id, _), entries in grouped.items():
        if any(entry.get("status") == "success" for entry in entries):
            continue
        if any(entry.get("status") == "failed" for entry in entries):
            failed.add(dish_id)
    return failed


def failed_dish_ids_path(config: dict[str, Any]) -> Path:
    return resolve_path(config["paths"]["logs_dir"]) / "failed_dish_ids.txt"


def read_failed_dish_ids(config: dict[str, Any]) -> list[str]:
    path = failed_dish_ids_path(config)
    if not path.exists():
        return []

    dish_ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if not text:
            continue
        dish_ids.append(format_dish_id(text))
    return sorted(set(dish_ids))


def write_failed_dish_ids(config: dict[str, Any], dish_ids: set[str] | list[str]) -> None:
    path = failed_dish_ids_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    sorted_ids = sorted(set(dish_ids))
    path.write_text(
        ("\n".join(sorted_ids) + "\n") if sorted_ids else "",
        encoding="utf-8",
    )


def format_failed_dish_id_summary(dish_ids: list[str]) -> str:
    return ", ".join(dish_ids) if dish_ids else "none"


def dish_has_passed_image(config: dict[str, Any], dish_id: str) -> bool:
    passed_dir = resolve_path(config["paths"]["output_passed"])
    return any(path.name.startswith(f"{dish_id}_") for path in passed_dir.glob("*.png"))


def latest_qc_results(config: dict[str, Any]) -> dict[str, dict[str, Any]]:
    opencv_rows = read_csv_log("qc_opencv_report.csv")
    gpt_rows = read_csv_log("qc_gpt_report.csv")
    combined: dict[str, dict[str, Any]] = {}

    for row in opencv_rows:
        image_name = Path(row["image_path"]).name
        combined.setdefault(image_name, {})["opencv"] = row

    for row in gpt_rows:
        image_name = Path(row["image_path"]).name
        combined.setdefault(image_name, {})["gpt"] = row

    return combined


def collect_failure_reasons(qc_entry: dict[str, Any]) -> list[str]:
    reasons: list[str] = []
    opencv = qc_entry.get("opencv")
    if opencv and opencv.get("passed", "").lower() != "true":
        issues = opencv.get("issues", "")
        if issues:
            reasons.extend(part.strip() for part in issues.split(";") if part.strip())
        else:
            reasons.append("OpenCV 质检未通过")

    gpt = qc_entry.get("gpt")
    if gpt and gpt.get("passed", "").lower() != "true":
        feedback = gpt.get("feedback", "")
        if feedback:
            reasons.append(feedback)
        else:
            reasons.append("GPT 质检未通过")

    return reasons or ["未通过质检"]


def dump_json_field(data: dict[str, Any]) -> str:
    return json.dumps(data, ensure_ascii=False)


def resize_to_expected(image_path: Path, expected_size: tuple[int, int]) -> None:
    from PIL import Image

    with Image.open(image_path) as img:
        if img.size == expected_size:
            return
        resized = img.convert("RGB").resize(expected_size, Image.Resampling.LANCZOS)
        buffer = BytesIO()
        resized.save(buffer, format="PNG")
        image_path.write_bytes(buffer.getvalue())
