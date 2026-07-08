"""Cut out plate/bowl + food on transparent background.

Default method ``ai_matting`` runs AI coarse segmentation, container protect mask,
trimap matting refine, edge decontamination, shadow removal, and exports RGBA PNGs.
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

# Allow vendored dependencies (rembg/pymatting) without global installs.
_VENDORED_SITE = Path(__file__).resolve().parents[1] / "vendor" / "python"
if _VENDORED_SITE.exists():
    sys.path.insert(0, str(_VENDORED_SITE))

import cv2
import numpy as np
import pandas as pd
from PIL import Image

from utils import (
    ROOT,
    VALID_CONTAINERS,
    container_asset_path,
    format_dish_id,
    load_config,
    parse_candidate_filename,
    resolve_path,
)

CUTOUT_LOG_FIELDS = [
    "file_name",
    "dish_id",
    "container_type",
    "status",
    "method",
    "reason",
    "alpha_ratio",
    "input_path",
    "output_path",
]

METHODS = ("clean_white_bg", "template_mask", "rembg", "hybrid", "ai_matting")

BLACK_RGB_THRESHOLD = 45
CONTAINER_MASK_DISTANCE_THRESHOLD = 14
GENERATED_WHITE_DISTANCE_THRESHOLD = 12
CLOSE_KERNEL_SIZE = 9
MASK_AREA_RATIO_RANGES: dict[str, tuple[float, float]] = {
    "plate": (0.30, 0.85),
    "bowl": (0.25, 0.85),
}

DEBUG_DIR_REL = Path("debug/cutout_plate_and_food")
REVIEW_LIST_PATH = Path("logs/cutout_review_list.txt")
MIN_BBOX_SIDE_RATIO = 0.12


@dataclass
class CutoutParams:
    white_threshold: int = 248
    saturation_threshold: int = 35
    erode: int = 0
    feather: int = 1
    alpha_radius: float = 3.2
    mask_edge_smooth_px: float = 1.2
    container_dilate: int = 8
    supersample: int = 2
    defringe: bool = True
    defringe_strength: float = 0.90
    decontam_band_px: int = 0
    defringe_alpha_pull: float = 0.38
    min_island_area: int = 80
    decontam_eps: float = 0.05
    trimap_unknown_dilate: int = 4
    trimap_fg_erode: int = 2
    shadow_remove: bool = True
    shadow_strength: float = 0.85
    alpha_feather: bool = True
    alpha_shrink_px: int = 0
    alpha_feather_sigma: float = 0.0
    alpha_feather_band_px: int = 0
    min_area_ratio: float = 0.08
    max_area_ratio: float = 0.90
    mask_threshold: float = CONTAINER_MASK_DISTANCE_THRESHOLD
    container_mask_threshold: float = CONTAINER_MASK_DISTANCE_THRESHOLD
    method: str = "ai_matting"


@dataclass
class CutoutResult:
    rgba: np.ndarray | None
    alpha_mask: np.ndarray | None
    method_used: str
    alpha_ratio: float = 0.0
    error: str | None = None
    foreground_mask: np.ndarray | None = None
    container_protect_mask: np.ndarray | None = None
    coarse_mask: np.ndarray | None = None
    merged_mask: np.ndarray | None = None
    trimap: np.ndarray | None = None
    alpha_matte: np.ndarray | None = None
    cleaned_mask: np.ndarray | None = None
    edge_band: np.ndarray | None = None
    final_mask_before_feather: np.ndarray | None = None
    final_alpha: np.ndarray | None = None
    cutout_before_decontaminate: np.ndarray | None = None
    cutout_after_decontaminate: np.ndarray | None = None
    feather_artifacts: "AlphaFeatherArtifacts | None" = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class AlphaFeatherArtifacts:
    original_alpha: np.ndarray
    alpha_shrunk: np.ndarray
    alpha_blurred: np.ndarray
    edge_band: np.ndarray
    final_alpha: np.ndarray


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Cut out plate/bowl and food on transparent background."
    )
    parser.add_argument("--input-dir", required=True)
    parser.add_argument("--output-dir", required=True)
    parser.add_argument("--excel-path", default="data/dishes.xlsx")
    parser.add_argument("--dish-id", action="append", default=[])
    parser.add_argument("--dish-ids", default="")
    parser.add_argument("--start-id", default="")
    parser.add_argument("--end-id", default="")
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument(
        "--method",
        choices=METHODS,
        default="ai_matting",
        help="Cutout method (default: ai_matting).",
    )
    parser.add_argument("--white-threshold", type=int, default=248)
    parser.add_argument("--saturation-threshold", type=int, default=35)
    parser.add_argument("--erode", type=int, default=0)
    parser.add_argument("--feather", type=int, default=1)
    parser.add_argument("--alpha-radius", type=float, default=3.2)
    parser.add_argument(
        "--mask-edge-smooth-px",
        type=float,
        default=1.2,
        help="Gaussian boundary smooth on binary mask before SDF alpha (default: 1.2).",
    )
    parser.add_argument("--container-dilate", type=int, default=8)
    parser.add_argument("--supersample", type=int, default=2, choices=[1, 2])
    parser.add_argument("--defringe", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--defringe-strength", type=float, default=0.90)
    parser.add_argument(
        "--defringe-alpha-pull",
        type=float,
        default=0.38,
        help="Alpha contraction on stubborn white fringe after feather (default: 0.38).",
    )
    parser.add_argument(
        "--decontam-band-px",
        type=int,
        default=0,
        help="White-fringe edge band width; 0=auto by image size.",
    )
    parser.add_argument("--min-island-area", type=int, default=80)
    parser.add_argument("--decontam-eps", type=float, default=0.05)
    parser.add_argument("--trimap-unknown-dilate", type=int, default=4)
    parser.add_argument("--trimap-fg-erode", type=int, default=2)
    parser.add_argument(
        "--shadow-remove",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Remove soft bottom shadow (default: true).",
    )
    parser.add_argument("--shadow-strength", type=float, default=0.85)
    parser.add_argument(
        "--alpha-feather",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="Edge-only alpha shrink + Gaussian feather (default: true).",
    )
    parser.add_argument(
        "--alpha-shrink-px",
        type=int,
        default=0,
        help="Alpha erode before feather; 0=auto (1 for ~1024, 2 for ~2048).",
    )
    parser.add_argument(
        "--alpha-feather-sigma",
        type=float,
        default=0.0,
        help="Gaussian sigma for edge feather; 0=auto (1.0 / 1.5).",
    )
    parser.add_argument(
        "--alpha-feather-band-px",
        type=int,
        default=0,
        help="Edge band width for feather; 0=auto (3 / 5).",
    )
    parser.add_argument("--min-area-ratio", type=float, default=0.08)
    parser.add_argument("--max-area-ratio", type=float, default=0.90)
    parser.add_argument(
        "--mask-threshold",
        type=float,
        default=CONTAINER_MASK_DISTANCE_THRESHOLD,
        help="White-distance threshold for template_mask method.",
    )
    parser.add_argument(
        "--container-mask-threshold",
        type=float,
        default=CONTAINER_MASK_DISTANCE_THRESHOLD,
        help="White-distance threshold for container protect mask.",
    )
    parser.add_argument("--debug", action="store_true")
    return parser.parse_args()


def params_from_args(args: argparse.Namespace) -> CutoutParams:
    return CutoutParams(
        white_threshold=int(args.white_threshold),
        saturation_threshold=int(args.saturation_threshold),
        erode=int(args.erode),
        feather=int(args.feather),
        alpha_radius=float(args.alpha_radius),
        mask_edge_smooth_px=float(args.mask_edge_smooth_px),
        container_dilate=int(args.container_dilate),
        supersample=int(args.supersample),
        defringe=bool(args.defringe),
        defringe_strength=float(args.defringe_strength),
        decontam_band_px=int(args.decontam_band_px),
        defringe_alpha_pull=float(args.defringe_alpha_pull),
        min_island_area=int(args.min_island_area),
        decontam_eps=float(args.decontam_eps),
        trimap_unknown_dilate=int(args.trimap_unknown_dilate),
        trimap_fg_erode=int(args.trimap_fg_erode),
        shadow_remove=bool(args.shadow_remove),
        shadow_strength=float(args.shadow_strength),
        alpha_feather=bool(args.alpha_feather),
        alpha_shrink_px=int(args.alpha_shrink_px),
        alpha_feather_sigma=float(args.alpha_feather_sigma),
        alpha_feather_band_px=int(args.alpha_feather_band_px),
        min_area_ratio=float(args.min_area_ratio),
        max_area_ratio=float(args.max_area_ratio),
        mask_threshold=float(args.mask_threshold),
        container_mask_threshold=float(args.container_mask_threshold),
        method=str(args.method),
    )


def apply_cutout_config(
    params: CutoutParams,
    args: argparse.Namespace,
    config: dict[str, Any],
) -> CutoutParams:
    """Apply optional zero.cutout_plate_* defaults from config.yaml."""
    zero_cfg = config.get("zero") or {}
    updates: dict[str, Any] = {}
    if args.method == "ai_matting" and zero_cfg.get("cutout_plate_method"):
        updates["method"] = str(zero_cfg["cutout_plate_method"])
    if zero_cfg.get("cutout_plate_alpha_radius") is not None:
        updates["alpha_radius"] = float(zero_cfg["cutout_plate_alpha_radius"])
    if zero_cfg.get("cutout_plate_mask_edge_smooth_px") is not None:
        updates["mask_edge_smooth_px"] = float(zero_cfg["cutout_plate_mask_edge_smooth_px"])
    if zero_cfg.get("cutout_plate_feather") is not None:
        updates["feather"] = int(zero_cfg["cutout_plate_feather"])
    if zero_cfg.get("cutout_plate_defringe_strength") is not None:
        updates["defringe_strength"] = float(zero_cfg["cutout_plate_defringe_strength"])
    if zero_cfg.get("cutout_plate_defringe_alpha_pull") is not None:
        updates["defringe_alpha_pull"] = float(zero_cfg["cutout_plate_defringe_alpha_pull"])
    if zero_cfg.get("cutout_plate_decontam_band_px") is not None:
        updates["decontam_band_px"] = int(zero_cfg["cutout_plate_decontam_band_px"])
    if zero_cfg.get("cutout_plate_alpha_feather_sigma") is not None:
        updates["alpha_feather_sigma"] = float(zero_cfg["cutout_plate_alpha_feather_sigma"])
    if zero_cfg.get("cutout_plate_alpha_feather_band_px") is not None:
        updates["alpha_feather_band_px"] = int(zero_cfg["cutout_plate_alpha_feather_band_px"])
    if not updates:
        return params
    return replace(params, **updates)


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
        if container_type not in VALID_CONTAINERS:
            raise ValueError(
                f"dish {dish_id}: invalid container_type '{container_type}'"
            )
        mapping[dish_id] = container_type
    return mapping


def parse_dish_id_from_filename(filename: str) -> str | None:
    meta = parse_candidate_filename(filename)
    if meta is not None:
        return str(meta["dish_id"])
    stem = Path(filename).stem
    for suffix in ("_cutout", "_food"):
        if stem.endswith(suffix):
            stem = stem[: -len(suffix)]
    if "_" in stem:
        return format_dish_id(stem.split("_")[0])
    if stem.isdigit():
        return format_dish_id(stem)
    return None


def build_target_id_filter(args: argparse.Namespace) -> set[str] | None:
    target_ids: set[str] = set()
    for value in args.dish_id:
        if str(value).strip():
            target_ids.add(format_dish_id(value))
    if args.dish_ids.strip():
        for part in args.dish_ids.split(","):
            text = part.strip()
            if text:
                target_ids.add(format_dish_id(text))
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


def list_input_images(input_dir: Path) -> list[Path]:
    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory not found: {input_dir}")
    skip_suffixes = ("_food", "_cutout")
    return sorted(
        path
        for path in input_dir.iterdir()
        if path.is_file()
        and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
        and not any(path.stem.endswith(suffix) for suffix in skip_suffixes)
    )


def white_distance_map(rgb: np.ndarray) -> np.ndarray:
    rgb_f = rgb.astype(np.float32)
    return np.sqrt(np.sum((rgb_f - 255.0) ** 2, axis=2))


def keep_largest_component(mask: np.ndarray) -> np.ndarray:
    num_labels, labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    if num_labels <= 1:
        return mask
    best_label = max(
        range(1, num_labels),
        key=lambda label: int(stats[label, cv2.CC_STAT_AREA]),
    )
    out = np.zeros_like(mask)
    out[labels == best_label] = 255
    return out


def select_center_subject(mask: np.ndarray, *, min_area: int) -> np.ndarray:
    h, w = mask.shape[:2]
    cx, cy = w / 2.0, h / 2.0
    norm = float(max(w, h))
    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(mask, 8)
    best_label = -1
    best_score = -1.0
    for label in range(1, num_labels):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area < min_area:
            continue
        mx, my = centroids[label]
        dist = float(np.hypot(mx - cx, my - cy)) / norm
        score = float(area) * (1.0 - 0.65 * dist)
        if score > best_score:
            best_score = score
            best_label = label
    if best_label < 0:
        return keep_largest_component(mask)
    out = np.zeros_like(mask)
    out[labels == best_label] = 255
    return out


def fill_holes(mask: np.ndarray) -> np.ndarray:
    h, w = mask.shape[:2]
    filled = mask.copy()
    flood_base = filled.copy()
    flood_mask = np.zeros((h + 2, w + 2), dtype=np.uint8)
    cv2.floodFill(flood_base, flood_mask, (0, 0), 255)
    holes = cv2.bitwise_not(flood_base)
    return cv2.bitwise_or(filled, holes)


def erode_mask(mask: np.ndarray, pixels: int) -> np.ndarray:
    if pixels <= 0:
        return mask
    size = pixels * 2 + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    return cv2.erode(mask, kernel, iterations=1)


def dilate_mask(mask: np.ndarray, pixels: int) -> np.ndarray:
    if pixels <= 0:
        return mask
    size = pixels * 2 + 1
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    return cv2.dilate(mask, kernel, iterations=1)


def feather_mask_float(mask_u8: np.ndarray, radius: int) -> np.ndarray:
    if radius <= 0:
        return mask_u8.astype(np.float32)
    ksize = radius * 2 + 1
    blurred = cv2.GaussianBlur(mask_u8, (ksize, ksize), 0)
    return blurred.astype(np.float32)


def mask_area_ratio(mask: np.ndarray) -> float:
    total = mask.shape[0] * mask.shape[1]
    if total == 0:
        return 0.0
    if mask.dtype != np.uint8:
        return float(np.count_nonzero(mask > 127)) / float(total)
    return float(cv2.countNonZero(mask)) / float(total)


def find_mask_bounding_box(mask: np.ndarray) -> tuple[int, int, int, int] | None:
    points = cv2.findNonZero((mask > 127).astype(np.uint8) if mask.dtype != np.uint8 else mask)
    if points is None:
        return None
    return cv2.boundingRect(points)


def validate_alpha_mask(mask: np.ndarray, params: CutoutParams) -> str | None:
    ratio = mask_area_ratio(mask)
    if ratio > params.max_area_ratio:
        return "mask_too_large"
    if ratio < params.min_area_ratio:
        return "mask_too_small"
    bbox = find_mask_bounding_box(mask)
    if bbox is None:
        return "mask_too_small"
    _x, _y, bw, bh = bbox
    short_edge = min(mask.shape[0], mask.shape[1])
    if min(bw, bh) < int(short_edge * MIN_BBOX_SIDE_RATIO):
        return "subject_bbox_too_small"
    return None


def upscale_image(bgr: np.ndarray, scale: int) -> np.ndarray:
    if scale <= 1:
        return bgr
    h, w = bgr.shape[:2]
    return cv2.resize(bgr, (w * scale, h * scale), interpolation=cv2.INTER_LINEAR)


def downscale_alpha(alpha: np.ndarray, width: int, height: int) -> np.ndarray:
    return cv2.resize(alpha, (width, height), interpolation=cv2.INTER_LANCZOS4)


def downscale_rgba(rgba: np.ndarray, width: int, height: int) -> np.ndarray:
    rgb = cv2.resize(rgba[:, :, :3], (width, height), interpolation=cv2.INTER_LANCZOS4)
    alpha = cv2.resize(rgba[:, :, 3], (width, height), interpolation=cv2.INTER_LANCZOS4)
    out = np.zeros((height, width, 4), dtype=np.uint8)
    out[:, :, :3] = rgb
    out[:, :, 3] = alpha
    return out


def downscale_mask_nearest(mask: np.ndarray, width: int, height: int) -> np.ndarray:
    scaled = cv2.resize(mask, (width, height), interpolation=cv2.INTER_NEAREST)
    return (scaled > 127).astype(np.uint8) * 255


def build_edge_band(
    mask: np.ndarray,
    *,
    dilate_px: int = 4,
    erode_px: int = 2,
) -> np.ndarray:
    outer = dilate_mask(mask, dilate_px)
    inner = erode_mask(mask, erode_px)
    return cv2.subtract(outer, inner)

def build_trimap(
    merged_mask_u8: np.ndarray,
    *,
    fg_erode: int,
    unknown_dilate: int,
) -> np.ndarray:
    """Return uint8 trimap {0, 128, 255}."""
    merged = (merged_mask_u8 > 127).astype(np.uint8) * 255
    sure_fg = erode_mask(merged, fg_erode) if fg_erode > 0 else merged.copy()
    sure_bg = cv2.bitwise_not(
        dilate_mask(merged, unknown_dilate) if unknown_dilate > 0 else merged
    )
    trimap = np.full_like(merged, 128, dtype=np.uint8)
    trimap[sure_bg > 0] = 0
    trimap[sure_fg > 0] = 255
    return trimap


def remove_small_islands(
    mask: np.ndarray,
    *,
    min_island_area: int = 80,
    bbox_margin_ratio: float = 0.18,
) -> np.ndarray:
    """Drop tiny disconnected components far from the main subject bbox."""
    binary = (mask > 127).astype(np.uint8)
    num_labels, labels, stats, centroids = cv2.connectedComponentsWithStats(binary, 8)
    if num_labels <= 1:
        return mask

    areas = [int(stats[i, cv2.CC_STAT_AREA]) for i in range(1, num_labels)]
    main_label = 1 + int(np.argmax(areas))
    mx = int(stats[main_label, cv2.CC_STAT_LEFT])
    my = int(stats[main_label, cv2.CC_STAT_TOP])
    mw = int(stats[main_label, cv2.CC_STAT_WIDTH])
    mh = int(stats[main_label, cv2.CC_STAT_HEIGHT])
    h, w = mask.shape[:2]
    margin_x = int(mw * bbox_margin_ratio) + 12
    margin_y = int(mh * bbox_margin_ratio) + 12
    bbox_x0 = max(0, mx - margin_x)
    bbox_y0 = max(0, my - margin_y)
    bbox_x1 = min(w, mx + mw + margin_x)
    bbox_y1 = min(h, my + mh + margin_y)

    out = np.zeros_like(mask)
    for label in range(1, num_labels):
        area = int(stats[label, cv2.CC_STAT_AREA])
        cx, cy = centroids[label]
        in_bbox = bbox_x0 <= cx <= bbox_x1 and bbox_y0 <= cy <= bbox_y1
        if label == main_label:
            out[labels == label] = 255
            continue
        if area >= min_island_area and in_bbox:
            out[labels == label] = 255
    return out


def build_sdf_alpha_float(mask_u8: np.ndarray, radius: float) -> np.ndarray:
    """Signed-distance soft alpha in [0, 1]."""
    binary = (mask_u8 > 127).astype(np.uint8)
    d_in = cv2.distanceTransform(binary, cv2.DIST_L2, 5)
    d_out = cv2.distanceTransform(1 - binary, cv2.DIST_L2, 5)
    sdf = d_in - d_out
    r = max(float(radius), 0.5)
    return np.clip((sdf + r) / (2.0 * r), 0.0, 1.0)


def resolve_effective_alpha_radius(
    height: int,
    width: int,
    params: CutoutParams,
) -> float:
    """Scale SDF radius with working resolution (2048+2x supersample needs wider falloff)."""
    short_edge = min(height, width)
    scale = max(1.0, short_edge / 1024.0)
    return max(0.5, params.alpha_radius * scale)


def smooth_mask_boundary(mask_u8: np.ndarray, radius_px: float) -> np.ndarray:
    """Reduce stair-step mask edges before SDF alpha (close + soft threshold)."""
    if radius_px <= 0:
        return mask_u8
    close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5))
    closed = cv2.morphologyEx(mask_u8, cv2.MORPH_CLOSE, close_kernel, iterations=1)
    mask_f = closed.astype(np.float32) / 255.0
    ksize = int(max(3, round(radius_px * 4))) | 1
    blurred = cv2.GaussianBlur(
        mask_f,
        (ksize, ksize),
        sigmaX=radius_px,
        sigmaY=radius_px,
    )
    return (blurred >= 0.5).astype(np.uint8) * 255


def polish_alpha_edges(
    alpha: np.ndarray,
    protect_binary: np.ndarray | None,
    *,
    sigma: float = 1.0,
    band_px: int = 5,
) -> np.ndarray:
    """Light edge-only blur after downscale to remove residual pixel steps."""
    if sigma <= 0:
        return alpha
    edge_band = build_alpha_edge_band(alpha, band_px)
    ksize = int(max(3, round(sigma * 6))) | 1
    blurred = cv2.GaussianBlur(alpha, (ksize, ksize), sigmaX=sigma, sigmaY=sigma)
    out = alpha.copy()
    out[edge_band > 0] = blurred[edge_band > 0]
    if protect_binary is not None:
        out = enforce_container_alpha_floor(out, protect_binary)
    return out


def build_sdf_alpha_with_protect(
    final_binary: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
) -> np.ndarray:
    h, w = final_binary.shape[:2]
    radius = resolve_effective_alpha_radius(h, w, params)
    alpha_f = build_sdf_alpha_float(final_binary, radius)
    protect_f = protect_binary.astype(np.float32) / 255.0
    alpha_f = np.maximum(alpha_f, protect_f)

    core = container_core_mask(protect_binary)
    core_floor = 0.88
    alpha_f[core > 0] = np.maximum(alpha_f[core > 0], core_floor)

    if params.feather > 0:
        alpha_u8 = (alpha_f * 255.0).astype(np.uint8)
        alpha_f = feather_mask_float(alpha_u8, params.feather) / 255.0

    return (np.clip(alpha_f, 0.0, 1.0) * 255.0).astype(np.uint8)


def compose_rgba(rgb: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    h, w = rgb.shape[:2]
    rgba = np.zeros((h, w, 4), dtype=np.uint8)
    rgba[:, :, :3] = rgb
    rgba[:, :, 3] = alpha
    transparent = alpha == 0
    rgba[transparent, :3] = 0
    return rgba


def build_decontam_edge_band(alpha: np.ndarray, band_px: int) -> np.ndarray:
    """Edge band from alpha silhouette (covers semi-transparent fringe)."""
    fg = (alpha > 8).astype(np.uint8) * 255
    erode_px = max(1, band_px // 3)
    return build_edge_band(fg, dilate_px=band_px, erode_px=erode_px)


def resolve_decontam_band_px(
    height: int,
    width: int,
    params: CutoutParams,
    *,
    post_feather: bool,
) -> int:
    if params.decontam_band_px > 0:
        return params.decontam_band_px
    short_edge = min(height, width)
    if post_feather:
        return 12 if short_edge >= 1800 else 8
    return 10 if short_edge >= 1800 else 7


def remove_white_fringe(
    rgba: np.ndarray,
    alpha: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
    *,
    post_feather: bool = False,
) -> np.ndarray:
    """Remove white background spill on alpha edges (un-premultiply + interior spill)."""
    if not params.defringe or params.defringe_strength <= 0:
        return rgba

    out = rgba.copy()
    h, w = alpha.shape[:2]
    rgb_f = out[:, :, :3].astype(np.float32) / 255.0
    alpha_f = alpha.astype(np.float32) / 255.0
    core = container_core_mask(protect_binary)

    band_px = resolve_decontam_band_px(h, w, params, post_feather=post_feather)
    edge_band = build_decontam_edge_band(alpha, band_px)

    hsv = cv2.cvtColor(out[:, :, :3], cv2.COLOR_RGB2HSV)
    saturation = hsv[:, :, 1].astype(np.float32) / 255.0
    value = hsv[:, :, 2].astype(np.float32) / 255.0
    min_ch = np.min(rgb_f, axis=2)
    whiteness = 1.0 - np.sqrt(np.sum((rgb_f - 1.0) ** 2, axis=2) / 3.0)

    semi = (alpha_f >= 0.03) & (alpha_f <= 0.995)
    in_band = edge_band > 0
    pure_white = (min_ch >= 0.88) & (saturation <= 0.22) & (value >= 0.76)
    food_edge_white = (
        (protect_binary == 0)
        & (min_ch >= 0.76)
        & (value >= 0.68)
        & (saturation <= 0.40)
        & (whiteness >= 0.40)
    )
    rim_white = (
        (core == 0)
        & (protect_binary > 0)
        & (min_ch >= 0.91)
        & (saturation <= 0.16)
        & (value >= 0.82)
    )
    high_white = (
        (core == 0)
        & (min_ch >= 0.76)
        & (whiteness >= 0.62)
        & (saturation <= 0.32)
    )
    work = in_band & semi & (food_edge_white | rim_white | pure_white | high_white)
    if not np.any(work):
        return out

    base_strength = float(np.clip(params.defringe_strength, 0.0, 1.0))
    if post_feather:
        base_strength = min(1.0, base_strength * 1.08)
    white_score = np.clip(
        0.42 * whiteness + 0.28 * min_ch + 0.18 * value + 0.12 * (1.0 - saturation),
        0.0,
        1.0,
    )
    adaptive_strength = base_strength * (0.48 + 0.52 * white_score)
    full_replace = work & (white_score >= 0.56)

    eps = max(float(params.decontam_eps), 1e-3)
    bg = np.array([1.0, 1.0, 1.0], dtype=np.float32)
    denom = np.maximum(alpha_f, eps)
    for channel in range(3):
        current = rgb_f[:, :, channel]
        foreground = (current - (1.0 - alpha_f) * bg[channel]) / denom
        foreground = np.clip(foreground, 0.0, 1.0)
        blended = current * (1.0 - adaptive_strength) + foreground * adaptive_strength
        corrected = np.where(full_replace, foreground, blended)
        rgb_f[:, :, channel] = np.where(work, corrected, current)

    interior = cv2.erode(
        (alpha > 210).astype(np.uint8) * 255,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7)),
        iterations=2,
    )
    interior_ref = cv2.medianBlur(
        (np.clip(rgb_f, 0.0, 1.0) * 255.0).astype(np.uint8),
        5,
    ).astype(np.float32) / 255.0
    ref_hsv = cv2.cvtColor(interior_ref.astype(np.uint8), cv2.COLOR_RGB2HSV)
    ref_sat = ref_hsv[:, :, 1].astype(np.float32) / 255.0
    colored_interior = interior & (ref_sat > 0.06)
    still_white = (
        work
        & colored_interior
        & (min_ch > 0.82)
        & (saturation < 0.28)
        & (value > 0.72)
    )
    spill_strength = min(1.0, base_strength * 0.72)
    if np.any(still_white):
        for channel in range(3):
            ch = rgb_f[:, :, channel]
            blended = ch * (1.0 - spill_strength) + interior_ref[:, :, channel] * spill_strength
            rgb_f[:, :, channel] = np.where(still_white, blended, ch)

    out[:, :, :3] = (np.clip(rgb_f, 0.0, 1.0) * 255.0).astype(np.uint8)

    if post_feather:
        rgb_after = out[:, :, :3].astype(np.float32) / 255.0
        min_ch_after = np.min(rgb_after, axis=2)
        hsv_after = cv2.cvtColor(out[:, :, :3], cv2.COLOR_RGB2HSV)
        sat_after = hsv_after[:, :, 1].astype(np.float32) / 255.0
        stubborn = (
            (edge_band > 0)
            & (core == 0)
            & (alpha_f > 0.03)
            & (alpha_f < 0.95)
            & (min_ch_after > 0.80)
            & (sat_after < 0.24)
        )
        if np.any(stubborn):
            pull = float(np.clip(params.defringe_alpha_pull, 0.0, 0.65)) * base_strength
            alpha_out = out[:, :, 3].astype(np.float32)
            alpha_out[stubborn] = alpha_out[stubborn] * (1.0 - pull)
            out[:, :, 3] = enforce_container_alpha_floor(
                np.clip(alpha_out, 0, 255).astype(np.uint8),
                protect_binary,
            )
            # Hard replace remaining white fringe RGB with unpremultiplied foreground.
            alpha_out_f = out[:, :, 3].astype(np.float32) / 255.0
            denom2 = np.maximum(alpha_out_f, eps)
            for channel in range(3):
                ch = rgb_after[:, :, channel]
                fg = (ch - (1.0 - alpha_out_f) * bg[channel]) / denom2
                fg = np.clip(fg, 0.0, 1.0)
                rgb_after[:, :, channel] = np.where(stubborn, fg, ch)
            out[:, :, :3] = (np.clip(rgb_after, 0.0, 1.0) * 255.0).astype(np.uint8)

    transparent = out[:, :, 3] == 0
    out[transparent, :3] = 0
    return out


def decontaminate_rgb_edge_band(
    rgba: np.ndarray,
    alpha: np.ndarray,
    edge_band: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
) -> np.ndarray:
    """Un-premultiply white background pollution inside edge_band only."""
    _ = edge_band
    return remove_white_fringe(
        rgba,
        alpha,
        protect_binary,
        params,
        post_feather=False,
    )


def remove_bottom_shadow(
    rgba: np.ndarray,
    alpha: np.ndarray,
    cleaned_mask: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
) -> np.ndarray:
    """Remove soft gray shadow near bottom edge without hurting rim."""
    if not params.shadow_remove or params.shadow_strength <= 0:
        return rgba

    out = rgba.copy()
    rgb = out[:, :, :3]
    alpha_u8 = alpha
    h, w = alpha_u8.shape[:2]
    bbox = find_mask_bounding_box(cleaned_mask)
    if bbox is None:
        return out
    _x, y, _bw, bh = bbox
    y0 = int(y + bh * 0.62)
    y0 = max(0, min(h - 1, y0))

    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    sat = hsv[:, :, 1]
    val = hsv[:, :, 2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    core = container_core_mask(protect_binary)

    in_lower = np.zeros((h, w), dtype=bool)
    in_lower[y0:, :] = True
    semi = (alpha_u8 >= 10) & (alpha_u8 <= 210)
    shadow_like = (sat <= 45) & (val >= 120) & (val <= 245) & (gray >= 120)
    far_from_rim = core == 0
    work = in_lower & semi & shadow_like & far_from_rim
    if not np.any(work):
        return out

    strength = float(np.clip(params.shadow_strength, 0.0, 1.0))
    new_alpha = alpha_u8.astype(np.float32)
    new_alpha[work] = new_alpha[work] * (1.0 - strength)
    out[:, :, 3] = np.clip(new_alpha, 0, 255).astype(np.uint8)
    transparent = out[:, :, 3] == 0
    out[transparent, :3] = 0
    return out


def container_core_mask(protect_binary: np.ndarray, *, shrink_px: int = 4) -> np.ndarray:
    if shrink_px <= 0:
        return protect_binary.copy()
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    core = cv2.erode(protect_binary, kernel, iterations=max(1, shrink_px // 2))
    return core


def extract_container_protect_mask(
    template_bgr: np.ndarray,
    params: CutoutParams,
) -> tuple[np.ndarray | None, np.ndarray | None, str | None]:
    """Return (binary_protect_mask, soft_protect_alpha, error)."""
    rgb = cv2.cvtColor(template_bgr, cv2.COLOR_BGR2RGB)
    dist = white_distance_map(rgb)
    is_black = np.all(rgb < BLACK_RGB_THRESHOLD, axis=2)
    initial = (
        (dist > params.container_mask_threshold) & (~is_black)
    ).astype(np.uint8) * 255

    close_kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (CLOSE_KERNEL_SIZE, CLOSE_KERNEL_SIZE)
    )
    closed = cv2.morphologyEx(initial, cv2.MORPH_CLOSE, close_kernel, iterations=2)
    largest = keep_largest_component(closed)
    dilated = dilate_mask(largest, params.container_dilate)
    ratio = mask_area_ratio(dilated)
    if ratio > 0.95:
        return None, None, "container_mask_invalid_full_canvas"
    if ratio < 0.05:
        return None, None, "container_mask_too_small"

    soft = cv2.GaussianBlur(dilated, (5, 5), 0)
    return dilated, soft, None


def find_generated_subject_mask(generated_bgr: np.ndarray) -> np.ndarray:
    rgb = cv2.cvtColor(generated_bgr, cv2.COLOR_BGR2RGB)
    dist = white_distance_map(rgb)
    not_white = (dist > GENERATED_WHITE_DISTANCE_THRESHOLD).astype(np.uint8) * 255
    closed = cv2.morphologyEx(
        not_white,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (5, 5)),
        iterations=1,
    )
    return keep_largest_component(closed)


def align_template_mask_to_generated(
    template_mask: np.ndarray,
    template_bgr: np.ndarray,
    generated_bgr: np.ndarray,
    *,
    interpolation: int = cv2.INTER_NEAREST,
) -> np.ndarray:
    target_h, target_w = generated_bgr.shape[:2]
    native_mask = template_mask
    if template_mask.shape[:2] != template_bgr.shape[:2]:
        native_mask = cv2.resize(
            template_mask,
            (template_bgr.shape[1], template_bgr.shape[0]),
            interpolation=cv2.INTER_NEAREST,
        )

    template_bbox = find_mask_bounding_box(native_mask)
    if template_bbox is None:
        return np.zeros((target_h, target_w), dtype=template_mask.dtype)

    subject_bbox = find_mask_bounding_box(find_generated_subject_mask(generated_bgr))
    if subject_bbox is None:
        return cv2.resize(native_mask, (target_w, target_h), interpolation=interpolation)

    tx, ty, tw, th = template_bbox
    gx, gy, gw, gh = subject_bbox
    crop = native_mask[ty : ty + th, tx : tx + tw]
    if crop.size == 0 or gw <= 0 or gh <= 0:
        return cv2.resize(native_mask, (target_w, target_h), interpolation=interpolation)

    scaled = cv2.resize(crop, (gw, gh), interpolation=interpolation)
    aligned = np.zeros((target_h, target_w), dtype=template_mask.dtype)
    aligned[gy : gy + gh, gx : gx + gw] = scaled
    return aligned


def build_background_mask(rgb: np.ndarray, params: CutoutParams) -> np.ndarray:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    saturation = hsv[:, :, 1]
    value = hsv[:, :, 2]
    min_channel = np.min(rgb, axis=2)
    rgb_white = np.all(rgb >= params.white_threshold, axis=2)
    shadow_on_white = (
        (saturation <= params.saturation_threshold)
        & (value >= 190)
        & (min_channel >= 235)
    )
    return (rgb_white | shadow_on_white).astype(np.uint8) * 255


def remove_external_shadow(mask: np.ndarray, rgb: np.ndarray) -> np.ndarray:
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    saturation = hsv[:, :, 1]
    value = hsv[:, :, 2]
    gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    core = cv2.erode(
        mask,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)),
        iterations=2,
    )
    outside_core = (mask > 0) & (core == 0)
    shadow_like = (
        outside_core
        & (saturation <= 40)
        & (value >= 150)
        & (value <= 250)
        & (gray >= 140)
    )
    cleaned = mask.copy()
    cleaned[shadow_like] = 0
    return keep_largest_component(cleaned)


def foreground_mask_clean_white_bg(
    generated_bgr: np.ndarray,
    params: CutoutParams,
) -> tuple[np.ndarray | None, str | None]:
    rgb = cv2.cvtColor(generated_bgr, cv2.COLOR_BGR2RGB)
    h, w = rgb.shape[:2]
    total = h * w
    min_area = max(500, int(total * params.min_area_ratio * 0.25))

    bg_mask = build_background_mask(rgb, params)
    initial = cv2.bitwise_not(bg_mask)
    close_kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    closed = cv2.morphologyEx(initial, cv2.MORPH_CLOSE, close_kernel, iterations=2)
    subject = select_center_subject(closed, min_area=min_area)
    subject = fill_holes(subject)
    subject = cv2.morphologyEx(
        subject,
        cv2.MORPH_CLOSE,
        cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9)),
        iterations=2,
    )
    subject = fill_holes(subject)
    subject = remove_external_shadow(subject, rgb)
    return subject, None


def merge_with_container_protect(
    foreground: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
) -> np.ndarray:
    """final_mask = max(foreground, container_protect); safe optional erode."""
    merged = np.maximum(foreground, protect_binary)
    if params.erode > 0:
        fg_eroded = erode_mask(foreground, params.erode)
        merged = np.maximum(fg_eroded, protect_binary)
    return merged.astype(np.uint8)


def build_soft_alpha(
    final_binary: np.ndarray,
    protect_binary: np.ndarray,
    protect_soft: np.ndarray,
    params: CutoutParams,
) -> np.ndarray:
    _ = protect_soft
    return build_sdf_alpha_with_protect(final_binary, protect_binary, params)


def defringe_edge_band(
    rgba: np.ndarray,
    alpha: np.ndarray,
    edge_band: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
) -> np.ndarray:
    """Kept for pipeline compatibility; white fringe is handled in remove_white_fringe."""
    _ = (alpha, edge_band, protect_binary, params)
    return rgba


def build_cutout_rgba(
    work_bgr: np.ndarray,
    alpha: np.ndarray,
    cleaned_mask: np.ndarray,
    edge_band: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
) -> tuple[np.ndarray, np.ndarray]:
    rgb = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2RGB)
    rgba_before = compose_rgba(rgb, alpha)
    rgba_after = decontaminate_rgb_edge_band(
        rgba_before, alpha, edge_band, protect_binary, params
    )
    rgba_after = defringe_edge_band(
        rgba_after, alpha, edge_band, protect_binary, params
    )
    transparent = rgba_after[:, :, 3] == 0
    rgba_after[transparent, :3] = 0
    return rgba_before, rgba_after


def enforce_container_alpha_floor(
    alpha: np.ndarray,
    protect_binary: np.ndarray,
    *,
    core_floor: int = 180,
) -> np.ndarray:
    out = alpha.copy()
    core = container_core_mask(protect_binary)
    out[core > 0] = np.maximum(out[core > 0], core_floor)
    return out


def analyze_transparency(rgba: np.ndarray) -> dict[str, Any]:
    alpha = rgba[:, :, 3]
    total = rgba.shape[0] * rgba.shape[1]
    zero = int(np.count_nonzero(alpha == 0))
    nonzero = int(np.count_nonzero(alpha > 0))
    unique_alpha = np.unique(alpha)
    hard_alpha = len(unique_alpha) <= 2 and set(unique_alpha.tolist()).issubset({0, 255})
    return {
        "output_mode": "RGBA",
        "has_alpha": True,
        "alpha_zero_pixels": zero,
        "alpha_nonzero_pixels": nonzero,
        "total_pixels": total,
        "alpha_ratio": nonzero / total if total else 0.0,
        "hard_alpha": hard_alpha,
        "unique_alpha_count": int(len(unique_alpha)),
    }


def detect_container_edge_loss(
    alpha: np.ndarray,
    protect_binary: np.ndarray,
    *,
    min_alpha: int = 128,
) -> bool:
    core = container_core_mask(protect_binary)
    if cv2.countNonZero(core) == 0:
        return False
    core_alpha = alpha[core > 0]
    lost = int(np.count_nonzero(core_alpha < min_alpha))
    return lost > int(core_alpha.size * 0.05)


def detect_white_halo(
    rgba: np.ndarray,
    edge_band: np.ndarray,
) -> bool:
    rgb = rgba[:, :, :3]
    alpha = rgba[:, :, 3]
    hsv = cv2.cvtColor(rgb, cv2.COLOR_RGB2HSV)
    saturation = hsv[:, :, 1]
    value = hsv[:, :, 2]
    halo = (
        (edge_band > 0)
        & (alpha > 15)
        & (value > 210)
        & (saturation < 50)
        & (np.min(rgb, axis=2) > 215)
    )
    band_count = max(int(np.count_nonzero(edge_band > 0)), 1)
    return np.count_nonzero(halo) / band_count > 0.10


def detect_stray_islands(alpha: np.ndarray, params: CutoutParams) -> bool:
    binary = ((alpha > 120).astype(np.uint8)) * 255
    num_labels, _labels, stats, _centroids = cv2.connectedComponentsWithStats(binary, 8)
    if num_labels <= 2:
        return False
    areas = sorted(
        [int(stats[i, cv2.CC_STAT_AREA]) for i in range(1, num_labels)],
        reverse=True,
    )
    main_area = areas[0]
    for area in areas[1:]:
        if area < params.min_island_area:
            return True
        if area < params.min_island_area * 4 and area < main_area * 0.01:
            return True
    return False


def detect_jagged_edge(alpha: np.ndarray, final_binary: np.ndarray) -> bool:
    edge_band = build_edge_band(final_binary)
    edge_pixels = alpha[edge_band > 0]
    if edge_pixels.size < 200:
        return False

    boundary = (final_binary > 127).astype(np.uint8)
    contours, _ = cv2.findContours(boundary, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    if not contours:
        return False
    contour = max(contours, key=cv2.contourArea)
    perimeter = cv2.arcLength(contour, True)
    if perimeter < 50:
        return False
    if len(contour) / perimeter > 1.15:
        return True

    unique_edge = len(np.unique(edge_pixels))
    return unique_edge < 10 and edge_pixels.size > 600


def collect_quality_warnings(
    rgba: np.ndarray,
    alpha: np.ndarray,
    cleaned_mask: np.ndarray,
    edge_band: np.ndarray,
    protect_binary: np.ndarray,
    params: CutoutParams,
) -> list[str]:
    warnings: list[str] = []
    stats = analyze_transparency(rgba)
    if stats["hard_alpha"]:
        warnings.append("hard_alpha_warning")
    if detect_container_edge_loss(alpha, protect_binary):
        warnings.append("container_edge_loss_warning")
    if detect_white_halo(rgba, edge_band):
        warnings.append("white_halo_warning")
    if detect_stray_islands(alpha, params):
        warnings.append("stray_island_warning")
    if detect_jagged_edge(alpha, cleaned_mask):
        warnings.append("jagged_edge_warning")
    return warnings


def save_rgba_png(path: Path, rgba: np.ndarray) -> bool:
    if rgba.ndim != 3 or rgba.shape[2] != 4:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(rgba, mode="RGBA").save(path, format="PNG")
    return path.exists()


def preview_on_dark(rgba: np.ndarray, color: tuple[int, int, int] = (32, 32, 32)) -> np.ndarray:
    h, w = rgba.shape[:2]
    bg = np.zeros((h, w, 3), dtype=np.uint8)
    bg[:, :] = np.array(color, dtype=np.uint8)
    alpha = rgba[:, :, 3:4].astype(np.float32) / 255.0
    rgb = rgba[:, :, :3].astype(np.float32)
    return (rgb * alpha + bg.astype(np.float32) * (1.0 - alpha)).astype(np.uint8)


def preview_on_black(rgba: np.ndarray) -> np.ndarray:
    return preview_on_dark(rgba, color=(0, 0, 0))


def resolve_alpha_feather_params(
    height: int,
    width: int,
    params: CutoutParams,
) -> tuple[int, float, int]:
    """Return (shrink_px, sigma, band_px) with auto defaults by output size."""
    short_edge = min(height, width)
    if short_edge >= 1800:
        auto_shrink, auto_sigma, auto_band = 1, 1.55, 6
    else:
        auto_shrink, auto_sigma, auto_band = 1, 1.25, 4
    shrink = params.alpha_shrink_px if params.alpha_shrink_px > 0 else auto_shrink
    sigma = params.alpha_feather_sigma if params.alpha_feather_sigma > 0 else auto_sigma
    band = params.alpha_feather_band_px if params.alpha_feather_band_px > 0 else auto_band
    return shrink, sigma, band


def build_alpha_edge_band(alpha: np.ndarray, band_px: int) -> np.ndarray:
    """Edge band from alpha silhouette (transition zone only)."""
    fg = (alpha > 127).astype(np.uint8) * 255
    erode_px = max(1, band_px // 2)
    return build_edge_band(fg, dilate_px=band_px, erode_px=erode_px)


def apply_edge_alpha_feather(
    rgba: np.ndarray,
    protect_binary: np.ndarray | None,
    params: CutoutParams,
) -> tuple[np.ndarray, AlphaFeatherArtifacts]:
    """Shrink + blur alpha on edge band only; interior→255, exterior→0; RGB unchanged."""
    h, w = rgba.shape[:2]
    shrink_px, sigma, band_px = resolve_alpha_feather_params(h, w, params)

    original_alpha = rgba[:, :, 3].copy()
    kernel3 = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))

    alpha_shrunk = original_alpha.copy()
    if shrink_px > 0:
        alpha_shrunk = cv2.erode(alpha_shrunk, kernel3, iterations=shrink_px)

    ksize = int(max(3, round(sigma * 6)))
    if ksize % 2 == 0:
        ksize += 1
    alpha_blurred = cv2.GaussianBlur(
        alpha_shrunk, (ksize, ksize), sigmaX=sigma, sigmaY=sigma
    )

    edge_band = build_alpha_edge_band(original_alpha, band_px)
    interior = (
        cv2.erode(
            (original_alpha > 200).astype(np.uint8) * 255,
            kernel3,
            iterations=max(1, band_px),
        )
        > 0
    )
    exterior = original_alpha <= 5
    work = (edge_band > 0) & (~interior) & (~exterior)

    final_alpha = original_alpha.copy()
    final_alpha[work] = alpha_blurred[work]
    final_alpha[interior] = 255
    final_alpha[exterior] = 0

    if protect_binary is not None:
        final_alpha = enforce_container_alpha_floor(final_alpha, protect_binary)

    out = rgba.copy()
    out[:, :, 3] = final_alpha
    out[final_alpha == 0, :3] = 0

    artifacts = AlphaFeatherArtifacts(
        original_alpha=original_alpha,
        alpha_shrunk=alpha_shrunk,
        alpha_blurred=alpha_blurred,
        edge_band=edge_band,
        final_alpha=final_alpha,
    )
    return out, artifacts


def finalize_output_rgba(
    rgba: np.ndarray,
    protect_binary: np.ndarray | None,
    params: CutoutParams,
) -> tuple[np.ndarray, np.ndarray, AlphaFeatherArtifacts | None]:
    """Last step: optional edge-only alpha feather."""
    if not params.alpha_feather:
        return rgba, rgba[:, :, 3].copy(), None
    feathered, artifacts = apply_edge_alpha_feather(rgba, protect_binary, params)
    return feathered, artifacts.final_alpha, artifacts


def finalize_cutout_rgba(
    rgba: np.ndarray,
    protect_binary: np.ndarray | None,
    params: CutoutParams,
) -> tuple[np.ndarray, np.ndarray, AlphaFeatherArtifacts | None]:
    """Alpha feather + post-feather white fringe removal."""
    rgba, alpha, artifacts = finalize_output_rgba(rgba, protect_binary, params)
    if protect_binary is None:
        return rgba, alpha, artifacts
    rgba = remove_white_fringe(
        rgba,
        alpha,
        protect_binary,
        params,
        post_feather=True,
    )
    alpha = rgba[:, :, 3].copy()
    transparent = alpha == 0
    rgba[transparent, :3] = 0
    return rgba, alpha, artifacts


@dataclass
class MaskPipelineResult:
    foreground: np.ndarray
    protect_binary: np.ndarray
    cleaned_mask: np.ndarray
    edge_band: np.ndarray
    final_alpha: np.ndarray
    rgba_before: np.ndarray
    rgba_after: np.ndarray


def run_mask_pipeline(
    work_bgr: np.ndarray,
    template_bgr: np.ndarray,
    params: CutoutParams,
) -> tuple[MaskPipelineResult | None, str | None]:
    protect_binary_native, protect_soft_native, protect_error = (
        extract_container_protect_mask(template_bgr, params)
    )
    if protect_error or protect_binary_native is None or protect_soft_native is None:
        return None, protect_error or "container_protect_failed"

    protect_binary = align_template_mask_to_generated(
        protect_binary_native,
        template_bgr,
        work_bgr,
        interpolation=cv2.INTER_NEAREST,
    )
    _protect_soft = align_template_mask_to_generated(
        protect_soft_native,
        template_bgr,
        work_bgr,
        interpolation=cv2.INTER_LINEAR,
    )

    foreground, fg_error = foreground_mask_clean_white_bg(work_bgr, params)
    if fg_error or foreground is None:
        return None, fg_error or "foreground_failed"

    merged = merge_with_container_protect(foreground, protect_binary, params)
    cleaned_mask = remove_small_islands(
        merged,
        min_island_area=params.min_island_area,
    )
    smooth_px = params.mask_edge_smooth_px * max(1, params.supersample)
    cleaned_mask = smooth_mask_boundary(cleaned_mask, smooth_px)
    error = validate_alpha_mask(cleaned_mask, params)
    if error:
        return None, error

    edge_band = build_edge_band(cleaned_mask, dilate_px=4, erode_px=2)
    final_alpha = build_sdf_alpha_with_protect(
        cleaned_mask, protect_binary, params
    )
    final_alpha = enforce_container_alpha_floor(final_alpha, protect_binary)
    rgba_before, rgba_after = build_cutout_rgba(
        work_bgr,
        final_alpha,
        cleaned_mask,
        edge_band,
        protect_binary,
        params,
    )

    return (
        MaskPipelineResult(
            foreground=foreground,
            protect_binary=protect_binary,
            cleaned_mask=cleaned_mask,
            edge_band=edge_band,
            final_alpha=final_alpha,
            rgba_before=rgba_before,
            rgba_after=rgba_after,
        ),
        None,
    )


def downscale_pipeline_result(
    pipeline: MaskPipelineResult,
    orig_w: int,
    orig_h: int,
) -> MaskPipelineResult:
    foreground = downscale_mask_nearest(pipeline.foreground, orig_w, orig_h)
    protect_binary_ds = downscale_mask_nearest(pipeline.protect_binary, orig_w, orig_h)
    cleaned_mask = downscale_mask_nearest(pipeline.cleaned_mask, orig_w, orig_h)
    edge_band = downscale_alpha(pipeline.edge_band, orig_w, orig_h)
    edge_band = (edge_band > 32).astype(np.uint8) * 255
    final_alpha = downscale_alpha(pipeline.final_alpha, orig_w, orig_h)
    final_alpha = np.clip(final_alpha, 0, 255).astype(np.uint8)
    final_alpha = enforce_container_alpha_floor(final_alpha, protect_binary_ds)
    rgba_before = downscale_rgba(pipeline.rgba_before, orig_w, orig_h)
    rgba_after = downscale_rgba(pipeline.rgba_after, orig_w, orig_h)
    rgba_after[:, :, 3] = final_alpha
    rgba_before[:, :, 3] = final_alpha
    return MaskPipelineResult(
        foreground=foreground,
        protect_binary=protect_binary_ds,
        cleaned_mask=cleaned_mask,
        edge_band=edge_band,
        final_alpha=final_alpha,
        rgba_before=rgba_before,
        rgba_after=rgba_after,
    )


def cutout_clean_white_bg(
    generated_bgr: np.ndarray,
    template_bgr: np.ndarray,
    params: CutoutParams,
) -> CutoutResult:
    if template_bgr is None:
        return CutoutResult(None, None, "clean_white_bg", 0.0, "missing_template")

    orig_h, orig_w = generated_bgr.shape[:2]
    work_bgr = upscale_image(generated_bgr, params.supersample)
    pipeline, error = run_mask_pipeline(work_bgr, template_bgr, params)
    if error or pipeline is None:
        return CutoutResult(
            None,
            None,
            "clean_white_bg",
            mask_area_ratio(pipeline.cleaned_mask) if pipeline else 0.0,
            error,
            foreground_mask=pipeline.foreground if pipeline else None,
            container_protect_mask=pipeline.protect_binary if pipeline else None,
            cleaned_mask=pipeline.cleaned_mask if pipeline else None,
        )

    if params.supersample > 1:
        pipeline = downscale_pipeline_result(pipeline, orig_w, orig_h)
        pipeline.final_alpha = polish_alpha_edges(
            pipeline.final_alpha,
            pipeline.protect_binary,
            sigma=0.7,
            band_px=5,
        )

    rgb = cv2.cvtColor(generated_bgr, cv2.COLOR_BGR2RGB)
    rgba_before = compose_rgba(rgb, pipeline.final_alpha)
    rgba_after = remove_white_fringe(
        rgba_before,
        pipeline.final_alpha,
        pipeline.protect_binary,
        params,
        post_feather=False,
    )
    transparent = rgba_after[:, :, 3] == 0
    rgba_after[transparent, :3] = 0
    pipeline = MaskPipelineResult(
        foreground=pipeline.foreground,
        protect_binary=pipeline.protect_binary,
        cleaned_mask=pipeline.cleaned_mask,
        edge_band=pipeline.edge_band,
        final_alpha=pipeline.final_alpha,
        rgba_before=rgba_before,
        rgba_after=rgba_after,
    )

    rgba = pipeline.rgba_after.copy()
    rgba_after_decontam = rgba.copy()
    rgba, final_alpha, feather_artifacts = finalize_cutout_rgba(
        rgba, pipeline.protect_binary, params
    )
    qa_edge_band = build_decontam_edge_band(
        final_alpha,
        resolve_decontam_band_px(orig_h, orig_w, params, post_feather=True),
    )
    stats = analyze_transparency(rgba)
    warnings = collect_quality_warnings(
        rgba,
        final_alpha,
        pipeline.cleaned_mask,
        qa_edge_band,
        pipeline.protect_binary,
        params,
    )

    if stats["alpha_zero_pixels"] == 0:
        return CutoutResult(
            None,
            final_alpha,
            "clean_white_bg",
            stats["alpha_ratio"],
            "alpha_has_no_transparent_pixels",
            foreground_mask=pipeline.foreground,
            container_protect_mask=pipeline.protect_binary,
            cleaned_mask=pipeline.cleaned_mask,
            edge_band=pipeline.edge_band,
            final_mask_before_feather=pipeline.cleaned_mask,
            final_alpha=final_alpha,
            cutout_before_decontaminate=pipeline.rgba_before,
            cutout_after_decontaminate=rgba_after_decontam,
            feather_artifacts=feather_artifacts,
            warnings=warnings,
        )

    return CutoutResult(
        rgba,
        final_alpha,
        "clean_white_bg",
        stats["alpha_ratio"],
        None,
        foreground_mask=pipeline.foreground,
        container_protect_mask=pipeline.protect_binary,
        cleaned_mask=pipeline.cleaned_mask,
        edge_band=pipeline.edge_band,
        final_mask_before_feather=pipeline.cleaned_mask,
        final_alpha=final_alpha,
        cutout_before_decontaminate=pipeline.rgba_before,
        cutout_after_decontaminate=rgba_after_decontam,
        feather_artifacts=feather_artifacts,
        warnings=warnings,
    )


def ai_coarse_mask_rembg(
    work_bgr: np.ndarray,
) -> tuple[np.ndarray | None, np.ndarray | None, str | None]:
    """AI coarse segmentation (plate+food) via rembg. Returns (binary, soft_alpha, error)."""
    try:
        from rembg import remove as rembg_remove
    except ImportError:
        return None, None, "rembg_not_installed"

    # Ensure model cache is writable inside workspace (sandbox-safe).
    cache_dir = Path(__file__).resolve().parents[1] / "cache" / "rembg"
    cache_dir.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("POOCH_CACHE", str(cache_dir))
    os.environ.setdefault("XDG_CACHE_HOME", str(cache_dir))
    os.environ.setdefault("XDG_DATA_HOME", str(cache_dir))
    os.environ.setdefault("U2NET_HOME", str(cache_dir / "u2net"))

    rgb = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2RGB)
    try:
        pil_out = rembg_remove(Image.fromarray(rgb, mode="RGB"))
    except Exception as exc:
        return None, None, f"rembg_failed:{type(exc).__name__}"

    rgba = np.array(pil_out.convert("RGBA"))
    if rgba.ndim != 3 or rgba.shape[2] != 4:
        return None, None, "rembg_no_alpha"
    soft_alpha = rgba[:, :, 3].astype(np.uint8)
    binary = (soft_alpha > 0).astype(np.uint8) * 255
    return binary, soft_alpha, None


def alpha_matting_trimap_constrained(
    trimap_u8: np.ndarray,
    coarse_soft_alpha: np.ndarray,
    cleaned_mask: np.ndarray,
    params: CutoutParams,
) -> np.ndarray:
    """Fallback matting: trimap hard constraints + SDF refine in unknown band."""
    sure_fg = trimap_u8 == 255
    sure_bg = trimap_u8 == 0
    unknown = trimap_u8 == 128

    h, w = cleaned_mask.shape[:2]
    radius = resolve_effective_alpha_radius(h, w, params)
    sdf = build_sdf_alpha_float(cleaned_mask, radius)
    coarse_f = coarse_soft_alpha.astype(np.float32) / 255.0
    alpha_f = coarse_f.copy()
    alpha_f[sure_fg] = 1.0
    alpha_f[sure_bg] = 0.0
    if np.any(unknown):
        alpha_f[unknown] = np.clip(
            0.55 * coarse_f[unknown] + 0.45 * sdf[unknown],
            0.0,
            1.0,
        )
        blurred = (
            cv2.GaussianBlur((alpha_f * 255.0).astype(np.uint8), (5, 5), 0).astype(np.float32)
            / 255.0
        )
        alpha_f[unknown] = blurred[unknown]

    return (np.clip(alpha_f, 0.0, 1.0) * 255.0).astype(np.uint8)


def alpha_matting_refine(
    work_bgr: np.ndarray,
    trimap_u8: np.ndarray,
    coarse_soft_alpha: np.ndarray,
    cleaned_mask: np.ndarray,
    params: CutoutParams,
) -> tuple[np.ndarray, str | None]:
    """Trimap-based alpha matting. Uses pymatting when available, else constrained SDF."""
    rgb = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2RGB)
    img = rgb.astype(np.float32) / 255.0
    tri = np.clip(trimap_u8.astype(np.float32) / 255.0, 0.0, 1.0)
    try:
        from pymatting import estimate_alpha_cf  # type: ignore

        alpha = estimate_alpha_cf(img, tri)
        if alpha is None:
            raise RuntimeError("pymatting_returned_none")
        alpha_u8 = (np.clip(alpha, 0.0, 1.0) * 255.0).astype(np.uint8)
        return alpha_u8, None
    except Exception:
        return (
            alpha_matting_trimap_constrained(
                trimap_u8, coarse_soft_alpha, cleaned_mask, params
            ),
            "pymatting_fallback",
        )


def cutout_ai_matting(
    generated_bgr: np.ndarray,
    template_bgr: np.ndarray,
    params: CutoutParams,
) -> CutoutResult:
    """AI coarse segmentation + protect + trimap matting + decontaminate + shadow remove."""
    if template_bgr is None:
        return CutoutResult(None, None, "ai_matting", 0.0, "missing_template")

    orig_h, orig_w = generated_bgr.shape[:2]
    work_bgr = upscale_image(generated_bgr, params.supersample)

    protect_binary_native, protect_soft_native, protect_error = extract_container_protect_mask(
        template_bgr, params
    )
    _ = protect_soft_native
    if protect_error or protect_binary_native is None:
        return CutoutResult(None, None, "ai_matting", 0.0, protect_error or "container_protect_failed")

    protect_mask = align_template_mask_to_generated(
        protect_binary_native,
        template_bgr,
        work_bgr,
        interpolation=cv2.INTER_NEAREST,
    )

    coarse, coarse_soft, coarse_err = ai_coarse_mask_rembg(work_bgr)
    if coarse_err or coarse is None or coarse_soft is None:
        return CutoutResult(None, None, "ai_matting", 0.0, coarse_err or "ai_coarse_failed")

    merged = np.maximum(coarse, protect_mask).astype(np.uint8)
    merged = fill_holes(merged)
    merged = remove_small_islands(merged, min_island_area=params.min_island_area)
    cleaned = keep_largest_component(merged)
    cleaned = remove_small_islands(cleaned, min_island_area=params.min_island_area)

    error = validate_alpha_mask(cleaned, params)
    if error:
        return CutoutResult(
            None,
            None,
            "ai_matting",
            mask_area_ratio(cleaned),
            error,
            coarse_mask=coarse,
            container_protect_mask=protect_mask,
            merged_mask=merged,
            cleaned_mask=cleaned,
        )

    trimap = build_trimap(
        cleaned,
        fg_erode=params.trimap_fg_erode,
        unknown_dilate=params.trimap_unknown_dilate,
    )

    alpha_matte, matte_note = alpha_matting_refine(
        work_bgr, trimap, coarse_soft, cleaned, params
    )
    if matte_note:
        # informational only; fallback matting still produces soft alpha
        pass

    alpha_matte = enforce_container_alpha_floor(alpha_matte, protect_mask)
    edge_band = build_edge_band(cleaned, dilate_px=4, erode_px=2)

    rgb = cv2.cvtColor(work_bgr, cv2.COLOR_BGR2RGB)
    rgba_before = compose_rgba(rgb, alpha_matte)
    rgba_after = remove_white_fringe(
        rgba_before, alpha_matte, protect_mask, params, post_feather=False
    )
    rgba_after = remove_bottom_shadow(rgba_after, alpha_matte, cleaned, protect_mask, params)
    rgba_after[:, :, 3] = alpha_matte

    if params.supersample > 1:
        coarse = downscale_mask_nearest(coarse, orig_w, orig_h)
        protect_mask = downscale_mask_nearest(protect_mask, orig_w, orig_h)
        merged = downscale_mask_nearest(merged, orig_w, orig_h)
        cleaned = downscale_mask_nearest(cleaned, orig_w, orig_h)
        trimap = downscale_alpha(trimap, orig_w, orig_h).astype(np.uint8)
        alpha_matte = downscale_alpha(alpha_matte, orig_w, orig_h).astype(np.uint8)
        alpha_matte = enforce_container_alpha_floor(alpha_matte, protect_mask)
        edge_band = downscale_alpha(edge_band, orig_w, orig_h)
        edge_band = (edge_band > 32).astype(np.uint8) * 255

        rgb0 = cv2.cvtColor(generated_bgr, cv2.COLOR_BGR2RGB)
        rgba_before = compose_rgba(rgb0, alpha_matte)
        rgba_after = remove_white_fringe(
            rgba_before, alpha_matte, protect_mask, params, post_feather=False
        )
        rgba_after = remove_bottom_shadow(rgba_after, alpha_matte, cleaned, protect_mask, params)
        rgba_after[:, :, 3] = alpha_matte

    rgba_after_decontam = rgba_after.copy()
    rgba_after, final_alpha, feather_artifacts = finalize_cutout_rgba(
        rgba_after, protect_mask, params
    )

    qa_edge_band = build_decontam_edge_band(
        final_alpha,
        resolve_decontam_band_px(orig_h, orig_w, params, post_feather=True),
    )
    warnings = collect_quality_warnings(
        rgba_after,
        final_alpha,
        cleaned,
        qa_edge_band,
        protect_mask,
        params,
    )
    stats = analyze_transparency(rgba_after)
    if stats["alpha_zero_pixels"] == 0:
        return CutoutResult(
            None,
            final_alpha,
            "ai_matting",
            stats["alpha_ratio"],
            "alpha_has_no_transparent_pixels",
            coarse_mask=coarse,
            container_protect_mask=protect_mask,
            merged_mask=merged,
            trimap=trimap,
            alpha_matte=alpha_matte,
            cleaned_mask=cleaned,
            edge_band=edge_band,
            cutout_before_decontaminate=rgba_before,
            cutout_after_decontaminate=rgba_after_decontam,
            final_alpha=final_alpha,
            feather_artifacts=feather_artifacts,
            warnings=warnings,
        )

    return CutoutResult(
        rgba_after,
        final_alpha,
        "ai_matting",
        stats["alpha_ratio"],
        None,
        coarse_mask=coarse,
        container_protect_mask=protect_mask,
        merged_mask=merged,
        trimap=trimap,
        alpha_matte=alpha_matte,
        cleaned_mask=cleaned,
        edge_band=edge_band,
        cutout_before_decontaminate=rgba_before,
        cutout_after_decontaminate=rgba_after_decontam,
        final_alpha=final_alpha,
        feather_artifacts=feather_artifacts,
        warnings=warnings,
    )


def extract_template_container_mask(
    template_bgr: np.ndarray,
    container_type: str,
    *,
    white_threshold: float,
) -> tuple[np.ndarray | None, str | None]:
    _ = container_type
    rgb = cv2.cvtColor(template_bgr, cv2.COLOR_BGR2RGB)
    dist = white_distance_map(rgb)
    is_black = np.all(rgb < BLACK_RGB_THRESHOLD, axis=2)
    initial = ((dist > white_threshold) & (~is_black)).astype(np.uint8) * 255
    close_kernel = cv2.getStructuringElement(
        cv2.MORPH_ELLIPSE, (CLOSE_KERNEL_SIZE, CLOSE_KERNEL_SIZE)
    )
    closed = cv2.morphologyEx(initial, cv2.MORPH_CLOSE, close_kernel, iterations=2)
    largest = keep_largest_component(closed)
    dilated = dilate_mask(largest, 6)
    ratio = mask_area_ratio(dilated)
    if ratio > 0.95:
        return None, "container_mask_invalid_full_canvas"
    if ratio < 0.05:
        return None, "container_mask_too_small"
    low, high = MASK_AREA_RATIO_RANGES.get(container_type, (0.25, 0.85))
    if ratio < low or ratio > high:
        return None, f"container_mask_area_out_of_range:{ratio:.4f}"
    return dilated, None


def mask_template(
    generated_bgr: np.ndarray,
    template_bgr: np.ndarray,
    container_type: str,
    params: CutoutParams,
) -> tuple[np.ndarray | None, str | None]:
    template_mask, error = extract_template_container_mask(
        template_bgr,
        container_type,
        white_threshold=params.mask_threshold,
    )
    if error or template_mask is None:
        return None, error
    aligned = align_template_mask_to_generated(
        template_mask, template_bgr, generated_bgr
    )
    rgb = cv2.cvtColor(generated_bgr, cv2.COLOR_BGR2RGB)
    dist = white_distance_map(rgb)
    not_white = (dist > GENERATED_WHITE_DISTANCE_THRESHOLD).astype(np.uint8) * 255
    mask = cv2.bitwise_and(aligned, not_white)
    mask = fill_holes(mask)
    mask = remove_external_shadow(mask, rgb)
    return mask, validate_alpha_mask(mask, params)


def cutout_template_mask(
    generated_bgr: np.ndarray,
    template_bgr: np.ndarray,
    container_type: str,
    params: CutoutParams,
) -> CutoutResult:
    mask, error = mask_template(generated_bgr, template_bgr, container_type, params)
    if error or mask is None:
        return CutoutResult(
            None, mask, "template_mask", mask_area_ratio(mask) if mask is not None else 0.0, error
        )
    alpha = build_soft_alpha(mask, mask, mask, params)
    edge_band = build_edge_band(mask)
    _rgba_before, rgba = build_cutout_rgba(
        generated_bgr, alpha, mask, edge_band, mask, params
    )
    stats = analyze_transparency(rgba)
    if stats["alpha_zero_pixels"] == 0:
        return CutoutResult(
            None, alpha, "template_mask", stats["alpha_ratio"], "alpha_has_no_transparent_pixels"
        )
    return CutoutResult(
        rgba, alpha, "template_mask", stats["alpha_ratio"], None, final_alpha=alpha
    )


def cutout_rembg(generated_bgr: np.ndarray, params: CutoutParams) -> CutoutResult:
    try:
        from rembg import remove as rembg_remove
    except ImportError:
        return CutoutResult(None, None, "rembg", 0.0, "rembg_not_installed")

    rgb = cv2.cvtColor(generated_bgr, cv2.COLOR_BGR2RGB)
    pil_out = rembg_remove(Image.fromarray(rgb, mode="RGB"))
    rgba = np.array(pil_out.convert("RGBA"))
    if rgba.ndim != 3 or rgba.shape[2] != 4:
        return CutoutResult(None, None, "rembg", 0.0, "rembg_no_alpha")

    alpha = rgba[:, :, 3].astype(np.uint8)
    binary = (alpha > 0).astype(np.uint8) * 255
    if params.erode > 0:
        binary = erode_mask(binary, params.erode)
    alpha_soft = build_sdf_alpha_with_protect(binary, binary, params)
    rgba[:, :, 3] = alpha_soft
    edge_band = build_edge_band(binary)
    rgba = remove_white_fringe(
        rgba, alpha_soft, np.zeros_like(binary), params, post_feather=False
    )
    rgba, alpha_soft, _ = finalize_cutout_rgba(
        rgba, np.zeros_like(binary), params
    )
    transparent = rgba[:, :, 3] == 0
    rgba[transparent, :3] = 0

    stats = analyze_transparency(rgba)
    error = validate_alpha_mask(binary, params)
    if stats["alpha_zero_pixels"] == 0:
        error = error or "alpha_has_no_transparent_pixels"
    if error:
        return CutoutResult(None, alpha_soft, "rembg", stats["alpha_ratio"], error)
    return CutoutResult(rgba, alpha_soft, "rembg", stats["alpha_ratio"], None, final_alpha=alpha_soft)


def cutout_hybrid(
    generated_bgr: np.ndarray,
    template_bgr: np.ndarray | None,
    container_type: str,
    params: CutoutParams,
) -> CutoutResult:
    _ = container_type
    if template_bgr is None:
        return CutoutResult(None, None, "hybrid", 0.0, "missing_template")

    primary = cutout_clean_white_bg(generated_bgr, template_bgr, params)
    needs_fallback = (
        primary.error is not None
        or primary.rgba is None
        or "hard_alpha_warning" in primary.warnings
        or "container_edge_loss_warning" in primary.warnings
        or "white_halo_warning" in primary.warnings
        or "stray_island_warning" in primary.warnings
        or "jagged_edge_warning" in primary.warnings
    )
    if not needs_fallback:
        primary.method_used = "hybrid(clean_white_bg)"
        return primary

    fallback = cutout_rembg(generated_bgr, params)
    if fallback.error is None and fallback.rgba is not None:
        fallback.method_used = "hybrid(rembg)"
        return fallback

    reason = fallback.error or primary.error or "hybrid_all_methods_failed"
    return CutoutResult(
        None,
        primary.final_alpha,
        "hybrid",
        primary.alpha_ratio,
        reason,
        foreground_mask=primary.foreground_mask,
        container_protect_mask=primary.container_protect_mask,
        final_mask_before_feather=primary.final_mask_before_feather,
        final_alpha=primary.final_alpha,
        warnings=primary.warnings,
    )


def append_review_list(dish_id: str, file_name: str, reason: str) -> None:
    path = resolve_path(str(REVIEW_LIST_PATH))
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a", encoding="utf-8") as handle:
        handle.write(f"{dish_id}\t{file_name}\t{reason}\n")


def save_debug_outputs(
    debug_dir: Path,
    dish_id: str,
    *,
    result: CutoutResult,
) -> None:
    debug_dir.mkdir(parents=True, exist_ok=True)
    if result.foreground_mask is not None:
        cv2.imwrite(
            str(debug_dir / f"{dish_id}_foreground_mask.png"), result.foreground_mask
        )
    if result.coarse_mask is not None:
        cv2.imwrite(str(debug_dir / f"{dish_id}_coarse_mask.png"), result.coarse_mask)
    if result.container_protect_mask is not None:
        cv2.imwrite(
            str(debug_dir / f"{dish_id}_container_protect_mask.png"),
            result.container_protect_mask,
        )
    if result.merged_mask is not None:
        cv2.imwrite(str(debug_dir / f"{dish_id}_merged_mask.png"), result.merged_mask)
    if result.trimap is not None:
        cv2.imwrite(str(debug_dir / f"{dish_id}_trimap.png"), result.trimap)
    if result.alpha_matte is not None:
        cv2.imwrite(str(debug_dir / f"{dish_id}_alpha_matte.png"), result.alpha_matte)
    if result.cleaned_mask is not None:
        cv2.imwrite(str(debug_dir / f"{dish_id}_cleaned_mask.png"), result.cleaned_mask)
    if result.feather_artifacts is not None:
        fa = result.feather_artifacts
        cv2.imwrite(str(debug_dir / f"{dish_id}_original_alpha.png"), fa.original_alpha)
        cv2.imwrite(str(debug_dir / f"{dish_id}_alpha_shrunk.png"), fa.alpha_shrunk)
        cv2.imwrite(str(debug_dir / f"{dish_id}_alpha_blurred.png"), fa.alpha_blurred)
        cv2.imwrite(str(debug_dir / f"{dish_id}_edge_band.png"), fa.edge_band)
        cv2.imwrite(str(debug_dir / f"{dish_id}_final_alpha.png"), fa.final_alpha)
    elif result.edge_band is not None:
        cv2.imwrite(str(debug_dir / f"{dish_id}_edge_band.png"), result.edge_band)
    if result.final_alpha is not None and result.feather_artifacts is None:
        cv2.imwrite(str(debug_dir / f"{dish_id}_final_alpha.png"), result.final_alpha)
    if result.cutout_before_decontaminate is not None:
        save_rgba_png(
            debug_dir / f"{dish_id}_cutout_before_decontaminate.png",
            result.cutout_before_decontaminate,
        )
        save_rgba_png(
            debug_dir / f"{dish_id}_decontaminate_before.png",
            result.cutout_before_decontaminate,
        )
    if result.cutout_after_decontaminate is not None:
        save_rgba_png(
            debug_dir / f"{dish_id}_cutout_after_decontaminate.png",
            result.cutout_after_decontaminate,
        )
        save_rgba_png(
            debug_dir / f"{dish_id}_decontaminate_after.png",
            result.cutout_after_decontaminate,
        )
    preview_src = (
        result.rgba
        if result.rgba is not None
        else result.cutout_after_decontaminate
    )
    if preview_src is not None:
        save_rgba_png(debug_dir / f"{dish_id}_cutout.png", preview_src)
        Image.fromarray(preview_on_dark(preview_src), mode="RGB").save(
            debug_dir / f"{dish_id}_preview_on_dark.png"
        )
        Image.fromarray(preview_on_black(preview_src), mode="RGB").save(
            debug_dir / f"{dish_id}_preview_on_black.png"
        )


def output_filename_for(input_path: Path) -> str:
    return f"{input_path.stem}_cutout.png"


def write_results_csv(rows: list[dict[str, Any]]) -> Path:
    log_path = resolve_path("logs") / "cutout_plate_and_food_results.csv"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CUTOUT_LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return log_path


def load_template_bgr(config: dict[str, Any], container_type: str) -> tuple[np.ndarray | None, str | None]:
    template_path = container_asset_path(config, container_type)
    if not template_path.exists():
        return None, f"missing_template:{template_path.name}"
    template_bgr = cv2.imread(str(template_path), cv2.IMREAD_COLOR)
    if template_bgr is None:
        return None, "failed_to_read_template_image"
    return template_bgr, None


def run_cutout(
    generated_bgr: np.ndarray,
    template_bgr: np.ndarray | None,
    container_type: str,
    params: CutoutParams,
) -> CutoutResult:
    if params.method == "clean_white_bg":
        if template_bgr is None:
            return CutoutResult(None, None, "clean_white_bg", 0.0, "missing_template")
        return cutout_clean_white_bg(generated_bgr, template_bgr, params)
    if params.method == "template_mask":
        if template_bgr is None:
            return CutoutResult(None, None, "template_mask", 0.0, "missing_template")
        return cutout_template_mask(generated_bgr, template_bgr, container_type, params)
    if params.method == "rembg":
        return cutout_rembg(generated_bgr, params)
    if params.method == "hybrid":
        if template_bgr is None:
            return CutoutResult(None, None, "hybrid", 0.0, "missing_template")
        return cutout_hybrid(generated_bgr, template_bgr, container_type, params)
    if params.method == "ai_matting":
        if template_bgr is None:
            return CutoutResult(None, None, "ai_matting", 0.0, "missing_template")
        return cutout_ai_matting(generated_bgr, template_bgr, params)
    return CutoutResult(None, None, params.method, 0.0, f"unknown_method:{params.method}")


def process_image(
    image_path: Path,
    *,
    container_map: dict[str, str],
    config: dict[str, Any],
    output_dir: Path,
    overwrite: bool,
    debug: bool,
    params: CutoutParams,
) -> dict[str, Any]:
    file_name = image_path.name
    dish_id = parse_dish_id_from_filename(file_name)
    row: dict[str, Any] = {
        "file_name": file_name,
        "dish_id": dish_id or "",
        "container_type": "",
        "status": "failed",
        "method": params.method,
        "reason": "",
        "alpha_ratio": "",
        "input_path": str(image_path.resolve()),
        "output_path": "",
    }

    if not dish_id:
        row["reason"] = "cannot_parse_dish_id"
        print(f"[FAIL] {file_name}: cannot parse dish_id")
        return row

    container_type = container_map.get(dish_id)
    if not container_type:
        row["reason"] = "dish_id_not_in_excel"
        print(f"[FAIL] {file_name}: dish_id {dish_id} not found in Excel")
        return row

    row["container_type"] = container_type

    template_bgr = None
    if params.method in {"clean_white_bg", "template_mask", "hybrid", "ai_matting"}:
        template_bgr, template_error = load_template_bgr(config, container_type)
        if template_error:
            row["reason"] = template_error
            print(f"[FAIL] {file_name}: {template_error}")
            return row

    out_path = output_dir / output_filename_for(image_path)
    row["output_path"] = str(out_path.resolve())

    if out_path.exists() and not overwrite:
        row["status"] = "skipped"
        row["reason"] = "output_exists"
        print(f"[SKIP] {file_name}: output already exists")
        return row

    print(
        f"[PROC] {file_name}: dish_id={dish_id} container_type={container_type} "
        f"method={params.method}"
    )

    generated_bgr = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if generated_bgr is None:
        row["reason"] = "failed_to_read_input_image"
        print(f"[FAIL] {file_name}: cannot read input image")
        return row

    result = run_cutout(generated_bgr, template_bgr, container_type, params)
    row["method"] = result.method_used
    row["alpha_ratio"] = f"{result.alpha_ratio:.4f}" if result.alpha_ratio else ""

    if result.error or result.rgba is None:
        row["reason"] = result.error or "cutout_failed"
        print(f"[FAIL] {file_name}: reason={row['reason']}")
        if params.method == "hybrid":
            append_review_list(dish_id, file_name, row["reason"])
        if debug:
            save_debug_outputs(
                resolve_path(DEBUG_DIR_REL),
                dish_id,
                result=result,
            )
        return row

    transparency = analyze_transparency(result.rgba)
    print(
        f"  alpha_ratio={transparency['alpha_ratio']:.4f} "
        f"alpha_zero_pixels={transparency['alpha_zero_pixels']} "
        f"alpha_nonzero_pixels={transparency['alpha_nonzero_pixels']} "
        f"unique_alpha={transparency['unique_alpha_count']}"
    )
    for warning in result.warnings:
        print(f"  warning: {warning}")
    if transparency["hard_alpha"]:
        print("  warning: hard_alpha_warning")

    if transparency["alpha_zero_pixels"] == 0:
        row["reason"] = "alpha_has_no_transparent_pixels"
        print(f"[FAIL] {file_name}: {row['reason']}")
        if params.method == "hybrid":
            append_review_list(dish_id, file_name, row["reason"])
        return row

    output_dir.mkdir(parents=True, exist_ok=True)
    if not save_rgba_png(out_path, result.rgba):
        row["reason"] = "failed_to_write_output"
        print(f"[FAIL] {file_name}: failed to write output")
        return row

    if debug:
        save_debug_outputs(
            resolve_path(DEBUG_DIR_REL),
            dish_id,
            result=result,
        )

    row["status"] = "success"
    row["reason"] = ""
    print(f"[OK] {file_name} -> {out_path.relative_to(ROOT)}")
    return row


def main() -> int:
    args = parse_args()
    config = load_config()
    params = apply_cutout_config(params_from_args(args), args, config)

    excel_path = Path(args.excel_path)
    if not excel_path.is_absolute():
        excel_path = ROOT / excel_path
    input_dir = Path(args.input_dir)
    if not input_dir.is_absolute():
        input_dir = ROOT / input_dir
    output_dir = Path(args.output_dir)
    if not output_dir.is_absolute():
        output_dir = ROOT / output_dir

    container_map = load_container_map(excel_path)
    target_ids = build_target_id_filter(args)
    images = list_input_images(input_dir)
    if target_ids is not None:
        images = [
            path
            for path in images
            if parse_dish_id_from_filename(path.name) in target_ids
        ]

    if not images:
        print(f"No images to process in {input_dir}")
        write_results_csv([])
        return 0

    rows: list[dict[str, Any]] = []
    success_count = 0
    for image_path in images:
        row = process_image(
            image_path,
            container_map=container_map,
            config=config,
            output_dir=output_dir,
            overwrite=args.overwrite,
            debug=args.debug,
            params=params,
        )
        rows.append(row)
        if row["status"] == "success":
            success_count += 1

    log_path = write_results_csv(rows)
    failed_count = sum(1 for row in rows if row["status"] == "failed")
    skipped_count = sum(1 for row in rows if row["status"] == "skipped")
    print(
        f"Cutout finished: success={success_count}, failed={failed_count}, "
        f"skipped={skipped_count}, total={len(rows)}"
    )
    print(f"Results log: {log_path.relative_to(ROOT)}")
    if args.debug:
        print(f"Debug outputs: {DEBUG_DIR_REL}/")
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
