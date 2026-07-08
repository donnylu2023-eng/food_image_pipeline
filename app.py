"""Streamlit control panel for food_image_pipeline."""

from __future__ import annotations

import io
import re
import shutil
import subprocess
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd
import requests
import streamlit as st
import yaml
from PIL import Image

ROOT = Path(__file__).resolve().parent
SCRIPTS_DIR = ROOT / "scripts"
ASSETS_DIR = ROOT / "assets"
DEFAULTS_DIR = ASSETS_DIR / ".defaults"

SENSITIVE_PATTERNS = [
    re.compile(r"(?i)authorization"),
    re.compile(r"(?i)bearer\s+\S+"),
    re.compile(r"(?i)api[_-]?key"),
    re.compile(r"(?i)OPENAI_API_KEY"),
    re.compile(r"(?i)COMPANY_AI_API_KEY"),
    re.compile(r"(?i)\.env"),
]

RANGE_OPTIONS: list[tuple[str, str]] = [
    ("single", "单个菜品"),
    ("range", "编号区间"),
    ("list", "指定编号列表"),
    ("failed", "失败项"),
    ("ungenerated", "未生成项"),
]

OUTPUT_DIRS = [
    ("output/candidates", "候选图"),
    ("output/gemini_first_pass", "Gemini 首轮"),
    ("output/image2_fallback", "Image2 补跑"),
    ("output/final_passed", "最终通过"),
    ("output/final_failed", "最终失败"),
    ("output/passed", "已通过 (legacy)"),
    ("output/failed", "已失败 (legacy)"),
]

LOG_FILES = [
    ("logs/generation_status.csv", "生成状态"),
    ("logs/skipped_dish_ids.txt", "跳过 dish_id"),
    ("logs/qc_results.csv", "质检汇总"),
    ("logs/qc_gpt_report.csv", "GPT 质检"),
    ("logs/qc_opencv_report.csv", "OpenCV 质检"),
    ("logs/generation_log.csv", "生成日志"),
    ("logs/fallback_to_image2.txt", "Image2 补跑列表"),
    ("logs/final_failed.txt", "最终失败列表"),
    ("logs/failed_dish_ids.txt", "失败 dish_id"),
]

PROVIDER_LABELS = {
    "company_gemini": "Gemini",
    "company_gpt_image_edit": "Image2 (gpt-image-edit)",
    "gemini_then_image2": "Gemini → Image2 双流程",
}

GENERATING_RE = re.compile(
    r"generating\s+(\S+)\s+\((.+?)\)\s+attempt\s+\d+\s+\[",
    re.IGNORECASE,
)
FAILED_DISH_RE = re.compile(r"^\s+failed\s+(\S+)(?::\s*(.+))?$", re.IGNORECASE)
FAILED_CAND_RE = re.compile(r"^\s+failed\s+(\S+)\s+cand\s+", re.IGNORECASE)
TEMP_FAIL_RE = re.compile(r"^\s+temporary_api_error\s+(\S+)", re.IGNORECASE)
SKIP_DISH_RE = re.compile(r"^\s+skip\s+(\S+)", re.IGNORECASE)
PROVIDER_RE = re.compile(r"^Image provider:\s+(\S+)", re.IGNORECASE)


@dataclass
class TaskProgress:
    current_dish_id: str = ""
    current_dish_name: str = ""
    provider: str = ""
    status: str = "等待中"
    total: int = 0
    completed: int = 0
    success: int = 0
    failed: int = 0
    skipped: int = 0
    fail_details: list[tuple[str, str]] = field(default_factory=list)
    finished: bool = False
    _handled_dishes: set[str] = field(default_factory=set, repr=False)

    def record_failure(self, dish_id: str, reason: str) -> None:
        dish_id = format_dish_id(dish_id)
        reason = reason.strip() or "failed"
        if not any(item[0] == dish_id for item in self.fail_details):
            self.fail_details.append((dish_id, reason))

    def mark_dish_done(self, dish_id: str) -> bool:
        dish_id = format_dish_id(dish_id)
        if dish_id in self._handled_dishes:
            return False
        self._handled_dishes.add(dish_id)
        self.completed += 1
        return True


def inject_global_styles() -> None:
    st.markdown(
        """
        <style>
        :root {
            --ops-bg: #F7F7F7;
            --ops-card: #FFFFFF;
            --ops-accent: #B32020;
            --ops-text: #111111;
            --ops-muted: #666666;
            --ops-border: #EAEAEA;
            --ops-success: #2E7D32;
            --ops-radius: 16px;
            --ops-gap: 20px;
        }
        .stApp, [data-testid="stAppViewContainer"] {
            background-color: var(--ops-bg);
        }
        .block-container {
            padding-top: 1.5rem;
            max-width: 1180px;
        }
        .app-hero {
            margin-bottom: 1.25rem;
        }
        .app-title {
            color: var(--ops-text);
            font-size: 2rem;
            font-weight: 700;
            letter-spacing: -0.02em;
            margin: 0 0 0.35rem 0;
            line-height: 1.2;
        }
        .app-subtitle {
            color: var(--ops-muted);
            font-size: 0.95rem;
            margin: 0 0 0.5rem 0;
            line-height: 1.5;
        }
        .ops-card {
            background: var(--ops-card);
            border: 1px solid var(--ops-border);
            border-radius: var(--ops-radius);
            box-shadow: 0 1px 3px rgba(17, 17, 17, 0.06);
            padding: 24px;
            margin-bottom: var(--ops-gap);
        }
        .ops-card-title {
            color: var(--ops-text);
            font-size: 1.1rem;
            font-weight: 600;
            margin: 0 0 0.25rem 0;
        }
        .ops-card-desc {
            color: var(--ops-muted);
            font-size: 0.875rem;
            margin: 0 0 1rem 0;
        }
        .ops-metric-label {
            color: var(--ops-muted);
            font-size: 0.8rem;
            margin-bottom: 0.15rem;
        }
        .ops-metric-value {
            color: var(--ops-text);
            font-size: 1.35rem;
            font-weight: 600;
        }
        .ops-status-success { color: var(--ops-success); font-weight: 600; }
        .ops-status-fail { color: var(--ops-accent); font-weight: 600; }
        .ops-status-muted { color: var(--ops-muted); font-weight: 600; }
        .ops-status-wait { color: var(--ops-muted); font-weight: 600; }
        .range-card-wrap {
            border-radius: 12px;
            padding: 0.35rem;
            margin-bottom: 0.25rem;
            transition: all 0.15s ease;
        }
        .range-card-active {
            background: #FDF2F2;
            border: 2px solid var(--ops-accent);
        }
        .range-card-inactive {
            background: #F3F3F3;
            border: 1px solid var(--ops-border);
        }
        .range-card-inactive button {
            color: var(--ops-muted) !important;
        }
        .range-input-panel {
            background: #FAFAFA;
            border: 1px solid var(--ops-border);
            border-radius: 12px;
            padding: 1rem 1.1rem;
            margin-top: 0.5rem;
            margin-bottom: 0.5rem;
        }
        .asset-meta {
            color: var(--ops-muted);
            font-size: 0.82rem;
            line-height: 1.6;
            margin-top: 0.5rem;
        }
        div[data-testid="stTabs"] button[data-baseweb="tab"] {
            color: var(--ops-muted);
            font-weight: 500;
        }
        div[data-testid="stTabs"] button[data-baseweb="tab"][aria-selected="true"] {
            color: var(--ops-accent);
            border-bottom-color: var(--ops-accent);
        }
        .stButton > button[kind="primary"] {
            background-color: var(--ops-accent) !important;
            color: #FFFFFF !important;
            border: 1px solid var(--ops-accent) !important;
            border-radius: 10px !important;
            font-weight: 600 !important;
            min-height: 2.5rem;
        }
        .stButton > button[kind="primary"]:hover {
            background-color: #9A1B1B !important;
            border-color: #9A1B1B !important;
        }
        .stButton > button[kind="secondary"] {
            background-color: #FFFFFF !important;
            color: var(--ops-text) !important;
            border: 1px solid var(--ops-accent) !important;
            border-radius: 10px !important;
            font-weight: 600 !important;
            min-height: 2.5rem;
        }
        .danger-btn .stButton > button {
            background-color: #FFF5F5 !important;
            color: var(--ops-accent) !important;
            border: 1px solid var(--ops-accent) !important;
            border-radius: 10px !important;
            font-weight: 600 !important;
            min-height: 2.5rem;
        }
        .range-card-active .stButton > button {
            background-color: var(--ops-accent) !important;
            color: #FFFFFF !important;
            border: 1px solid var(--ops-accent) !important;
        }
        .range-card-inactive .stButton > button {
            background-color: #EFEFEF !important;
            color: var(--ops-muted) !important;
            border: 1px solid var(--ops-border) !important;
        }
        [data-testid="stMetricValue"] {
            color: var(--ops-text);
        }
        [data-testid="stMetricLabel"] {
            color: var(--ops-muted);
        }
        </style>
        """,
        unsafe_allow_html=True,
    )


def render_page_header() -> None:
    st.markdown(
        """
        <div class="app-hero">
            <h1 class="app-title">菜品批量生成器</h1>
            <p class="app-subtitle">面向批量菜品图生产的 AI 生成、质检与补跑操作台。</p>
        </div>
        """,
        unsafe_allow_html=True,
    )


def section_open(title: str, description: str = "") -> None:
    desc_html = f'<p class="ops-card-desc">{description}</p>' if description else ""
    st.markdown(
        f'<div class="ops-card"><div class="ops-card-title">{title}</div>{desc_html}',
        unsafe_allow_html=True,
    )


def section_close() -> None:
    st.markdown("</div>", unsafe_allow_html=True)


def sanitize_log_line(line: str) -> str:
    for pattern in SENSITIVE_PATTERNS:
        if pattern.search(line):
            return "[已隐藏敏感信息]"
    return line.rstrip("\n")


def load_config() -> dict[str, Any]:
    with open(ROOT / "config.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def save_config(config: dict[str, Any]) -> None:
    with open(ROOT / "config.yaml", "w", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)


def resolve_path(relative: str) -> Path:
    return ROOT / relative


def format_dish_id(value: str | int) -> str:
    text = str(value).strip()
    if text.isdigit():
        return f"{int(text):04d}"
    return text


def parse_dish_id_range(text: str) -> list[str]:
    text = text.strip()
    if not text:
        return []
    if "-" in text:
        start_text, end_text = text.split("-", 1)
        start = int(start_text.strip())
        end = int(end_text.strip())
        if end < start:
            start, end = end, start
        return [format_dish_id(value) for value in range(start, end + 1)]
    return [format_dish_id(part) for part in text.split(",") if part.strip()]


def list_excel_files() -> list[Path]:
    data_dir = ROOT / "data"
    if not data_dir.exists():
        return []
    return sorted(data_dir.glob("*.xlsx"))


def load_dishes_dataframe(excel_path: Path) -> pd.DataFrame | None:
    if not excel_path.exists():
        return None
    try:
        return pd.read_excel(excel_path)
    except Exception as exc:  # noqa: BLE001
        st.error(f"读取 Excel 失败: {exc}")
        return None


def dish_name_map(excel_path: Path) -> dict[str, str]:
    df = load_dishes_dataframe(excel_path)
    if df is None or "dish_id" not in df.columns:
        return {}
    mapping: dict[str, str] = {}
    for _, row in df.iterrows():
        dish_id = format_dish_id(row["dish_id"])
        name = str(row.get("dish_name", "")).strip()
        mapping[dish_id] = name
    return mapping


def overview_stats(excel_path: Path) -> dict[str, Any]:
    stats: dict[str, Any] = {
        "excel_exists": excel_path.exists(),
        "total_dishes": 0,
        "min_id": "-",
        "max_id": "-",
        "plate_count": 0,
        "bowl_count": 0,
    }
    df = load_dishes_dataframe(excel_path)
    if df is None or df.empty:
        return stats

    stats["total_dishes"] = len(df)
    if "dish_id" in df.columns:
        dish_ids = [format_dish_id(value) for value in df["dish_id"].tolist()]
        stats["min_id"] = min(dish_ids)
        stats["max_id"] = max(dish_ids)
    if "container_type" in df.columns:
        counts = df["container_type"].astype(str).str.lower().value_counts()
        stats["plate_count"] = int(counts.get("plate", 0))
        stats["bowl_count"] = int(counts.get("bowl", 0))
    return stats


def count_images_in_output() -> int:
    total = 0
    for relative, _label in OUTPUT_DIRS:
        path = resolve_path(relative)
        if path.exists():
            total += len(list(path.glob("*.png"))) + len(list(path.glob("*.jpg")))
    return total


def read_text_log(relative: str) -> str:
    path = resolve_path(relative)
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8")


def read_csv_if_exists(relative: str) -> pd.DataFrame | None:
    path = resolve_path(relative)
    if not path.exists():
        return None
    try:
        return pd.read_csv(path)
    except Exception:  # noqa: BLE001
        return None


def combined_qc_dataframe() -> pd.DataFrame | None:
    for name in ("logs/qc_results.csv", "logs/qc_gpt_report.csv"):
        df = read_csv_if_exists(name)
        if df is not None and not df.empty:
            return df
    opencv_df = read_csv_if_exists("logs/qc_opencv_report.csv")
    generation_df = read_csv_if_exists("logs/generation_log.csv")
    if opencv_df is not None and not opencv_df.empty:
        return opencv_df
    if generation_df is not None and not generation_df.empty:
        return generation_df
    return None


def qc_pass_fail_counts() -> tuple[int, int]:
    for name in ("logs/qc_results.csv", "logs/qc_gpt_report.csv"):
        df = read_csv_if_exists(name)
        if df is None or df.empty or "passed" not in df.columns:
            continue
        passed_mask = df["passed"].astype(str).str.lower() == "true"
        return int(passed_mask.sum()), int((~passed_mask).sum())
    return 0, 0


def provider_model_name(config: dict[str, Any], provider: str) -> str:
    providers = config.get("providers", {})
    if provider == "company_gemini":
        cfg = providers.get("company_gemini", {})
        return str(cfg.get("model", "Gemini"))
    if provider == "company_gpt_image_edit":
        cfg = providers.get("company_gpt_image_edit", {})
        return str(cfg.get("model", "gpt-image-2"))
    return "-"


def set_runtime_config(
    *,
    excel_relative: str,
    provider: str,
    sleep_seconds: float,
) -> dict[str, Any]:
    config = load_config()
    config.setdefault("paths", {})["excel"] = excel_relative
    if provider in {"company_gemini", "company_gpt_image_edit"}:
        config.setdefault("image", {})["provider"] = provider
    config.setdefault("image", {})["sleep_between_dishes"] = float(sleep_seconds)
    save_config(config)
    return config


def get_ungenerated_dish_ids(excel_path: Path) -> list[str]:
    df = load_dishes_dataframe(excel_path)
    if df is None or df.empty:
        return []
    candidates_dir = resolve_path("output/candidates")
    ungenerated: list[str] = []
    for _, row in df.iterrows():
        dish_id = format_dish_id(row["dish_id"])
        has_candidate = any(candidates_dir.glob(f"{dish_id}_attempt*_cand*.png"))
        if not has_candidate:
            ungenerated.append(dish_id)
    return ungenerated


def ensure_assets_dir() -> None:
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    DEFAULTS_DIR.mkdir(parents=True, exist_ok=True)


def format_file_size(num_bytes: int) -> str:
    if num_bytes < 1024:
        return f"{num_bytes} B"
    if num_bytes < 1024 * 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes / (1024 * 1024):.2f} MB"


def describe_image(*, path: Path | None = None, data: bytes | None = None) -> dict[str, Any] | None:
    try:
        if data is not None:
            image = Image.open(io.BytesIO(data))
            size_bytes = len(data)
        elif path is not None and path.exists():
            image = Image.open(path)
            size_bytes = path.stat().st_size
        else:
            return None
        return {
            "width": image.width,
            "height": image.height,
            "format": (image.format or "PNG").upper(),
            "size_text": format_file_size(size_bytes),
        }
    except Exception:  # noqa: BLE001
        return None


def backup_asset_if_needed(target: Path) -> None:
    if not target.exists():
        return
    backup_path = DEFAULTS_DIR / target.name
    if not backup_path.exists():
        shutil.copy2(target, backup_path)


def save_image_bytes_as_png(data: bytes, target: Path) -> None:
    ensure_assets_dir()
    backup_asset_if_needed(target)
    image = Image.open(io.BytesIO(data))
    if image.mode not in ("RGB", "RGBA"):
        image = image.convert("RGBA")
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, format="PNG")


def download_default_asset(url: str, target: Path) -> None:
    response = requests.get(url, timeout=30)
    response.raise_for_status()
    save_image_bytes_as_png(response.content, target)


def restore_default_container(config: dict[str, Any], container: str) -> None:
    ensure_assets_dir()
    rel_path = config["assets"][container]
    target = resolve_path(rel_path)
    backup_path = DEFAULTS_DIR / target.name
    if backup_path.exists():
        shutil.copy2(backup_path, target)
        return
    url_key = "fixed_plate_url" if container == "plate" else "fixed_bowl_url"
    url = config.get("assets", {}).get(url_key, "")
    if not url:
        raise ValueError(f"未找到 {container} 的默认备份或 URL")
    download_default_asset(url, target)
    shutil.copy2(target, backup_path)


def persist_pending_container_assets(config: dict[str, Any]) -> list[str]:
    saved: list[str] = []
    mapping = {
        "pending_plate": resolve_path(config["assets"]["plate"]),
        "pending_bowl": resolve_path(config["assets"]["bowl"]),
    }
    for session_key, target in mapping.items():
        data = st.session_state.get(session_key)
        if data:
            save_image_bytes_as_png(data, target)
            saved.append(target.name)
            st.session_state[session_key] = None
    return saved


def render_asset_preview_block(
    *,
    label: str,
    path: Path,
    pending_key: str,
    upload_key: str,
) -> None:
    st.markdown(f"**{label}**")
    uploaded = st.file_uploader(
        f"上传新的{label}",
        type=["png", "jpg", "jpeg", "webp"],
        key=upload_key,
    )
    if uploaded is not None:
        st.session_state[pending_key] = uploaded.getvalue()

    pending = st.session_state.get(pending_key)
    if pending:
        st.image(pending, caption=f"待保存预览 · {label}", use_container_width=True)
        meta = describe_image(data=pending)
    elif path.exists():
        st.image(str(path), caption=f"当前 {label}", use_container_width=True)
        meta = describe_image(path=path)
    else:
        st.warning(f"尚未配置 {path.name}")
        meta = None

    if meta:
        st.markdown(
            f"""
            <div class="asset-meta">
            尺寸：{meta["width"]} × {meta["height"]} px<br>
            格式：{meta["format"]}<br>
            大小：{meta["size_text"]}
            </div>
            """,
            unsafe_allow_html=True,
        )


def resolve_generation_targets(
    *,
    range_mode: str,
    excel_path: Path,
    single_id: str,
    range_start: str,
    range_end: str,
    list_text: str,
    failed_source: str,
) -> tuple[list[str], bool, str | None]:
    if range_mode == "single":
        dish_id = format_dish_id(single_id)
        if not dish_id:
            return [], False, "请输入单个菜品编号"
        return [dish_id], False, None

    if range_mode == "range":
        if not range_start.strip() or not range_end.strip():
            return [], False, "请输入开始编号和结束编号"
        dish_ids = parse_dish_id_range(f"{range_start.strip()}-{range_end.strip()}")
        if not dish_ids:
            return [], False, "编号区间无效"
        return dish_ids, False, None

    if range_mode == "list":
        dish_ids = parse_dish_id_range(list_text)
        if not dish_ids:
            return [], False, "指定编号列表为空"
        return dish_ids, False, None

    if range_mode == "failed":
        if failed_source == "logs/failed_dish_ids.txt":
            text = read_text_log("logs/failed_dish_ids.txt")
        elif failed_source == "logs/fallback_to_image2.txt":
            text = read_text_log("logs/fallback_to_image2.txt")
        else:
            text = read_text_log("logs/final_failed.txt")
        dish_ids = [format_dish_id(line) for line in text.splitlines() if line.strip()]
        if not dish_ids:
            return [], True, "失败列表为空"
        return dish_ids, True, None

    dish_ids = get_ungenerated_dish_ids(excel_path)
    if not dish_ids:
        return [], False, "没有未生成的菜品"
    return dish_ids, False, None


def build_generate_command(
    *,
    provider: str,
    dish_ids: list[str],
    force: bool,
    retry_failed: bool,
    panel_task: bool = True,
) -> list[str]:
    if provider == "gemini_then_image2":
        cmd = [sys.executable, str(SCRIPTS_DIR / "08_gemini_then_image2_pipeline.py")]
    else:
        cmd = [sys.executable, str(SCRIPTS_DIR / "02_generate_images.py"), "--no-auto-retry"]
    if force:
        cmd.append("--force")
    if retry_failed and provider != "gemini_then_image2":
        cmd.append("--retry-failed")
    if panel_task:
        cmd.append("--panel-task")
    for dish_id in dish_ids:
        cmd.extend(["--dish-id", dish_id])
    return cmd


def build_qc_command(script_name: str, input_dir: str | None = None) -> list[str]:
    cmd = [sys.executable, str(SCRIPTS_DIR / script_name)]
    _ = input_dir
    return cmd


def sync_live_progress(progress: TaskProgress, lines: list[str] | None = None) -> None:
    st.session_state["live_progress"] = progress
    if lines is not None:
        st.session_state["live_logs"] = lines


def status_css_class(status: str) -> str:
    if status in {"生成成功", "已完成"}:
        return "ops-status-success"
    if status in {"生成失败", "下载参考图失败"}:
        return "ops-status-fail"
    if status in {"跳过", "等待中"}:
        return "ops-status-muted"
    return "ops-status-wait"


def update_progress_from_line(line: str, progress: TaskProgress) -> None:
    provider_match = PROVIDER_RE.search(line)
    if provider_match:
        progress.provider = provider_match.group(1)

    generating_match = GENERATING_RE.search(line)
    if generating_match:
        progress.current_dish_id = format_dish_id(generating_match.group(1))
        progress.current_dish_name = generating_match.group(2).strip()
        progress.status = "生成中"

    if line.strip().startswith("dish_name:"):
        progress.current_dish_name = line.split(":", 1)[1].strip()

    lowered = line.lower()
    if "dish reference source:" in lowered:
        progress.status = "下载参考图"
    if "download success" in lowered:
        progress.status = "下载参考图"
    if "download failed" in lowered:
        progress.status = "下载参考图失败"
    if "retrying failed dish_ids" in lowered or "retry pass" in lowered:
        progress.status = "正在重试"
    if "generation finished" in lowered:
        progress.status = "已完成"
        progress.finished = True

    if "  generated " in line:
        if progress.current_dish_id and progress.mark_dish_done(progress.current_dish_id):
            progress.success += 1
        progress.status = "生成成功"

    failed_match = FAILED_DISH_RE.search(line) or FAILED_CAND_RE.search(line)
    if failed_match:
        dish_id = format_dish_id(failed_match.group(1))
        reason = ""
        if FAILED_DISH_RE.search(line):
            reason = (FAILED_DISH_RE.search(line).group(2) or "failed").strip()
        else:
            reason = "generation_failed"
        if progress.mark_dish_done(dish_id):
            progress.failed += 1
        progress.status = "生成失败"
        progress.record_failure(dish_id, reason)
        progress.current_dish_id = dish_id

    temp_fail_match = TEMP_FAIL_RE.search(line)
    if temp_fail_match:
        dish_id = format_dish_id(temp_fail_match.group(1))
        if progress.mark_dish_done(dish_id):
            progress.failed += 1
        progress.status = "生成失败"
        progress.record_failure(dish_id, "temporary_api_error")
        progress.current_dish_id = dish_id

    skip_match = SKIP_DISH_RE.search(line)
    if skip_match:
        dish_id = format_dish_id(skip_match.group(1))
        if progress.mark_dish_done(dish_id):
            progress.skipped += 1
        progress.status = "跳过"
        progress.current_dish_id = dish_id


def render_progress_panel(progress: TaskProgress, panel: Any | None = None) -> None:
    container = panel.container() if panel is not None else st.container()
    with container:
        section_open("实时进度", "当前任务执行状态与计数汇总")
        c1, c2, c3 = st.columns(3)
        with c1:
            st.markdown('<div class="ops-metric-label">当前生成</div>', unsafe_allow_html=True)
            st.markdown(
                f'<div class="ops-metric-value">{progress.current_dish_id or "-"}</div>',
                unsafe_allow_html=True,
            )
        with c2:
            st.markdown('<div class="ops-metric-label">菜品名称</div>', unsafe_allow_html=True)
            st.markdown(
                f'<div class="ops-metric-value">{progress.current_dish_name or "-"}</div>',
                unsafe_allow_html=True,
            )
        with c3:
            st.markdown('<div class="ops-metric-label">Provider</div>', unsafe_allow_html=True)
            st.markdown(
                f'<div class="ops-metric-value">{progress.provider or "-"}</div>',
                unsafe_allow_html=True,
            )

        status_class = status_css_class(progress.status)
        st.markdown(
            f'<p>当前状态：<span class="{status_class}">{progress.status}</span></p>',
            unsafe_allow_html=True,
        )

        total = progress.total if progress.total > 0 else max(progress.completed, 1)
        ratio = min(progress.completed / total, 1.0) if total else 0.0
        st.progress(ratio, text=f"已完成 {progress.completed} / {total}")

        m1, m2, m3 = st.columns(3)
        with m1:
            st.markdown(
                f'<div class="ops-metric-label">成功</div>'
                f'<div class="ops-metric-value" style="color:#2E7D32">{progress.success}</div>',
                unsafe_allow_html=True,
            )
        with m2:
            st.markdown(
                f'<div class="ops-metric-label">失败</div>'
                f'<div class="ops-metric-value" style="color:#B32020">{progress.failed}</div>',
                unsafe_allow_html=True,
            )
        with m3:
            st.markdown(
                f'<div class="ops-metric-label">跳过</div>'
                f'<div class="ops-metric-value" style="color:#666666">{progress.skipped}</div>',
                unsafe_allow_html=True,
            )
        section_close()


def run_subprocess_stream(
    cmd: list[str],
    *,
    log_placeholder: Any,
    progress: TaskProgress | None = None,
    progress_placeholder: Any | None = None,
) -> tuple[int, list[str]]:
    lines: list[str] = []
    proc = subprocess.Popen(
        cmd,
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    st.session_state["active_proc"] = proc
    st.session_state["task_running"] = True
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = sanitize_log_line(raw_line)
        lines.append(line)
        if progress is not None:
            update_progress_from_line(line, progress)
            sync_live_progress(progress, lines)
            if progress_placeholder is not None:
                render_progress_panel(progress, progress_placeholder)
        else:
            st.session_state["live_logs"] = lines
        log_placeholder.code("\n".join(lines[-800:]), language="text")
    return_code = proc.wait()
    st.session_state["active_proc"] = None
    st.session_state["task_running"] = False
    if progress is not None and progress.status != "已完成":
        progress.status = "已完成" if return_code == 0 else "生成失败"
        progress.finished = True
        sync_live_progress(progress, lines)
        if progress_placeholder is not None:
            render_progress_panel(progress, progress_placeholder)
    return return_code, lines


def stop_active_process() -> None:
    proc = st.session_state.get("active_proc")
    if proc and proc.poll() is None:
        proc.terminate()


def run_qc_pipeline(
    *,
    log_placeholder: Any,
    progress_placeholder: Any | None = None,
    input_dir: str | None = None,
) -> tuple[int, list[str], str]:
    all_lines: list[str] = []
    stages = [
        ("OpenCV 质检", "03_qc_opencv.py"),
        ("GPT 质检", "04_qc_gpt.py"),
    ]
    final_code = 0
    result_paths: list[str] = []

    for stage_name, script_name in stages:
        st.session_state["qc_stage"] = stage_name
        if progress_placeholder is not None:
            with progress_placeholder.container():
                section_open("质检进度", f"当前阶段：{stage_name}")
                section_close()
        cmd = build_qc_command(script_name, input_dir=input_dir)
        code, lines = run_subprocess_stream(
            cmd,
            log_placeholder=log_placeholder,
            progress=None,
            progress_placeholder=None,
        )
        all_lines.extend([f"[{stage_name}] {line}" for line in lines])
        log_placeholder.code("\n".join(all_lines[-800:]), language="text")
        if code != 0:
            final_code = code
        if script_name == "03_qc_opencv.py":
            result_paths.append("logs/qc_opencv_report.csv")
        else:
            result_paths.append("logs/qc_gpt_report.csv")

    st.session_state["qc_stage"] = "已完成"
    return final_code, all_lines, ", ".join(result_paths)


def render_task_summary(
    progress: TaskProgress,
    *,
    qc_passed: int = 0,
    qc_failed: int = 0,
    qc_log_paths: str = "",
) -> None:
    section_open("本次任务完成", "生成与质检结果汇总")
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("生成成功", progress.success)
    c2.metric("生成失败", progress.failed)
    c3.metric("质检通过", qc_passed)
    c4.metric("质检失败", qc_failed)

    st.caption("结果目录：`output/candidates`")
    if qc_log_paths:
        st.caption(f"质检日志：{qc_log_paths}")

    if progress.fail_details:
        st.markdown("**失败菜品：**")
        for dish_id, reason in progress.fail_details:
            st.markdown(f"- `{dish_id}` {reason}")

    qc_df = combined_qc_dataframe()
    if qc_df is not None and not qc_df.empty:
        st.markdown("**质检结果表**")
        st.dataframe(qc_df, use_container_width=True)
    section_close()


def render_range_selector() -> str:
    if "gen_range_mode" not in st.session_state:
        st.session_state.gen_range_mode = "single"

    st.markdown("**生成范围**")
    cols = st.columns(len(RANGE_OPTIONS))
    for column, (mode_key, label) in zip(cols, RANGE_OPTIONS):
        selected = st.session_state.gen_range_mode == mode_key
        card_class = "range-card-active" if selected else "range-card-inactive"
        with column:
            st.markdown(f'<div class="range-card-wrap {card_class}">', unsafe_allow_html=True)
            if st.button(
                label,
                key=f"range_btn_{mode_key}",
                use_container_width=True,
                type="primary" if selected else "secondary",
            ):
                st.session_state.gen_range_mode = mode_key
                st.rerun()
            st.markdown("</div>", unsafe_allow_html=True)

    return str(st.session_state.gen_range_mode)


def render_range_inputs(
    range_mode: str,
    excel_path: Path,
) -> tuple[str, str, str, str, str]:
    single_id = st.session_state.get("single_id", "0426")
    range_start = st.session_state.get("range_start", "0301")
    range_end = st.session_state.get("range_end", "0500")
    list_text = st.session_state.get("list_text", "0301,0305,0314")
    failed_source = st.session_state.get("failed_source", "logs/failed_dish_ids.txt")

    st.markdown('<div class="range-input-panel">', unsafe_allow_html=True)

    if range_mode == "single":
        st.caption("输入一个菜品编号")
        single_id = st.text_input("菜品编号", value=single_id, placeholder="例如 0426", key="input_single")
        st.session_state.single_id = single_id
    elif range_mode == "range":
        st.caption("输入开始编号与结束编号")
        c1, c2 = st.columns(2)
        with c1:
            range_start = st.text_input("开始编号", value=range_start, placeholder="0301", key="input_range_start")
        with c2:
            range_end = st.text_input("结束编号", value=range_end, placeholder="0500", key="input_range_end")
        st.session_state.range_start = range_start
        st.session_state.range_end = range_end
    elif range_mode == "list":
        st.caption("输入多个编号，逗号分隔")
        list_text = st.text_input("编号列表", value=list_text, placeholder="0301,0305,0314", key="input_list")
        st.session_state.list_text = list_text
    elif range_mode == "failed":
        st.caption("从失败列表文件读取待重试菜品")
        failed_source = st.selectbox(
            "失败列表来源",
            options=[
                "logs/failed_dish_ids.txt",
                "logs/fallback_to_image2.txt",
                "logs/final_failed.txt",
            ],
            index=[
                "logs/failed_dish_ids.txt",
                "logs/fallback_to_image2.txt",
                "logs/final_failed.txt",
            ].index(failed_source)
            if failed_source in {
                "logs/failed_dish_ids.txt",
                "logs/fallback_to_image2.txt",
                "logs/final_failed.txt",
            }
            else 0,
            key="input_failed_source",
        )
        st.session_state.failed_source = failed_source
        preview = read_text_log(failed_source)
        if preview.strip():
            st.code(preview, language="text")
        else:
            st.info("当前失败列表为空")
    else:
        ungenerated = get_ungenerated_dish_ids(excel_path)
        st.caption("将生成 Excel 中尚未出现在 output/candidates 的菜品")
        st.info(f"当前未生成菜品数量：**{len(ungenerated)}**")
        if ungenerated:
            preview = ", ".join(ungenerated[:30])
            suffix = " ..." if len(ungenerated) > 30 else ""
            st.write(f"预览：{preview}{suffix}")

    st.markdown("</div>", unsafe_allow_html=True)
    return single_id, range_start, range_end, list_text, failed_source


def execute_generation_flow(
    *,
    provider: str,
    excel_relative: str,
    sleep_seconds: float,
    range_mode: str,
    excel_path: Path,
    single_id: str,
    range_start: str,
    range_end: str,
    list_text: str,
    failed_source: str,
    force: bool,
    show_inline_progress: bool = True,
) -> tuple[int, list[str], TaskProgress]:
    dish_ids, retry_failed, error = resolve_generation_targets(
        range_mode=range_mode,
        excel_path=excel_path,
        single_id=single_id,
        range_start=range_start,
        range_end=range_end,
        list_text=list_text,
        failed_source=failed_source,
    )
    if error:
        st.error(error)
        return 1, [], TaskProgress(status="生成失败")

    updated = set_runtime_config(
        excel_relative=excel_relative,
        provider=provider if provider != "gemini_then_image2" else "company_gemini",
        sleep_seconds=sleep_seconds,
    )

    progress = TaskProgress(
        total=len(dish_ids) if dish_ids and not retry_failed else 0,
        provider=updated["image"]["provider"],
        status="等待中",
    )
    if provider == "gemini_then_image2":
        progress.provider = "gemini_then_image2"
    sync_live_progress(progress, [])

    cmd = build_generate_command(
        provider=provider,
        dish_ids=dish_ids,
        force=force,
        retry_failed=retry_failed,
    )

    progress_placeholder = st.empty() if show_inline_progress else None
    log_placeholder = st.empty()
    st.code(" ".join(cmd), language="bash")

    return_code, lines = run_subprocess_stream(
        cmd,
        log_placeholder=log_placeholder,
        progress=progress,
        progress_placeholder=progress_placeholder,
    )
    if progress.total == 0 and progress.completed > 0:
        progress.total = progress.completed
        if progress_placeholder is not None:
            render_progress_panel(progress, progress_placeholder)
    sync_live_progress(progress, lines)
    return return_code, lines, progress


def list_images_in_dir(relative: str) -> list[Path]:
    path = resolve_path(relative)
    if not path.exists():
        return []
    images = list(path.glob("*.png")) + list(path.glob("*.jpg"))
    return sorted(images, key=lambda item: item.name)


def parse_dish_id_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    return stem.split("_")[0] if "_" in stem else stem


def render_image_card(image_path: Path, provider_for_retry: str) -> None:
    parsed_id = parse_dish_id_from_filename(image_path.name)
    cols = st.columns([1, 2, 1])
    with cols[0]:
        try:
            st.image(Image.open(image_path), width=160)
        except Exception:  # noqa: BLE001
            st.warning("无法预览")
    with cols[1]:
        st.write(f"**文件名**: `{image_path.name}`")
        st.write(f"**dish_id**: `{parsed_id}`")
        st.caption(str(image_path.relative_to(ROOT)))
    with cols[2]:
        with open(image_path, "rb") as handle:
            st.download_button(
                "打开/下载原图",
                data=handle.read(),
                file_name=image_path.name,
                mime="image/png",
                key=f"download_{image_path.name}",
            )
        if st.button("重试此菜品", key=f"retry_{image_path.name}"):
            set_runtime_config(
                excel_relative=st.session_state.get("excel_relative", "data/dishes.xlsx"),
                provider=provider_for_retry,
                sleep_seconds=float(st.session_state.get("sleep_seconds", 10)),
            )
            cmd = build_generate_command(
                provider=provider_for_retry,
                dish_ids=[parsed_id],
                force=True,
                retry_failed=False,
            )
            progress = TaskProgress(total=1, provider=provider_for_retry, status="等待中")
            log_box = st.empty()
            progress_box = st.empty()
            code, lines = run_subprocess_stream(
                cmd,
                log_placeholder=log_box,
                progress=progress,
                progress_placeholder=progress_box,
            )
            if code == 0:
                st.success(f"重试完成: {parsed_id}")
            else:
                st.error(f"重试失败: {parsed_id}")
            sync_live_progress(progress, lines)


def filter_generation_log(reason_keyword: str) -> pd.DataFrame | None:
    df = read_csv_if_exists("logs/generation_log.csv")
    if df is None or df.empty:
        return None
    mask = df.astype(str).apply(lambda col: col.str.contains(reason_keyword, case=False, na=False)).any(axis=1)
    filtered = df[mask]
    return filtered if not filtered.empty else None


def zip_directory(relative: str) -> bytes | None:
    path = resolve_path(relative)
    if not path.exists():
        return None
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for file_path in path.rglob("*"):
            if file_path.is_file():
                archive.write(file_path, arcname=file_path.relative_to(path))
    buffer.seek(0)
    return buffer.getvalue()


def tab_overview(config: dict[str, Any]) -> None:
    excel_relative = st.session_state.get("excel_relative", config["paths"]["excel"])
    excel_path = resolve_path(excel_relative)
    stats = overview_stats(excel_path)

    section_open("项目总览", "当前数据、输出与运行配置概览")
    col1, col2, col3 = st.columns(3)
    col1.metric("Excel 是否存在", "是" if stats["excel_exists"] else "否")
    col2.metric("菜品总数", stats["total_dishes"])
    col3.metric("output 图片数", count_images_in_output())

    col4, col5, col6 = st.columns(3)
    col4.metric("dish_id 最小值", stats["min_id"])
    col5.metric("plate 数量", stats["plate_count"])
    col6.metric("bowl 数量", stats["bowl_count"])

    st.write(f"**dish_id 最大值**: {stats['max_id']}")
    st.write(f"**logs 目录**: {'存在' if resolve_path('logs').exists() else '不存在'}")
    st.write(f"**当前 Excel**: `{excel_relative}`")

    provider = config.get("image", {}).get("provider", "-")
    st.info(
        f"当前 provider: **{PROVIDER_LABELS.get(provider, provider)}** | "
        f"模型: **{provider_model_name(config, provider)}**"
    )

    plate_path = resolve_path(config["assets"]["plate"])
    bowl_path = resolve_path(config["assets"]["bowl"])
    asset_cols = st.columns(2)
    with asset_cols[0]:
        st.caption("盘子参考图")
        st.write("已配置" if plate_path.exists() else "未配置")
    with asset_cols[1]:
        st.caption("碗参考图")
        st.write("已配置" if bowl_path.exists() else "未配置")
    section_close()


def tab_container_assets(config: dict[str, Any]) -> None:
    ensure_assets_dir()
    plate_path = resolve_path(config["assets"]["plate"])
    bowl_path = resolve_path(config["assets"]["bowl"])

    section_open(
        "容器参考图设置",
        "上传并保存盘子 / 碗参考图，生成时将作为固定容器模板使用。",
    )
    col1, col2 = st.columns(2)
    with col1:
        render_asset_preview_block(
            label="盘子参考图 (fixed_plate)",
            path=plate_path,
            pending_key="pending_plate",
            upload_key="upload_plate",
        )
    with col2:
        render_asset_preview_block(
            label="碗参考图 (fixed_bowl)",
            path=bowl_path,
            pending_key="pending_bowl",
            upload_key="upload_bowl",
        )

    btn_save, btn_restore = st.columns(2)
    with btn_save:
        if st.button("保存容器配置", type="primary", use_container_width=True):
            try:
                saved = persist_pending_container_assets(config)
                if saved:
                    st.success(f"已保存：{', '.join(saved)}")
                    st.rerun()
                else:
                    st.info("没有待保存的上传文件")
            except Exception as exc:  # noqa: BLE001
                st.error(f"保存失败: {exc}")
    with btn_restore:
        if st.button("恢复默认容器", use_container_width=True):
            try:
                restore_default_container(config, "plate")
                restore_default_container(config, "bowl")
                st.session_state["pending_plate"] = None
                st.session_state["pending_bowl"] = None
                st.success("已恢复默认容器参考图")
                st.rerun()
            except Exception as exc:  # noqa: BLE001
                st.error(f"恢复失败: {exc}")

    st.caption("保存路径：`assets/fixed_plate.png`、`assets/fixed_bowl.png`")
    section_close()


def tab_generation(config: dict[str, Any]) -> None:
    section_open("生成任务", "选择数据源、模型与生成范围，启动批量生成或组合流程。")

    excel_files = list_excel_files()
    default_excel = config["paths"]["excel"]
    excel_options = [str(path.relative_to(ROOT)) for path in excel_files] or [default_excel]
    if default_excel not in excel_options:
        excel_options.insert(0, default_excel)

    excel_relative = st.selectbox("选择 Excel", excel_options, key="excel_select")
    st.session_state["excel_relative"] = excel_relative
    excel_path = resolve_path(excel_relative)

    provider = st.selectbox(
        "生成模型 (provider)",
        options=["company_gemini", "company_gpt_image_edit", "gemini_then_image2"],
        format_func=lambda value: PROVIDER_LABELS.get(value, value),
    )

    range_mode = render_range_selector()
    single_id, range_start, range_end, list_text, failed_source = render_range_inputs(
        range_mode,
        excel_path,
    )

    force = st.checkbox("force（覆盖已有候选图）", value=False)
    sleep_seconds = st.number_input("sleep seconds", min_value=0.0, value=10.0, step=1.0)
    st.session_state["sleep_seconds"] = sleep_seconds

    if provider in {"company_gemini", "company_gpt_image_edit"}:
        st.caption(f"将使用模型: **{provider_model_name(config, provider)}**")
    else:
        st.caption("双流程: Gemini 首轮 → 失败项自动切换 Image2 补跑")

    qc_input_dir = st.selectbox(
        "质检输入目录（当前脚本默认扫描 output/candidates）",
        options=["output/candidates", "output/passed", "output/failed"],
        index=0,
        key="qc_input_dir",
    )

    btn1, btn2, btn3, btn4 = st.columns(4)
    with btn1:
        start = st.button("开始生成", type="primary", use_container_width=True)
    with btn2:
        run_qc = st.button("运行质检", use_container_width=True)
    with btn3:
        start_and_qc = st.button("一键生成 + 质检", use_container_width=True)
    with btn4:
        st.markdown('<div class="danger-btn">', unsafe_allow_html=True)
        if st.button("终止任务", use_container_width=True):
            stop_active_process()
            st.warning("已发送终止信号")
        st.markdown("</div>", unsafe_allow_html=True)

    st.caption("任务日志与实时进度将在下方及「实时进度」模块同步更新。")
    section_close()

    if start:
        return_code, lines, progress = execute_generation_flow(
            provider=provider,
            excel_relative=excel_relative,
            sleep_seconds=sleep_seconds,
            range_mode=range_mode,
            excel_path=excel_path,
            single_id=single_id,
            range_start=range_start,
            range_end=range_end,
            list_text=list_text,
            failed_source=failed_source,
            force=force,
        )
        if return_code == 0:
            st.success("生成任务完成")
        else:
            st.error(f"生成任务结束，退出码: {return_code}")
        render_task_summary(progress)
        with st.expander("完整日志", expanded=False):
            st.code("\n".join(lines), language="text")

    if run_qc:
        log_placeholder = st.empty()
        progress_placeholder = st.empty()
        code, lines, qc_paths = run_qc_pipeline(
            log_placeholder=log_placeholder,
            progress_placeholder=progress_placeholder,
            input_dir=qc_input_dir,
        )
        qc_passed, qc_failed = qc_pass_fail_counts()
        if code == 0:
            st.success("质检完成")
        else:
            st.error("质检过程中存在失败，请查看日志")
        st.caption(f"质检结果文件：{qc_paths}")
        render_task_summary(TaskProgress(), qc_passed=qc_passed, qc_failed=qc_failed, qc_log_paths=qc_paths)
        with st.expander("质检日志", expanded=False):
            st.code("\n".join(lines), language="text")

    if start_and_qc:
        return_code, lines, progress = execute_generation_flow(
            provider=provider,
            excel_relative=excel_relative,
            sleep_seconds=sleep_seconds,
            range_mode=range_mode,
            excel_path=excel_path,
            single_id=single_id,
            range_start=range_start,
            range_end=range_end,
            list_text=list_text,
            failed_source=failed_source,
            force=force,
        )
        st.divider()
        log_placeholder = st.empty()
        progress_placeholder = st.empty()
        qc_code, qc_lines, qc_paths = run_qc_pipeline(
            log_placeholder=log_placeholder,
            progress_placeholder=progress_placeholder,
            input_dir=qc_input_dir,
        )
        qc_passed, qc_failed = qc_pass_fail_counts()
        final_code = max(return_code, qc_code)
        if final_code == 0:
            st.success("一键生成 + 质检完成")
        else:
            st.warning("流程已执行完毕，但存在失败项，请查看摘要与日志")
        render_task_summary(
            progress,
            qc_passed=qc_passed,
            qc_failed=qc_failed,
            qc_log_paths=qc_paths,
        )
        with st.expander("完整日志", expanded=False):
            st.code("\n".join(lines + qc_lines), language="text")


def tab_live_progress() -> None:
    progress = st.session_state.get("live_progress")
    if progress is None:
        section_open("实时进度", "暂无任务记录")
        st.info("在「生成任务」中启动生成后，可在此查看实时进度与最近日志。")
        section_close()
        return

    render_progress_panel(progress)

    qc_stage = st.session_state.get("qc_stage")
    if qc_stage and qc_stage != "已完成":
        section_open("质检进度", "质检脚本执行中")
        st.markdown(f"当前阶段：**{qc_stage}**")
        section_close()

    logs = st.session_state.get("live_logs", [])
    if logs:
        section_open("任务日志", "最近 800 行输出（敏感信息已隐藏）")
        st.code("\n".join(logs[-800:]), language="text")
        section_close()


def tab_qc(config: dict[str, Any]) -> None:  # noqa: ARG001
    section_open("质检筛选", "运行质检流程，并按失败原因筛选待处理记录。")

    qc_input_dir = st.selectbox(
        "结果目录",
        options=["output/candidates", "output/passed", "output/failed"],
        index=0,
        key="qc_tab_input_dir",
    )

    if st.button("运行质检", type="primary", use_container_width=False):
        log_box = st.empty()
        progress_box = st.empty()
        code, lines, qc_paths = run_qc_pipeline(
            log_placeholder=log_box,
            progress_placeholder=progress_box,
            input_dir=qc_input_dir,
        )
        qc_passed, qc_failed = qc_pass_fail_counts()
        if code == 0:
            st.success("质检完成")
        else:
            st.error("质检失败")
        st.caption(f"质检结果：{qc_paths}")
        render_task_summary(TaskProgress(), qc_passed=qc_passed, qc_failed=qc_failed, qc_log_paths=qc_paths)
        with st.expander("质检日志", expanded=False):
            st.code("\n".join(lines), language="text")

    st.divider()
    filter_col1, filter_col2, filter_col3, filter_col4 = st.columns(4)
    keyword = None
    with filter_col1:
        if st.button("筛选容器不一致"):
            keyword = "container"
    with filter_col2:
        if st.button("筛选 reference_url 失败"):
            keyword = "reference_url"
    with filter_col3:
        if st.button("筛选 Gemini 临时错误"):
            keyword = "temporary_api_error"
    with filter_col4:
        st.markdown('<div class="danger-btn">', unsafe_allow_html=True)
        if st.button("一键 image2 补跑 fallback 列表"):
            fallback_ids = [
                line.strip()
                for line in read_text_log("logs/fallback_to_image2.txt").splitlines()
                if line.strip()
            ]
            if not fallback_ids:
                failed_path = read_text_log("logs/failed_dish_ids.txt")
                fallback_ids = [line.strip() for line in failed_path.splitlines() if line.strip()]
            if not fallback_ids:
                st.warning("fallback 列表为空")
            else:
                set_runtime_config(
                    excel_relative=st.session_state.get("excel_relative", "data/dishes.xlsx"),
                    provider="company_gpt_image_edit",
                    sleep_seconds=float(st.session_state.get("sleep_seconds", 10)),
                )
                cmd = build_generate_command(
                    provider="company_gpt_image_edit",
                    dish_ids=fallback_ids,
                    force=True,
                    retry_failed=False,
                )
                progress = TaskProgress(total=len(fallback_ids), provider="company_gpt_image_edit")
                log_box = st.empty()
                progress_box = st.empty()
                code, _ = run_subprocess_stream(
                    cmd,
                    log_placeholder=log_box,
                    progress=progress,
                    progress_placeholder=progress_box,
                )
                st.success("Image2 补跑完成") if code == 0 else st.error("Image2 补跑失败")
        st.markdown("</div>", unsafe_allow_html=True)

    if keyword:
        filtered = filter_generation_log(keyword)
        if filtered is None:
            st.info(f"未在 generation_log 中找到包含 `{keyword}` 的记录")
        else:
            st.dataframe(filtered, use_container_width=True)

    st.divider()
    st.markdown("#### 日志表格")
    qc_df = combined_qc_dataframe()
    if qc_df is not None:
        st.dataframe(qc_df, use_container_width=True)
    else:
        st.info("暂无质检数据")

    fallback_text = read_text_log("logs/fallback_to_image2.txt")
    if fallback_text.strip():
        st.markdown("**fallback_to_image2.txt**")
        st.code(fallback_text, language="text")

    final_failed_text = read_text_log("logs/final_failed.txt")
    if not final_failed_text.strip():
        final_failed_text = read_text_log("logs/failed_dish_ids.txt")
    if final_failed_text.strip():
        st.markdown("**final_failed / failed_dish_ids**")
        st.code(final_failed_text, language="text")
    section_close()


def tab_results(config: dict[str, Any]) -> None:
    provider_for_retry = config.get("image", {}).get("provider", "company_gemini")
    section_open("结果管理", "浏览输出目录中的候选图，支持按 dish_id 过滤与单菜重试。")

    selected_dir = st.selectbox(
        "结果目录",
        options=[relative for relative, _ in OUTPUT_DIRS],
        format_func=lambda value: dict(OUTPUT_DIRS).get(value, value),
    )

    images = list_images_in_dir(selected_dir)
    st.caption(f"{selected_dir}: {len(images)} 张图片")
    if not images:
        st.info("该目录暂无图片")
        section_close()
        return

    search_id = st.text_input("按 dish_id 过滤", placeholder="例如 0426")
    if search_id.strip():
        needle = format_dish_id(search_id)
        images = [path for path in images if path.name.startswith(needle)]

    show_limit = st.slider("展示数量上限", min_value=6, max_value=60, value=18, step=6)
    for image_path in images[:show_limit]:
        with st.container(border=True):
            render_image_card(image_path, provider_for_retry)
    section_close()


def tab_logs_export() -> None:
    section_open("日志导出", "查看并下载项目日志，打包导出最终通过图。")
    for relative, label in LOG_FILES:
        path = resolve_path(relative)
        st.markdown(f"#### {label} (`{relative}`)")
        if not path.exists():
            st.caption("文件不存在")
            continue
        if relative.endswith(".csv"):
            df = pd.read_csv(path)
            st.dataframe(df, use_container_width=True)
            st.download_button(
                f"下载 {path.name}",
                data=path.read_bytes(),
                file_name=path.name,
                mime="text/csv",
                key=f"dl_{relative}",
            )
        else:
            content = path.read_text(encoding="utf-8")
            st.code(content or "(空文件)", language="text")
            st.download_button(
                f"下载 {path.name}",
                data=content.encode("utf-8"),
                file_name=path.name,
                mime="text/plain",
                key=f"dl_{relative}",
            )

    st.divider()
    zip_bytes = zip_directory("output/final_passed")
    if zip_bytes is None:
        zip_bytes = zip_directory("output/passed")
    if zip_bytes:
        st.download_button(
            "打包下载 output/final_passed（或 output/passed）",
            data=zip_bytes,
            file_name="final_passed.zip",
            mime="application/zip",
        )
    else:
        st.info("暂无可打包的 final_passed / passed 目录")
    section_close()


def main() -> None:
    st.set_page_config(
        page_title="菜品批量生成器",
        page_icon="🍱",
        layout="wide",
    )
    inject_global_styles()
    render_page_header()

    if "active_proc" not in st.session_state:
        st.session_state["active_proc"] = None
    if "live_progress" not in st.session_state:
        st.session_state["live_progress"] = None
    if "live_logs" not in st.session_state:
        st.session_state["live_logs"] = []
    if "task_running" not in st.session_state:
        st.session_state["task_running"] = False

    config = load_config()
    tabs = st.tabs(
        [
            "项目总览",
            "容器参考图设置",
            "生成任务",
            "实时进度",
            "质检筛选",
            "结果管理",
            "日志导出",
        ]
    )

    with tabs[0]:
        tab_overview(config)
    with tabs[1]:
        tab_container_assets(config)
    with tabs[2]:
        tab_generation(config)
    with tabs[3]:
        tab_live_progress()
    with tabs[4]:
        tab_qc(config)
    with tabs[5]:
        tab_results(config)
    with tabs[6]:
        tab_logs_export()


if __name__ == "__main__":
    main()
