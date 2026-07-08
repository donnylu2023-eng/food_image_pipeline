"""Batch place transparent food cutouts into Zero Design frames via MCP.

Workflow:
  scan cutout PNGs -> map dish_id/container_type from Excel ->
  verify Zero templates (dry_run) -> clone frame + import image (apply)
"""

from __future__ import annotations

import argparse
import base64
import csv
import json
import re
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlparse

import pandas as pd

from utils import ROOT, VALID_CONTAINERS, container_asset_path, format_dish_id, load_config, resolve_path
from zero_mcp_client import (
    DEFAULT_DESIGN_ID,
    DEFAULT_DESIGN_URL,
    DEFAULT_MCP_URL,
    DEFAULT_PAGE_ID,
    ZeroMcpClient,
    build_place_script,
    build_template_config,
    build_test_image_import_script,
    build_verify_script,
    encode_image_base64,
    upload_image_base64_to_zero,
)

LOG_FIELDS = [
    "dish_id",
    "container_type",
    "template_used",
    "rule_found",
    "shadow_found",
    "image_found",
    "placed_success",
    "final_frame_name",
    "file_name",
    "image_path",
    "reason",
    "frame_id",
]

DISH_ID_RE = re.compile(r"^(\d{4})")
DEFAULT_CUTOUT_DIR = Path("output/cutout")
DEFAULT_EXCEL = Path("data/dishes.xlsx")
DEFAULT_LOG = Path("logs/zero_place_food_images.csv")
MAX_LIST_PREVIEW = 20


@dataclass
class ZeroPlaceConfig:
    cutout_dir: Path
    excel_path: Path
    mcp_url: str
    design_id: str
    page_id: str
    design_url: str
    template_plate: str = "plate"
    template_bowl: str = "bowl"
    rule_plate: str = "plate_rule"
    rule_bowl: str = "bowl_rule"
    shadow_plate: str = "yingplate"
    shadow_bowl: str = "yingbowl"
    hide_rule_after_place: bool = False
    image_import_method: str = "base64"
    image_base_url: str = "http://127.0.0.1:8765"
    image_server_port: int = 8765
    frame_gap_x: int = 40
    plate_expand_left: float = 3.0
    plate_expand_right: float = 3.0
    plate_expand_top: float = 3.0
    plate_expand_bottom: float = 3.0
    bowl_expand_left: float = 6.0
    bowl_expand_right: float = 6.0
    bowl_expand_top: float = 18.0
    bowl_expand_bottom: float = 18.0
    bowl_alpha_threshold: int = 8
    bowl_alpha_bbox_correction_left: float = 25.0
    bowl_alpha_bbox_correction_right: float = 25.0
    bowl_alpha_bbox_correction_top: float = 16.0
    bowl_alpha_bbox_correction_bottom: float = 16.0
    bowl_align_lr_expand: float = 22.0
    overwrite: bool = False
    dish_ids: set[str] | None = None
    image_preference: str = "food_cutout"
    hide_template_ceramic: bool = False


@dataclass
class PlacementJob:
    file_name: str
    file_path: Path
    dish_id: str
    container_type: str
    template_name: str
    rule_name: str
    shadow_name: str
    duplicate_warning: str = ""


@dataclass
class DataSourceReport:
    png_count: int
    png_unique_dish_ids: int
    excel_row_count: int
    excel_plate_count: int
    excel_bowl_count: int
    images_without_excel: list[str]
    excel_without_image: list[str]
    unparseable_filenames: list[str]
    duplicate_cutouts: dict[str, list[str]]

    @property
    def data_ok(self) -> bool:
        return not self.images_without_excel and not self.unparseable_filenames


@dataclass
class RunSummary:
    total: int = 0
    success: int = 0
    failed: int = 0
    skipped: int = 0
    failed_dish_ids: list[str] = field(default_factory=list)
    zero_ok: bool = False
    data_ok: bool = False


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Batch place cutout PNGs into Zero Design template frames via MCP."
    )
    parser.add_argument(
        "--mode",
        choices=("dry_run", "apply"),
        default="dry_run",
        help="dry_run validates and prints planned actions; apply writes to Zero.",
    )
    parser.add_argument("--cutout-dir", default=str(DEFAULT_CUTOUT_DIR))
    parser.add_argument("--excel-path", default=str(DEFAULT_EXCEL))
    parser.add_argument("--mcp-url", default="")
    parser.add_argument(
        "--design-id",
        default="",
        help=f"Relay design file key (default: {DEFAULT_DESIGN_ID}).",
    )
    parser.add_argument(
        "--page-id",
        default="",
        help=f"Relay page node id (default: {DEFAULT_PAGE_ID}).",
    )
    parser.add_argument(
        "--design-url",
        default="",
        help=f"Target Relay design URL (default: {DEFAULT_DESIGN_URL.replace('%', '%%')}).",
    )
    parser.add_argument("--template-plate", default="plate")
    parser.add_argument("--template-bowl", default="bowl")
    parser.add_argument("--rule-plate", default="plate_rule")
    parser.add_argument("--rule-bowl", default="bowl_rule")
    parser.add_argument("--shadow-plate", default="yingplate")
    parser.add_argument("--shadow-bowl", default="yingbowl")
    parser.add_argument("--hide-rule-after-place", action="store_true")
    parser.add_argument(
        "--image-import-method",
        choices=("base64", "url", "auto"),
        default="base64",
        help="How to import PNG into Zero: base64 (default, local upload), url (HTTP), auto (base64 then url).",
    )
    parser.add_argument("--image-base-url", default="")
    parser.add_argument("--image-server-port", type=int, default=8765)
    parser.add_argument("--frame-gap-x", type=int, default=40)
    parser.add_argument("--plate-expand-left", type=float, default=None)
    parser.add_argument("--plate-expand-right", type=float, default=None)
    parser.add_argument("--plate-expand-top", type=float, default=None)
    parser.add_argument("--plate-expand-bottom", type=float, default=None)
    parser.add_argument("--bowl-expand-left", type=float, default=None)
    parser.add_argument("--bowl-expand-right", type=float, default=None)
    parser.add_argument("--bowl-expand-top", type=float, default=None)
    parser.add_argument("--bowl-expand-bottom", type=float, default=None)
    parser.add_argument("--bowl-alpha-threshold", type=int, default=None)
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--dish-id", action="append", default=[])
    parser.add_argument("--start-id", default="")
    parser.add_argument("--end-id", default="")
    parser.add_argument("--skip-zero-check", action="store_true")
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Print per-dish placement plan during dry_run.",
    )
    parser.add_argument(
        "--image-preference",
        choices=("food_cutout", "full_image", "plate_cutout"),
        default="",
        help="food_cutout: *_food.png; full_image: candidates; plate_cutout: *_cutout.png.",
    )
    parser.add_argument(
        "--hide-template-ceramic",
        action="store_true",
        help="Hide template plate/bowl ceramic layer after place (use with full_image + Zero cutout).",
    )
    return parser.parse_args()


def build_target_id_filter(args: argparse.Namespace) -> set[str] | None:
    target_ids: set[str] = set()
    for value in args.dish_id:
        if str(value).strip():
            target_ids.add(format_dish_id(value))
    if args.start_id.strip() or args.end_id.strip():
        if not args.start_id.strip() or not args.end_id.strip():
            raise ValueError("--start-id and --end-id must be used together")
        start = int(format_dish_id(args.start_id))
        end = int(format_dish_id(args.end_id))
        if end < start:
            start, end = end, start
        for value in range(start, end + 1):
            target_ids.add(format_dish_id(value))
    return target_ids or None


def parse_design_url(url: str) -> tuple[str, str]:
    parsed = urlparse(url.strip())
    query = parse_qs(parsed.query)
    design_id = str(query.get("id", [""])[0]).strip()
    page_id = unquote(str(query.get("page_id", [""])[0]).strip())
    if not design_id:
        raise ValueError(f"design-url missing id parameter: {url}")
    if not page_id:
        raise ValueError(f"design-url missing page_id parameter: {url}")
    return design_id, page_id


def config_from_args(args: argparse.Namespace) -> ZeroPlaceConfig:
    cfg = load_config()
    zero_cfg = cfg.get("zero") or {}

    dish_ids = build_target_id_filter(args)

    def pick(name: str, arg_value: str, default: str = "") -> str:
        if str(arg_value).strip():
            return str(arg_value).strip()
        return str(zero_cfg.get(name, default)).strip()

    def expand_float(arg_value: float | None, key: str, default: float) -> float:
        if arg_value is not None:
            return float(arg_value)
        return float(zero_cfg.get(key, default))

    design_url = pick("design_url", args.design_url, DEFAULT_DESIGN_URL)
    design_id = pick("design_id", args.design_id, DEFAULT_DESIGN_ID)
    page_id = pick("page_id", args.page_id, DEFAULT_PAGE_ID)
    if design_url:
        parsed_design_id, parsed_page_id = parse_design_url(design_url)
        if parsed_design_id:
            design_id = parsed_design_id
        if parsed_page_id:
            page_id = parsed_page_id

    image_preference = str(
        args.image_preference
        or zero_cfg.get("place_image_preference", "food_cutout")
    ).strip().lower()
    if image_preference not in ("food_cutout", "full_image", "plate_cutout"):
        image_preference = "food_cutout"
    hide_template_ceramic = bool(
        args.hide_template_ceramic
        or zero_cfg.get("hide_template_ceramic", False)
    )

    return ZeroPlaceConfig(
        cutout_dir=resolve_path(args.cutout_dir or zero_cfg.get("cutout_dir", DEFAULT_CUTOUT_DIR)),
        excel_path=resolve_path(args.excel_path),
        mcp_url=pick("mcp_url", args.mcp_url, DEFAULT_MCP_URL),
        design_id=design_id,
        page_id=page_id,
        design_url=design_url,
        template_plate=args.template_plate or zero_cfg.get("template_plate", "plate"),
        template_bowl=args.template_bowl or zero_cfg.get("template_bowl", "bowl"),
        rule_plate=args.rule_plate or zero_cfg.get("rule_plate", "plate_rule"),
        rule_bowl=args.rule_bowl or zero_cfg.get("rule_bowl", "bowl_rule"),
        shadow_plate=args.shadow_plate or zero_cfg.get("shadow_plate", "yingplate"),
        shadow_bowl=args.shadow_bowl or zero_cfg.get("shadow_bowl", "yingbowl"),
        hide_rule_after_place=args.hide_rule_after_place or bool(zero_cfg.get("hide_rule_after_place", False)),
        image_import_method=(
            args.image_import_method
            or str(zero_cfg.get("image_import_method", "base64")).strip().lower()
        ),
        image_base_url=pick("image_base_url", args.image_base_url, "http://127.0.0.1:8765").rstrip("/"),
        image_server_port=args.image_server_port or int(zero_cfg.get("image_server_port", 8765)),
        frame_gap_x=args.frame_gap_x or int(zero_cfg.get("frame_gap_x", 40)),
        plate_expand_left=expand_float(args.plate_expand_left, "plate_expand_left", 3.0),
        plate_expand_right=expand_float(args.plate_expand_right, "plate_expand_right", 3.0),
        plate_expand_top=expand_float(args.plate_expand_top, "plate_expand_top", 3.0),
        plate_expand_bottom=expand_float(args.plate_expand_bottom, "plate_expand_bottom", 3.0),
        bowl_expand_left=expand_float(args.bowl_expand_left, "bowl_expand_left", 6.0),
        bowl_expand_right=expand_float(args.bowl_expand_right, "bowl_expand_right", 6.0),
        bowl_expand_top=expand_float(args.bowl_expand_top, "bowl_expand_top", 18.0),
        bowl_expand_bottom=expand_float(args.bowl_expand_bottom, "bowl_expand_bottom", 18.0),
        bowl_alpha_threshold=int(
            args.bowl_alpha_threshold
            if args.bowl_alpha_threshold is not None
            else zero_cfg.get("bowl_alpha_threshold", 8)
        ),
        bowl_alpha_bbox_correction_left=expand_float(
            None, "bowl_alpha_bbox_correction_left", 25.0
        ),
        bowl_alpha_bbox_correction_right=expand_float(
            None, "bowl_alpha_bbox_correction_right", 25.0
        ),
        bowl_alpha_bbox_correction_top=expand_float(
            None, "bowl_alpha_bbox_correction_top", 16.0
        ),
        bowl_alpha_bbox_correction_bottom=expand_float(
            None, "bowl_alpha_bbox_correction_bottom", 16.0
        ),
        bowl_align_lr_expand=expand_float(None, "bowl_align_lr_expand", 22.0),
        overwrite=args.overwrite,
        dish_ids=dish_ids,
        image_preference=image_preference,
        hide_template_ceramic=hide_template_ceramic,
    )


def expand_insets_for_job(job: PlacementJob, config: ZeroPlaceConfig) -> dict[str, float]:
    if job.container_type == "plate":
        return {
            "left": config.plate_expand_left,
            "right": config.plate_expand_right,
            "top": config.plate_expand_top,
            "bottom": config.plate_expand_bottom,
        }
    return {
        "left": config.bowl_expand_left,
        "right": config.bowl_expand_right,
        "top": config.bowl_expand_top,
        "bottom": config.bowl_expand_bottom,
    }


def bowl_correction_insets(config: ZeroPlaceConfig) -> dict[str, float]:
    return {
        "left": config.bowl_alpha_bbox_correction_left,
        "right": config.bowl_alpha_bbox_correction_right,
        "top": config.bowl_alpha_bbox_correction_top,
        "bottom": config.bowl_alpha_bbox_correction_bottom,
    }


def expand_bowl_bbox_lr(align_rect: dict[str, Any], lr_expand_px: float) -> dict[str, float]:
    px = float(lr_expand_px or 0)
    return {
        "x": float(align_rect["x"]) - px,
        "y": float(align_rect["y"]),
        "width": float(align_rect["width"]) + px * 2,
        "height": float(align_rect["height"]),
    }


def compute_corrected_rect(
    expanded_rect: dict[str, Any],
    correction_insets: dict[str, float],
) -> dict[str, float]:
    left = float(correction_insets.get("left") or 0)
    right = float(correction_insets.get("right") or 0)
    top = float(correction_insets.get("top") or 0)
    bottom = float(correction_insets.get("bottom") or 0)
    return {
        "x": float(expanded_rect["x"]) + left,
        "y": float(expanded_rect["y"]) + top,
        "width": float(expanded_rect["width"]) - left - right,
        "height": float(expanded_rect["height"]) - top - bottom,
    }


def compute_alpha_bbox_food_rect(
    align_rect: dict[str, float],
    alpha_info: dict[str, Any],
) -> tuple[dict[str, float], float, float]:
    ax = float(alpha_info["x"])
    ay = float(alpha_info["y"])
    aw = float(alpha_info["width"])
    ah = float(alpha_info["height"])
    image_width = float(alpha_info["image_width"])
    image_height = float(alpha_info["image_height"])
    final_x = float(align_rect["x"])
    final_y = float(align_rect["y"])
    final_w = float(align_rect["width"])
    final_h = float(align_rect["height"])
    scale_x = final_w / aw
    scale_y = final_h / ah
    food_rect = {
        "x": final_x - ax * scale_x,
        "y": final_y - ay * scale_y,
        "width": image_width * scale_x,
        "height": image_height * scale_y,
    }
    return food_rect, scale_x, scale_y


def compute_expanded_rect(rule: dict[str, Any], insets: dict[str, float]) -> dict[str, float]:
    left = float(insets.get("left") or 0)
    right = float(insets.get("right") or 0)
    top = float(insets.get("top") or 0)
    bottom = float(insets.get("bottom") or 0)
    return {
        "x": float(rule["x"]) - left,
        "y": float(rule["y"]) - top,
        "width": float(rule["width"]) + left + right,
        "height": float(rule["height"]) + top + bottom,
    }


def format_rect(rect: dict[str, Any] | None) -> str:
    if not rect:
        return "(unknown)"
    return (
        f"x={rect.get('x')} y={rect.get('y')} "
        f"w={rect.get('width')} h={rect.get('height')}"
    )


def format_expand_insets(insets: dict[str, Any] | None) -> str:
    if not insets:
        return "(unknown)"
    return (
        f"left={insets.get('left')} right={insets.get('right')} "
        f"top={insets.get('top')} bottom={insets.get('bottom')}"
    )


def print_zero_rounding_note(expanded: dict[str, Any] | None, food: dict[str, Any] | None) -> None:
    if not expanded or not food:
        return
    diffs: list[str] = []
    for key in ("x", "y", "width", "height"):
        planned = expanded.get(key)
        actual = food.get(key)
        if planned is None or actual is None:
            continue
        if float(planned) != float(actual):
            diffs.append(f"{key}: planned={planned} actual={actual}")
    if diffs:
        print(f"  zero_rounding: {'; '.join(diffs)}", flush=True)
    else:
        print("  zero_rounding: none (Zero kept planned x/y/w/h)", flush=True)


def _keep_largest_component(mask: Any) -> Any:
    import cv2
    import numpy as np

    num_labels, labels, stats, _ = cv2.connectedComponentsWithStats(mask, connectivity=8)
    if num_labels <= 1:
        return mask
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    return (labels == largest).astype(np.uint8) * 255


def _white_distance_map(rgb: Any) -> Any:
    import numpy as np

    white = np.array([255, 255, 255], dtype=np.float32)
    return np.linalg.norm(rgb.astype(np.float32) - white, axis=2)


def detect_bowl_container_bbox(
    image_path: Path,
    *,
    template_path: Path | None = None,
    alpha_threshold: int = 8,
) -> dict[str, Any]:
    """Detect bowl outer ceramic contour bbox, excluding food and shadow."""
    import cv2
    import numpy as np
    from PIL import Image

    img = Image.open(image_path).convert("RGBA")
    image_width, image_height = img.size
    rgba = np.array(img)
    rgb = rgba[:, :, :3]
    alpha = rgba[:, :, 3]

    alpha_mask = (alpha > alpha_threshold).astype(np.uint8) * 255
    if cv2.countNonZero(alpha_mask) == 0:
        return {
            "found": False,
            "image_width": image_width,
            "image_height": image_height,
            "warning": "alpha_bbox_not_found",
        }

    if template_path is None:
        template_path = resolve_path(container_asset_path(load_config(), "bowl"))

    template_bgr = cv2.imread(str(template_path))
    if template_bgr is None:
        return {
            "found": False,
            "image_width": image_width,
            "image_height": image_height,
            "warning": "bowl_template_not_found",
        }

    template_rgb = cv2.cvtColor(template_bgr, cv2.COLOR_BGR2RGB)
    template_rgb = cv2.resize(
        template_rgb,
        (image_width, image_height),
        interpolation=cv2.INTER_LINEAR,
    )

    dist_tpl = _white_distance_map(template_rgb)
    is_black = np.all(template_rgb < 30, axis=2)
    container_tpl = ((dist_tpl > 12) & (~is_black)).astype(np.uint8) * 255

    diff_gray = cv2.cvtColor(cv2.absdiff(rgb, template_rgb), cv2.COLOR_RGB2GRAY)
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)

    food_mask = ((diff_gray > 22) & (alpha_mask > 0)).astype(np.uint8) * 255
    erode_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (35, 35))
    food_core = cv2.erode(food_mask, erode_kernel, iterations=2)

    ceramic_mask = (
        (alpha > alpha_threshold) & (diff_gray <= 24) & (gray >= 55)
    ).astype(np.uint8) * 255
    bowl_mask = cv2.bitwise_or(
        ceramic_mask,
        cv2.bitwise_and(alpha_mask, cv2.bitwise_not(food_core)),
    )
    bowl_mask = cv2.bitwise_and(bowl_mask, container_tpl)
    bowl_mask[gray < 45] = 0

    close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    bowl_mask = cv2.morphologyEx(bowl_mask, cv2.MORPH_CLOSE, close_kernel, iterations=2)
    bowl_mask = _keep_largest_component(bowl_mask)

    if cv2.countNonZero(bowl_mask) < 100:
        bowl_mask = cv2.bitwise_and(alpha_mask, container_tpl)
        bowl_mask = _keep_largest_component(bowl_mask)

    if cv2.countNonZero(bowl_mask) == 0:
        return {
            "found": False,
            "image_width": image_width,
            "image_height": image_height,
            "warning": "bowl_bbox_not_found",
        }

    x, y, bw, bh = cv2.boundingRect(bowl_mask)
    if bw <= 0 or bh <= 0:
        return {
            "found": False,
            "image_width": image_width,
            "image_height": image_height,
            "warning": "bowl_bbox_not_found",
        }

    return {
        "found": True,
        "image_width": image_width,
        "image_height": image_height,
        "x": int(x),
        "y": int(y),
        "width": int(bw),
        "height": int(bh),
        "method": "template_ceramic_diff",
    }


def compute_bowl_container_contour_placement(
    rule_rect: dict[str, Any],
    bowl_bbox: dict[str, Any],
) -> dict[str, Any]:
    bx = float(bowl_bbox["x"])
    by = float(bowl_bbox["y"])
    bw = float(bowl_bbox["width"])
    bh = float(bowl_bbox["height"])
    rx = float(rule_rect["x"])
    ry = float(rule_rect["y"])
    rw = float(rule_rect["width"])
    rh = float(rule_rect["height"])
    image_width = float(bowl_bbox["image_width"])
    image_height = float(bowl_bbox["image_height"])

    scale_x = rw / bw
    scale_y = rh / bh
    placed_rect = {
        "x": rx - bx * scale_x,
        "y": ry - by * scale_y,
        "width": image_width * scale_x,
        "height": image_height * scale_y,
    }
    return {
        "scale_x": scale_x,
        "scale_y": scale_y,
        "placed_rect": placed_rect,
    }


def compute_alpha_bbox(image_path: Path, threshold: int = 8) -> dict[str, Any]:
    from PIL import Image

    img = Image.open(image_path).convert("RGBA")
    image_width, image_height = img.size
    alpha = img.getchannel("A")
    mask = alpha.point(lambda value: 255 if value > threshold else 0)
    bbox = mask.getbbox()
    if bbox is None:
        return {
            "found": False,
            "image_width": image_width,
            "image_height": image_height,
            "threshold": threshold,
        }
    left, top, right, bottom = bbox
    return {
        "found": True,
        "image_width": image_width,
        "image_height": image_height,
        "threshold": threshold,
        "x": left,
        "y": top,
        "width": right - left,
        "height": bottom - top,
    }


def build_food_placement_plan(
    job: PlacementJob,
    config: ZeroPlaceConfig,
    rule_info: dict[str, Any] | None,
) -> dict[str, Any]:
    insets = expand_insets_for_job(job, config)
    plan: dict[str, Any] = {
        "container_type": job.container_type,
        "expand_insets": insets,
        "alignment_mode": "canvas_fill",
        "warning": "",
    }
    if not rule_info:
        return plan

    expanded_rect = compute_expanded_rect(rule_info, insets)
    plan["rule_rect"] = rule_info
    plan["expanded_rect"] = expanded_rect
    plan["food_rect"] = expanded_rect

    if job.container_type != "bowl":
        return plan

    bowl_bbox_info = detect_bowl_container_bbox(
        job.file_path,
        alpha_threshold=config.bowl_alpha_threshold,
    )
    plan["png_canvas"] = {
        "width": bowl_bbox_info.get("image_width"),
        "height": bowl_bbox_info.get("image_height"),
    }
    plan["bowl_bbox"] = bowl_bbox_info

    if not bowl_bbox_info.get("found"):
        plan["warning"] = bowl_bbox_info.get("warning", "bowl_bbox_not_found")
        plan["alignment_mode"] = "canvas_fill"
        plan["food_rect"] = rule_info
        return plan

    placement = compute_bowl_container_contour_placement(rule_info, bowl_bbox_info)
    plan.update(
        {
            "alignment_mode": "bowl_container_contour_align",
            "align_mode_note": "bowl container contour align mode",
            "bowl_rule": rule_info,
            "scale_x": placement["scale_x"],
            "scale_y": placement["scale_y"],
            "placed_rect": placement["placed_rect"],
            "food_rect": placement["placed_rect"],
        }
    )
    return plan


def format_alpha_bbox(alpha_info: dict[str, Any] | None) -> str:
    if not alpha_info:
        return "(not found)"
    width = alpha_info.get("width")
    height = alpha_info.get("height")
    if not width or not height:
        return "(not found)"
    return (
        f"x={alpha_info.get('x')} y={alpha_info.get('y')} "
        f"w={width} h={height}"
    )


def print_bowl_placement_verbose(plan: dict[str, Any]) -> None:
    print(f"  alignment_mode: {plan.get('alignment_mode', 'canvas_fill')}", flush=True)
    if plan.get("align_mode_note"):
        print(f"  note: {plan['align_mode_note']}", flush=True)
    if plan.get("warning"):
        print(f"  warning: {plan['warning']}", flush=True)

    if plan.get("bowl_bbox"):
        print(f"  bowl_bbox: {format_alpha_bbox(plan.get('bowl_bbox'))}", flush=True)
    if plan.get("bowl_rule"):
        print(f"  bowl_rule: {format_rect(plan.get('bowl_rule'))}", flush=True)
    elif plan.get("rule_rect"):
        print(f"  bowl_rule: {format_rect(plan.get('rule_rect'))}", flush=True)

    if plan.get("scale_x") is not None:
        print(f"  scale_x: {plan.get('scale_x')}", flush=True)
        print(f"  scale_y: {plan.get('scale_y')}", flush=True)

    placed = plan.get("placed_rect") or plan.get("food_rect")
    if placed:
        print(f"  placed_rect: {format_rect(placed)}", flush=True)


def print_alpha_placement_verbose(plan: dict[str, Any]) -> None:
    if plan.get("container_type") == "bowl":
        print_bowl_placement_verbose(plan)
        return

    print(f"  alignment_mode: {plan.get('alignment_mode', 'canvas_fill')}", flush=True)
    if plan.get("warning"):
        print(f"  warning: {plan['warning']}", flush=True)

    if plan.get("rule_rect"):
        print(f"  rule_rect: {format_rect(plan.get('rule_rect'))}", flush=True)
    if plan.get("expanded_rect"):
        print(f"  expanded_rect: {format_rect(plan.get('expanded_rect'))}", flush=True)

    png_canvas = plan.get("png_canvas")
    if png_canvas:
        print(
            f"  png_canvas: w={png_canvas.get('width')} h={png_canvas.get('height')}",
            flush=True,
        )
    if "alpha_threshold" in plan:
        print(f"  alpha_threshold: {plan.get('alpha_threshold')}", flush=True)
    if plan.get("alpha_bbox") is not None:
        print(f"  alpha_bbox: {format_alpha_bbox(plan.get('alpha_bbox'))}", flush=True)

    if plan.get("scale_x") is not None:
        print(f"  scale_x: {plan.get('scale_x')}", flush=True)
        print(f"  scale_y: {plan.get('scale_y')}", flush=True)

    if plan.get("food_rect"):
        print(f"  final_placed_rect: {format_rect(plan.get('food_rect'))}", flush=True)


def print_placement_rect_verbose(
    job: PlacementJob,
    config: ZeroPlaceConfig,
    *,
    rule_info: dict[str, Any] | None = None,
    result: dict[str, Any] | None = None,
) -> None:
    insets = expand_insets_for_job(job, config)
    if result and result.get("expandInsets"):
        insets = result["expandInsets"]

    print(f"  container_type: {job.container_type}", flush=True)
    if job.container_type != "bowl":
        print(f"  expand_insets: {format_expand_insets(insets)}", flush=True)

    if result:
        rule = result.get("ruleRect") or result.get("rule")
        food = result.get("food")
        planned_food = result.get("plannedFoodRect") or result.get("placedRect")
        alignment_mode = result.get("alignmentMode", "canvas_fill")
        print(f"  alignment_mode: {alignment_mode}", flush=True)
        if alignment_mode == "bowl_container_contour_align":
            print("  note: bowl container contour align mode", flush=True)
        if result.get("warning"):
            print(f"  warning: {result.get('warning')}", flush=True)
        if result.get("imageWidth") and result.get("imageHeight"):
            print(
                f"  png_canvas: w={result.get('imageWidth')} h={result.get('imageHeight')}",
                flush=True,
            )
        if result.get("bowlBbox"):
            print(f"  bowl_bbox: {format_alpha_bbox(result.get('bowlBbox'))}", flush=True)
        if rule:
            print(f"  bowl_rule: {format_rect(rule)}", flush=True)
        if result.get("scaleX") is not None:
            print(f"  scale_x: {result.get('scaleX')}", flush=True)
            print(f"  scale_y: {result.get('scaleY')}", flush=True)
        if job.container_type == "plate":
            print(f"  expanded_rect: {format_rect(result.get('expandedRect'))}", flush=True)
        print(f"  placed_rect (planned): {format_rect(planned_food)}", flush=True)
        print(f"  placed_rect (actual): {format_rect(food)}", flush=True)
        print_zero_rounding_note(planned_food, food)
        return

    plan = build_food_placement_plan(job, config, rule_info)
    print_alpha_placement_verbose(plan)
    if not rule_info:
        print("  rule_rect: (unavailable in dry_run without Zero MCP rule lookup)", flush=True)


def choose_cutout_file(paths: list[Path], *, preference: str = "food_cutout") -> Path:
    """Pick PNG per dish_id; preference controls *_food vs full candidate selection."""

    def rank(path: Path) -> tuple[int, str]:
        stem = path.stem.lower()
        if preference == "plate_cutout":
            if "_cutout" in stem:
                return (0, path.name)
            if stem.endswith("_food"):
                return (9, path.name)
            return (1, path.name)
        if preference == "full_image":
            if stem.endswith("_food"):
                return (9, path.name)
            if "_cutout" in stem:
                return (1, path.name)
            return (0, path.name)
        if stem.endswith("_food"):
            return (0, path.name)
        if "_cutout" in stem:
            return (1, path.name)
        return (2, path.name)

    return sorted(paths, key=rank)[0]


def parse_dish_id_from_filename(filename: str) -> str | None:
    match = DISH_ID_RE.match(Path(filename).stem)
    if not match:
        return None
    return format_dish_id(match.group(1))


def load_container_map(excel_path: Path) -> dict[str, str]:
    if not excel_path.exists():
        raise FileNotFoundError(f"Excel not found: {excel_path}")
    df = pd.read_excel(excel_path)
    for column in ("dish_id", "container_type"):
        if column not in df.columns:
            raise ValueError(f"{excel_path} missing required column: {column}")
    mapping: dict[str, str] = {}
    for _, row in df.iterrows():
        dish_id = format_dish_id(row["dish_id"])
        container_type = str(row["container_type"]).strip().lower()
        if not container_type:
            raise ValueError(f"dish {dish_id}: container_type is empty")
        if container_type not in VALID_CONTAINERS:
            raise ValueError(f"dish {dish_id}: invalid container_type '{container_type}'")
        mapping[dish_id] = container_type
    return mapping


def analyze_data_sources(config: ZeroPlaceConfig) -> DataSourceReport:
    if not config.cutout_dir.exists():
        raise FileNotFoundError(f"Cutout directory not found: {config.cutout_dir}")

    container_map = load_container_map(config.excel_path)
    png_files = sorted(config.cutout_dir.glob("*.png"))
    if not png_files:
        raise FileNotFoundError(f"No PNG files found in {config.cutout_dir}")

    by_dish: dict[str, list[str]] = {}
    unparseable_filenames: list[str] = []
    for path in png_files:
        dish_id = parse_dish_id_from_filename(path.name)
        if not dish_id:
            unparseable_filenames.append(path.name)
            continue
        by_dish.setdefault(dish_id, []).append(path.name)

    image_dish_ids = set(by_dish.keys())
    excel_dish_ids = set(container_map.keys())
    images_without_excel = sorted(image_dish_ids - excel_dish_ids)
    excel_without_image = sorted(excel_dish_ids - image_dish_ids)

    duplicate_cutouts = {
        dish_id: names for dish_id, names in sorted(by_dish.items()) if len(names) > 1
    }

    plate_count = sum(1 for value in container_map.values() if value == "plate")
    bowl_count = sum(1 for value in container_map.values() if value == "bowl")

    return DataSourceReport(
        png_count=len(png_files),
        png_unique_dish_ids=len(image_dish_ids),
        excel_row_count=len(container_map),
        excel_plate_count=plate_count,
        excel_bowl_count=bowl_count,
        images_without_excel=images_without_excel,
        excel_without_image=excel_without_image,
        unparseable_filenames=unparseable_filenames,
        duplicate_cutouts=duplicate_cutouts,
    )


def scan_cutout_jobs(config: ZeroPlaceConfig) -> tuple[list[PlacementJob], list[dict[str, str]]]:
    if not config.cutout_dir.exists():
        raise FileNotFoundError(f"Cutout directory not found: {config.cutout_dir}")

    container_map = load_container_map(config.excel_path)
    png_files = sorted(config.cutout_dir.glob("*.png"))
    if not png_files:
        raise FileNotFoundError(f"No PNG files found in {config.cutout_dir}")

    by_dish: dict[str, list[Path]] = {}
    errors: list[dict[str, str]] = []

    for path in png_files:
        dish_id = parse_dish_id_from_filename(path.name)
        if not dish_id:
            errors.append(
                {
                    "file_name": path.name,
                    "dish_id": "",
                    "status": "failed",
                    "reason": "cannot_parse_dish_id",
                }
            )
            continue
        if config.dish_ids is not None and dish_id not in config.dish_ids:
            continue
        by_dish.setdefault(dish_id, []).append(path)

    jobs: list[PlacementJob] = []
    for dish_id in sorted(by_dish.keys()):
        paths = sorted(by_dish[dish_id], key=lambda p: p.name)
        if config.image_preference == "full_image":
            paths = [p for p in paths if not p.stem.lower().endswith("_food")]
        elif config.image_preference == "plate_cutout":
            cutout_paths = [p for p in paths if "_cutout" in p.stem.lower()]
            if cutout_paths:
                paths = cutout_paths
        if not paths:
            errors.append(
                {
                    "file_name": "",
                    "dish_id": dish_id,
                    "status": "failed",
                    "reason": "no_matching_image_for_preference",
                }
            )
            continue
        chosen = choose_cutout_file(paths, preference=config.image_preference)
        duplicate_warning = ""
        if len(paths) > 1:
            duplicate_warning = f"multiple_cutouts_using:{chosen.name}"

        container_type = container_map.get(dish_id)
        if container_type is None:
            errors.append(
                {
                    "file_name": chosen.name,
                    "dish_id": dish_id,
                    "status": "failed",
                    "reason": "dish_id_not_in_excel",
                }
            )
            continue

        if container_type == "plate":
            template_name = config.template_plate
            rule_name = config.rule_plate
            shadow_name = config.shadow_plate
        else:
            template_name = config.template_bowl
            rule_name = config.rule_bowl
            shadow_name = config.shadow_bowl

        jobs.append(
            PlacementJob(
                file_name=chosen.name,
                file_path=chosen,
                dish_id=dish_id,
                container_type=container_type,
                template_name=template_name,
                rule_name=rule_name,
                shadow_name=shadow_name,
                duplicate_warning=duplicate_warning,
            )
        )

    return jobs, errors


def print_id_list(title: str, ids: list[str]) -> None:
    if not ids:
        print(f"  {title}: (none)")
        return
    preview = ", ".join(ids[:MAX_LIST_PREVIEW])
    suffix = f" ... (+{len(ids) - MAX_LIST_PREVIEW} more)" if len(ids) > MAX_LIST_PREVIEW else ""
    print(f"  {title} ({len(ids)}): {preview}{suffix}")


def print_data_source_report(report: DataSourceReport) -> None:
    print("=== Local data check ===")
    print(f"  output/cutout PNG files: {report.png_count}")
    print(f"  unique dish_ids from PNG filenames: {report.png_unique_dish_ids}")
    print(f"  data/dishes.xlsx rows: {report.excel_row_count}")
    print(f"  Excel container_type plate: {report.excel_plate_count}")
    print(f"  Excel container_type bowl: {report.excel_bowl_count}")
    print_id_list("PNG dish_ids missing in Excel", report.images_without_excel)
    print_id_list("Excel dish_ids missing PNG", report.excel_without_image)
    print_id_list("Unparseable PNG filenames", report.unparseable_filenames)
    if report.duplicate_cutouts:
        print(f"  duplicate cutouts for same dish_id: {len(report.duplicate_cutouts)} dish_id(s)")
        for dish_id, names in list(report.duplicate_cutouts.items())[:5]:
            print(f"    - {dish_id}: {names[0]} (+{len(names) - 1} more)")
        if len(report.duplicate_cutouts) > 5:
            print(f"    ... (+{len(report.duplicate_cutouts) - 5} more dish_ids)")
    else:
        print("  duplicate cutouts for same dish_id: (none)")
    status = "OK" if report.data_ok else "FAILED"
    print(f"  data check: {status}")


ZERO_NODE_CHECKS = (
    ("plate", ("plate", "frame")),
    ("bowl", ("bowl", "frame")),
    ("plate/plate_rule", ("plate", "rule")),
    ("plate/yingplate", ("plate", "shadow")),
    ("bowl/bowl_rule", ("bowl", "rule")),
    ("bowl/yingbowl", ("bowl", "shadow")),
)

MCP_CAPABILITIES = (
    "use_design_script: switch page, read node tree, clone frame, import image, resize/rename nodes",
    "get_design_metadata: lightweight node structure XML",
    "get_design_context / get_screenshot / export_image: read design content",
)


def _nested_get(data: Any, *keys: str) -> Any:
    current = data
    for key in keys:
        if not isinstance(current, dict):
            return None
        current = current.get(key)
    return current


def normalize_zero_verify_result(verify: Any) -> dict[str, Any]:
    if not isinstance(verify, dict):
        raise RuntimeError(f"Unexpected Zero MCP verify payload type: {type(verify).__name__}")

    templates = verify.get("templates")
    if not isinstance(templates, dict):
        templates = {}
        found = verify.get("found")
        if isinstance(found, dict):
            templates = {
                "plate": {
                    "frame": found.get("plate"),
                    "rule": found.get("plate_rule"),
                    "shadow": found.get("yingplate"),
                },
                "bowl": {
                    "frame": found.get("bowl"),
                    "rule": found.get("bowl_rule"),
                    "shadow": found.get("yingbowl"),
                },
            }

    node_status: dict[str, bool] = {}
    for label, path in ZERO_NODE_CHECKS:
        node_status[label] = bool(_nested_get(templates, path[0], path[1]))

    missing = [label for label, ok in node_status.items() if not ok]
    if not missing and isinstance(verify.get("missing"), list):
        missing = [str(item) for item in verify["missing"]]

    return {
        **verify,
        "templates": templates,
        "node_status": node_status,
        "missing": missing,
        "ok": bool(verify.get("ok")) and not missing,
    }


def print_mcp_failure(exc: Exception, config: ZeroPlaceConfig) -> None:
    print("=== Zero design page check ===", flush=True)
    print(f"  target design: {config.design_url}", flush=True)
    print(f"  design_id: {config.design_id}", flush=True)
    print(f"  page_id: {config.page_id}", flush=True)
    print(f"  mcp_url: {config.mcp_url}", flush=True)
    print(f"  ERROR: Zero MCP check failed: {exc}", flush=True)
    print("  Zero MCP supported operations:", flush=True)
    for item in MCP_CAPABILITIES:
        print(f"    - {item}", flush=True)
    print("  Node check results:", flush=True)
    for label, _ in ZERO_NODE_CHECKS:
        print(f"    - {label}: missing (MCP unavailable)", flush=True)
    print("  CONCLUSION: dry_run FAILED — Zero MCP could not read target page nodes", flush=True)


def print_zero_verify_report(verify: dict[str, Any], *, verbose: bool = False) -> bool:
    normalized = normalize_zero_verify_result(verify)

    print("=== Zero design page check ===", flush=True)
    print(f"  design fileKey: {normalized.get('actualFileKey', '(unknown)')}", flush=True)
    print(f"  page: {normalized.get('pageName')} ({normalized.get('pageId')})", flush=True)
    print("  MCP node check results:", flush=True)

    templates = normalized.get("templates") or {}
    for label, path in ZERO_NODE_CHECKS:
        node = _nested_get(templates, path[0], path[1])
        status = "found" if node else "missing"
        print(f"    - {label}: {status}", flush=True)
        if node and isinstance(node, dict):
            node_type = node.get("type", "?")
            width = node.get("width", "?")
            height = node.get("height", "?")
            x = node.get("x", "?")
            y = node.get("y", "?")
            print(f"        type={node_type} size={width}x{height} pos=({x}, {y})", flush=True)

    if verbose:
        print("\n  === Template node trees ===", flush=True)
        for key in ("plate", "bowl"):
            tree = _nested_get(templates, key, "tree")
            print(f"  --- {key} ---", flush=True)
            if tree:
                print(json.dumps(tree, ensure_ascii=False, indent=2), flush=True)
            else:
                print("    (template tree unavailable)", flush=True)

    zero_ok = bool(normalized.get("ok"))
    missing = normalized.get("missing") or []
    if normalized.get("error"):
        print(f"  MCP error: {normalized['error']}", flush=True)
    if zero_ok:
        print("  CONCLUSION: dry_run PASSED — Zero template nodes ready, can apply", flush=True)
    else:
        print(
            f"  CONCLUSION: dry_run FAILED — missing nodes or MCP verify error: {missing}",
            flush=True,
        )
    return zero_ok


def run_zero_page_check(config: ZeroPlaceConfig, *, verbose: bool = False) -> tuple[bool, dict[str, Any] | None]:
    client = ZeroMcpClient(url=config.mcp_url)
    try:
        verify = verify_zero_canvas(client, config)
    except Exception as exc:
        print_mcp_failure(exc, config)
        return False, None
    zero_ok = print_zero_verify_report(verify, verbose=verbose)
    return zero_ok, normalize_zero_verify_result(verify)


def _template_config_for(config: ZeroPlaceConfig) -> dict[str, dict[str, str]]:
    return build_template_config(
        template_plate=config.template_plate,
        template_bowl=config.template_bowl,
        rule_plate=config.rule_plate,
        rule_bowl=config.rule_bowl,
        shadow_plate=config.shadow_plate,
        shadow_bowl=config.shadow_bowl,
    )


def image_url_for(config: ZeroPlaceConfig, file_path: Path) -> str:
    rel = file_path.resolve().relative_to(ROOT.resolve()).as_posix()
    return f"{config.image_base_url}/{rel}"


def is_localhost_url(url: str) -> bool:
    lowered = url.lower()
    return "127.0.0.1" in lowered or "localhost" in lowered


def validate_local_image_path(path: Path) -> None:
    if not path.exists():
        raise FileNotFoundError(f"local image not found: {path}")
    if not path.is_file():
        raise ValueError(f"local image is not a file: {path}")


def probe_local_url(url: str, timeout: float = 3.0) -> tuple[bool, str]:
    if not url:
        return False, "empty url"
    try:
        request = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return True, f"HTTP {response.status}"
    except Exception:
        try:
            with urllib.request.urlopen(url, timeout=timeout) as response:
                return True, f"HTTP {response.status}"
        except Exception as exc:
            return False, str(exc)


def build_image_import_payload(job: PlacementJob, config: ZeroPlaceConfig) -> dict[str, Any]:
    path = job.file_path.resolve()
    validate_local_image_path(path)
    method = config.image_import_method
    payload: dict[str, Any] = {
        "localPath": str(path),
        "servedImageUrl": "",
        "imageUrl": "",
        "imageBase64": "",
        "imageImportMethod": method,
    }
    if method in ("base64", "auto"):
        payload["imageBase64"] = encode_image_base64(path)
    if method in ("url", "auto"):
        if not config.image_base_url:
            raise ValueError(
                "image_import_method=url requires --image-base-url reachable by Zero agent-vm"
            )
        served = image_url_for(config, path)
        payload["servedImageUrl"] = served
        payload["imageUrl"] = served
        if is_localhost_url(served):
            raise ValueError(
                f"image_base_url={config.image_base_url} uses localhost; Zero agent-vm cannot fetch it. "
                "Use --image-import-method base64 (default)."
            )
    return payload


def print_verbose_image_diagnostics(job: PlacementJob, payload: dict[str, Any]) -> None:
    path = job.file_path.resolve()
    print("=== Image import diagnostics ===", flush=True)
    print(f"  selected_image_path: {path}", flush=True)
    print(f"  selected_image_file: {path.name}", flush=True)
    print(f"  local_file_exists: {path.exists()}", flush=True)
    print(f"  local_file_bytes: {path.stat().st_size if path.exists() else 0}", flush=True)
    print(
        f"  served_image_url: {payload.get('servedImageUrl') or payload.get('imageUrl') or '(none)'}",
        flush=True,
    )
    print(f"  image_import_method: {payload.get('imageImportMethod')}", flush=True)
    url = payload.get("servedImageUrl") or payload.get("imageUrl")
    if url:
        ok, detail = probe_local_url(url)
        print(f"  local_url_probe: {'OK' if ok else 'FAILED'} ({detail})", flush=True)


def prepare_image_upload_payload(
    client: ZeroMcpClient,
    job: PlacementJob,
    config: ZeroPlaceConfig,
    image_payload: dict[str, Any],
    *,
    batch_session_id: str | None = None,
    batch_session_mode: str = "continue",
) -> dict[str, Any]:
    """Upload PNG into a temporary Relay text node via chunked MCP calls."""
    if config.image_import_method not in ("base64", "auto"):
        return image_payload

    upload_node_id, chunk_count = upload_image_base64_to_zero(
        client,
        image_payload["imageBase64"],
        page_id=config.page_id,
        batch_session_id=batch_session_id,
        batch_session_mode=batch_session_mode,
    )
    uploaded = dict(image_payload)
    uploaded["uploadNodeId"] = upload_node_id
    uploaded["imageChunkCount"] = chunk_count
    uploaded.pop("imageBase64", None)
    return uploaded


def test_image_import(
    client: ZeroMcpClient,
    payload: dict[str, Any],
    *,
    cleanup_staging: bool = False,
) -> dict[str, Any]:
    script = build_test_image_import_script(
        {
            "imageBase64": payload.get("imageBase64", ""),
            "imageUrl": payload.get("imageUrl", ""),
            "imageImportMethod": payload.get("imageImportMethod", "base64"),
            "uploadNodeId": payload.get("uploadNodeId", ""),
            "cleanupStaging": cleanup_staging,
            "localPath": payload.get("localPath", ""),
            "servedImageUrl": payload.get("servedImageUrl", ""),
        }
    )
    result = client.use_design_script(script, "Test Zero image import")
    if isinstance(result, dict):
        return result
    return {"ok": False, "error": f"image_import_failed:unexpected_response:{result}"}


def print_image_import_result(result: dict[str, Any]) -> None:
    print(f"  image_import_method: {result.get('image_import_method', '(unknown)')}", flush=True)
    print(
        f"  image_import_response: {json.dumps(result.get('image_import_response'), ensure_ascii=False)}",
        flush=True,
    )
    print(
        f"  image_asset_hash: {result.get('image_asset_hash') or result.get('imageHash', '')}",
        flush=True,
    )
    print(
        f"  mcp_response: {json.dumps(result.get('mcp_response'), ensure_ascii=False)}",
        flush=True,
    )
    if not result.get("ok") and not result.get("success"):
        print(f"  image_import_error: {result.get('error')}", flush=True)
        print(f"  local_path: {result.get('local_path', '')}", flush=True)
        print(f"  image_url: {result.get('image_url', '')}", flush=True)


def format_import_failure_reason(result: dict[str, Any]) -> str:
    error = str(result.get("error", "image_import_failed"))
    local_path = result.get("local_path") or result.get("localPath") or ""
    image_url = result.get("image_url") or result.get("imageUrl") or ""
    mcp_response = result.get("mcp_response")
    parts = [error]
    if local_path:
        parts.append(f"local_path={local_path}")
    if image_url:
        parts.append(f"image_url={image_url}")
    if mcp_response is not None:
        parts.append(f"mcp_response={json.dumps(mcp_response, ensure_ascii=False)}")
    return " | ".join(parts)


class QuietHTTPRequestHandler(SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:
        return


def start_image_server(port: int) -> ThreadingHTTPServer:
    root = str(ROOT.resolve())

    class RootHTTPRequestHandler(QuietHTTPRequestHandler):
        def __init__(self, request, client_address, server) -> None:
            super().__init__(request, client_address, server, directory=root)

    server = ThreadingHTTPServer(("127.0.0.1", port), RootHTTPRequestHandler)
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def verify_zero_canvas(client: ZeroMcpClient, config: ZeroPlaceConfig) -> dict[str, Any]:
    script = build_verify_script(
        design_id=config.design_id,
        page_id=config.page_id,
        templates=_template_config_for(config),
    )
    return client.use_design_script(script, "Verify Zero template, rule and shadow nodes")


def rule_info_for_job(verify: dict[str, Any] | None, job: PlacementJob) -> dict[str, Any] | None:
    if not verify:
        return None
    templates = verify.get("templates") or {}
    return _nested_get(templates, job.container_type, "rule")


def print_job_plan(
    job: PlacementJob,
    config: ZeroPlaceConfig,
    *,
    verify: dict[str, Any] | None = None,
) -> None:
    insets = expand_insets_for_job(job, config)
    print(
        f"[PLAN] {job.file_name}: dish_id={job.dish_id} container_type={job.container_type} "
        f"template={job.template_name} rule={job.rule_name} shadow={job.shadow_name}"
    )
    print(f"       PNG found: yes ({job.file_path.name})")
    print(f"       clone '{job.template_name}' -> frame '{job.dish_id}'")
    stretch_desc = (
        "bowl container contour align to bowl_rule"
        if job.container_type == "bowl"
        else f"stretch to rule '{job.rule_name}' with expand ({format_expand_insets(insets)}, non-uniform)"
    )
    print(
        f"       {stretch_desc}, layer above '{job.shadow_name}'"
    )
    print_placement_rect_verbose(job, config, rule_info=rule_info_for_job(verify, job))
    if job.duplicate_warning:
        print(f"       warning: {job.duplicate_warning}")


def place_job_apply(
    client: ZeroMcpClient,
    job: PlacementJob,
    config: ZeroPlaceConfig,
    image_payload: dict[str, Any],
    *,
    batch_session_id: str | None = None,
) -> dict[str, Any]:
    insets = expand_insets_for_job(job, config)
    bowl_bbox_info = detect_bowl_container_bbox(
        job.file_path,
        alpha_threshold=config.bowl_alpha_threshold,
    )
    place_config = {
        "designId": config.design_id,
        "pageId": config.page_id,
        "dishId": job.dish_id,
        "containerType": job.container_type,
        "templatePlate": config.template_plate,
        "templateBowl": config.template_bowl,
        "rulePlate": config.rule_plate,
        "ruleBowl": config.rule_bowl,
        "shadowPlate": config.shadow_plate,
        "shadowBowl": config.shadow_bowl,
        "imageUrl": image_payload.get("imageUrl", ""),
        "imageBase64": image_payload.get("imageBase64", ""),
        "imageImportMethod": image_payload.get("imageImportMethod", config.image_import_method),
        "uploadNodeId": image_payload.get("uploadNodeId", ""),
        "cleanupStaging": True,
        "localPath": image_payload.get("localPath", str(job.file_path)),
        "servedImageUrl": image_payload.get("servedImageUrl", ""),
        "overwrite": config.overwrite,
        "gapX": config.frame_gap_x,
        "hideRuleAfterPlace": config.hide_rule_after_place,
        "hideTemplateCeramicAfterPlace": config.hide_template_ceramic,
        "expandLeft": insets["left"],
        "expandRight": insets["right"],
        "expandTop": insets["top"],
        "expandBottom": insets["bottom"],
        "useBowlContainerContourAlign": job.container_type == "bowl",
        "imageWidth": bowl_bbox_info.get("image_width", 0),
        "imageHeight": bowl_bbox_info.get("image_height", 0),
        "bowlBbox": (
            {
                "x": bowl_bbox_info.get("x", 0),
                "y": bowl_bbox_info.get("y", 0),
                "width": bowl_bbox_info.get("width", 0),
                "height": bowl_bbox_info.get("height", 0),
                "found": bool(bowl_bbox_info.get("found")),
            }
            if bowl_bbox_info.get("found")
            else None
        ),
    }
    script = build_place_script(place_config)
    arguments: dict[str, Any] = {
        "code": script,
        "description": f"Place cutout for dish {job.dish_id}",
    }
    if batch_session_id:
        arguments["batchSessionId"] = batch_session_id
        arguments["batchSessionMode"] = "continue"
    result = client.call_tool("use_design_script", arguments)
    from zero_mcp_client import extract_tool_json

    payload = extract_tool_json(result)
    if isinstance(payload, dict):
        return payload
    return {"success": False, "error": f"unexpected_response:{payload}"}


def result_to_log_row(job: PlacementJob, result: dict[str, Any]) -> dict[str, Any]:
    placed = bool(result.get("placed_success") or result.get("success"))
    reason = str(result.get("error", ""))
    if reason.startswith("image_import_failed") or "image_import_failed" in reason:
        reason = format_import_failure_reason(result)
    return {
        "dish_id": job.dish_id,
        "container_type": job.container_type,
        "template_used": result.get("template_used", job.template_name),
        "rule_found": str(result.get("rule_found", "")),
        "shadow_found": str(result.get("shadow_found", "")),
        "image_found": str(result.get("image_found", True)),
        "placed_success": str(placed),
        "final_frame_name": result.get("final_frame_name", job.dish_id if placed else ""),
        "file_name": job.file_name,
        "image_path": str(job.file_path),
        "reason": reason,
        "frame_id": str(result.get("frameId", "")),
    }


def error_to_log_row(err: dict[str, str]) -> dict[str, Any]:
    return {
        "dish_id": err.get("dish_id", ""),
        "container_type": err.get("container_type", ""),
        "template_used": err.get("template_name", ""),
        "rule_found": "",
        "shadow_found": "",
        "image_found": str(err.get("reason", "") != "dish_id_not_in_excel"),
        "placed_success": "False",
        "final_frame_name": "",
        "file_name": err.get("file_name", ""),
        "image_path": err.get("image_path", ""),
        "reason": err.get("reason", ""),
        "frame_id": "",
    }


def write_results_csv(rows: list[dict[str, Any]], log_path: Path) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def run_dry_run(
    jobs: list[PlacementJob],
    errors: list[dict[str, str]],
    config: ZeroPlaceConfig,
    data_report: DataSourceReport,
    *,
    skip_zero_check: bool,
    verbose: bool,
) -> RunSummary:
    summary = RunSummary(
        total=len(jobs) + len(errors),
        failed=len(errors),
        data_ok=data_report.data_ok,
    )

    print(f"Target design: {config.design_url}")
    print(f"Mode: dry_run (no changes will be made to Zero)\n")

    print_data_source_report(data_report)

    plate_jobs = sum(1 for job in jobs if job.container_type == "plate")
    bowl_jobs = sum(1 for job in jobs if job.container_type == "bowl")
    print("\n=== Placement plan ===")
    print(f"  ready jobs (PNG + Excel matched): {len(jobs)}")
    print(f"    - plate template: {plate_jobs}")
    print(f"    - bowl template: {bowl_jobs}")
    print(f"  pre-check errors: {len(errors)}")
    if errors:
        reasons: dict[str, int] = {}
        for err in errors:
            reason = err.get("reason", "unknown")
            reasons[reason] = reasons.get(reason, 0) + 1
        for reason, count in sorted(reasons.items()):
            print(f"    - {reason}: {count}")

    zero_verify: dict[str, Any] | None = None
    zero_ok = skip_zero_check
    if skip_zero_check:
        print("\n=== Zero design page check ===", flush=True)
        print("  skipped (--skip-zero-check)", flush=True)
        zero_ok = True
    else:
        print("", flush=True)
        zero_ok, zero_verify = run_zero_page_check(config, verbose=verbose)

    summary.zero_ok = zero_ok
    ready_frames = len(jobs) if data_report.data_ok else 0
    expected_frames = ready_frames if zero_ok else 0

    print("\n=== Summary ===")
    print(f"  data-ready frames (PNG + Excel matched): {ready_frames}")
    print(f"  expected frames to create on apply: {expected_frames}")
    if not zero_ok:
        print(
            "  blocked: Zero page missing required template nodes "
            "(plate/bowl + plate_rule/bowl_rule + yingplate/yingbowl)"
        )
    if not data_report.data_ok:
        print("  blocked: local data issues (unmatched PNG or unparseable filenames)")
    if zero_ok and data_report.data_ok:
        print("  dry_run: PASSED — ready for apply", flush=True)
    else:
        print("  dry_run: FAILED — fix issues above before apply", flush=True)

    if verbose and jobs:
        print("\n=== Per-dish plan ===")
        for job in jobs:
            print_job_plan(job, config, verify=zero_verify)

    if zero_ok and data_report.data_ok:
        summary.success = len(jobs)
    else:
        summary.failed += len(jobs)
        summary.failed_dish_ids.extend(job.dish_id for job in jobs)

    return summary


def run_apply(
    jobs: list[PlacementJob],
    errors: list[dict[str, str]],
    config: ZeroPlaceConfig,
    *,
    verbose: bool = False,
) -> tuple[RunSummary, list[dict[str, Any]]]:
    summary = RunSummary(total=len(jobs) + len(errors), failed=len(errors))
    rows: list[dict[str, Any]] = []

    for err in errors:
        rows.append(error_to_log_row(err))

    if not jobs:
        return summary, rows

    server: ThreadingHTTPServer | None = None
    if config.image_import_method in ("url", "auto"):
        print(
            f"Starting image server at {config.image_base_url} (port {config.image_server_port})",
            flush=True,
        )
        server = start_image_server(config.image_server_port)
    else:
        print(
            f"Image import method: {config.image_import_method} (no localhost image server needed)",
            flush=True,
        )

    print(f"Target design: {config.design_url} (page_id={config.page_id})", flush=True)

    client = ZeroMcpClient(url=config.mcp_url)
    verify = verify_zero_canvas(client, config)
    if not verify.get("ok"):
        missing = verify.get("missing") or []
        reason = f"zero_missing_nodes:{','.join(missing)}"
        print(f"[FAIL] Zero canvas check failed: {reason}", flush=True)
        for job in jobs:
            summary.failed += 1
            summary.failed_dish_ids.append(job.dish_id)
            rows.append(
                result_to_log_row(
                    job,
                    {
                        "success": False,
                        "placed_success": False,
                        "template_used": job.template_name,
                        "rule_found": False,
                        "shadow_found": False,
                        "image_found": True,
                        "error": reason,
                    },
                )
            )
        if server is not None:
            server.shutdown()
        return summary, rows

    batch_session_id = "zero-batch-place-food"
    client.call_tool(
        "use_design_script",
        {
            "code": (
                f"return {{ ready: true, designId: '{config.design_id}', "
                f"pageId: '{config.page_id}', pageName: relay.currentPage.name }};"
            ),
            "description": "Start Zero batch placement session",
            "batchSessionId": batch_session_id,
            "batchSessionMode": "start",
        },
    )

    for job in jobs:
        print(
            f"[PROC] {job.file_name}: dish_id={job.dish_id} container_type={job.container_type} "
            f"template={job.template_name} rule={job.rule_name} shadow={job.shadow_name}",
            flush=True,
        )
        if job.duplicate_warning:
            print(f"  warning: {job.duplicate_warning}", flush=True)

        try:
            image_payload = build_image_import_payload(job, config)
        except (FileNotFoundError, ValueError) as exc:
            summary.failed += 1
            summary.failed_dish_ids.append(job.dish_id)
            fail_result = {
                "success": False,
                "placed_success": False,
                "error": f"image_import_failed:{exc}",
                "local_path": str(job.file_path),
                "template_used": job.template_name,
            }
            print(f"[FAIL] {job.file_name}: {fail_result['error']}", flush=True)
            rows.append(result_to_log_row(job, fail_result))
            continue

        try:
            uploaded_payload = prepare_image_upload_payload(
                client,
                job,
                config,
                image_payload,
                batch_session_id=batch_session_id,
                batch_session_mode="continue",
            )
        except Exception as exc:
            summary.failed += 1
            summary.failed_dish_ids.append(job.dish_id)
            fail_result = {
                "success": False,
                "placed_success": False,
                "error": f"image_import_failed:{exc}",
                "local_path": str(job.file_path),
                "template_used": job.template_name,
            }
            print(f"[FAIL] {job.file_name}: {fail_result['error']}", flush=True)
            rows.append(result_to_log_row(job, fail_result))
            continue

        if verbose:
            print_verbose_image_diagnostics(job, image_payload)
            if uploaded_payload.get("imageChunkCount"):
                print(
                    f"  image_upload_chunks: {uploaded_payload.get('imageChunkCount')} "
                    f"(uploadNodeId={uploaded_payload.get('uploadNodeId')})",
                    flush=True,
                )
            import_test = test_image_import(client, uploaded_payload, cleanup_staging=False)
            print_image_import_result(import_test)
            if not import_test.get("ok"):
                summary.failed += 1
                summary.failed_dish_ids.append(job.dish_id)
                fail_result = {
                    **import_test,
                    "success": False,
                    "placed_success": False,
                    "template_used": job.template_name,
                    "error": format_import_failure_reason(import_test),
                }
                print(
                    f"[FAIL] {job.file_name}: image import test failed, skip frame placement",
                    flush=True,
                )
                rows.append(result_to_log_row(job, fail_result))
                continue

        try:
            result = place_job_apply(
                client,
                job,
                config,
                uploaded_payload,
                batch_session_id=batch_session_id,
            )
        except Exception as exc:
            result = {
                "success": False,
                "placed_success": False,
                "error": str(exc),
                "template_used": job.template_name,
                "local_path": str(job.file_path),
            }

        if verbose and result.get("image_import_method"):
            print_image_import_result(result)

        if result.get("skipped"):
            summary.skipped += 1
            print(f"[SKIP] {job.file_name}: {result.get('error', 'frame_exists')}", flush=True)
        elif result.get("success"):
            summary.success += 1
            print(
                f"[OK] {job.file_name} -> frame {job.dish_id} (id={result.get('frameId', '')})",
                flush=True,
            )
            if verbose:
                print("=== Placement rect diagnostics ===", flush=True)
                print_placement_rect_verbose(job, config, result=result)
        else:
            summary.failed += 1
            summary.failed_dish_ids.append(job.dish_id)
            print(f"[FAIL] {job.file_name}: {format_import_failure_reason(result)}", flush=True)

        rows.append(result_to_log_row(job, result))

    client.call_tool(
        "use_design_script",
        {
            "code": "return { done: true };",
            "description": "End Zero batch placement session",
            "batchSessionId": batch_session_id,
            "batchSessionMode": "end",
        },
    )
    if server is not None:
        server.shutdown()
    return summary, rows


def main() -> int:
    args = parse_args()
    config = config_from_args(args)

    try:
        data_report = analyze_data_sources(config)
        jobs, pre_errors = scan_cutout_jobs(config)
    except (FileNotFoundError, ValueError) as exc:
        print(f"[FAIL] {exc}")
        return 1

    log_path = resolve_path(DEFAULT_LOG)

    if args.mode == "dry_run":
        summary = run_dry_run(
            jobs,
            pre_errors,
            config,
            data_report,
            skip_zero_check=args.skip_zero_check,
            verbose=args.verbose,
        )
        passed = summary.zero_ok and summary.data_ok and summary.failed == len(pre_errors)
        return 0 if passed else 1

    summary, rows = run_apply(jobs, pre_errors, config, verbose=args.verbose)
    write_results_csv(rows, log_path)
    print(
        f"Apply finished: success={summary.success}, failed={summary.failed}, "
        f"skipped={summary.skipped}, total={summary.total}"
    )
    print(f"Results log: {log_path.relative_to(ROOT)}")
    if summary.failed_dish_ids:
        print(f"Failed dish_ids: {', '.join(sorted(set(summary.failed_dish_ids)))}")
    return 0 if summary.failed == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
