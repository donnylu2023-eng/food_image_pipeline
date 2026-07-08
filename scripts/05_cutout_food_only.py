"""Extract food-only transparent PNGs via fixed container template differencing.

Compares each generated dish image against the matching plate/bowl template,
isolates pixels that differ inside the container interior, and exports RGBA PNGs
without plate/bowl or cast shadows.
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from typing import Any

import cv2
import numpy as np
import pandas as pd

from utils import (
    ROOT,
    VALID_CONTAINERS,
    container_asset_path,
    format_dish_id,
    load_config,
    parse_candidate_filename,
    resolve_path,
    utc_now,
)

CUTOUT_LOG_FIELDS = [
    "file_name",
    "dish_id",
    "container_type",
    "status",
    "reason",
    "input_path",
    "output_path",
]

# Pixels above this value on all channels are treated as white background.
WHITE_THRESHOLD = 248

# Minimum grayscale diff (generated vs template) to count as food.
DIFF_THRESHOLD = 18

# Ignore connected food components smaller than this (px).
MIN_FOOD_AREA = 180

# Erosion iterations on container mask to stay inside the rim (drops rim + shadow).
INTERIOR_ERODE_ITERATIONS = 3

# Feather radius for alpha edge softening (0 disables).
FEATHER_RADIUS = 3


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Cut out food-only transparent PNGs using plate/bowl template differencing."
    )
    parser.add_argument(
        "--input-dir",
        required=True,
        help="Directory containing generated dish images.",
    )
    parser.add_argument(
        "--output-dir",
        required=True,
        help="Directory for food-only RGBA PNG outputs.",
    )
    parser.add_argument(
        "--excel-path",
        default="data/dishes.xlsx",
        help="Excel file with dish_id and container_type columns.",
    )
    parser.add_argument(
        "--dish-id",
        action="append",
        default=[],
        help="Process a single dish_id (repeatable).",
    )
    parser.add_argument(
        "--dish-ids",
        default="",
        help="Comma-separated dish_id list, e.g. 0421,0422,0426.",
    )
    parser.add_argument(
        "--start-id",
        default="",
        help="Inclusive start dish_id for range filter.",
    )
    parser.add_argument(
        "--end-id",
        default="",
        help="Inclusive end dish_id for range filter.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Overwrite existing output files.",
    )
    parser.add_argument(
        "--debug",
        action="store_true",
        help="Save intermediate masks next to outputs under <output-dir>/debug/.",
    )
    return parser.parse_args()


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
    if stem.endswith("_food"):
        stem = stem[: -len("_food")]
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
    images = sorted(
        path
        for path in input_dir.iterdir()
        if path.is_file()
        and path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"}
        and not path.stem.endswith("_food")
    )
    return images


def white_mask_bgr(image: np.ndarray, threshold: int = WHITE_THRESHOLD) -> np.ndarray:
    """Return uint8 mask (255=white background)."""
    return np.all(image >= threshold, axis=2).astype(np.uint8) * 255


def container_mask_from_template(
    template_bgr: np.ndarray,
    threshold: int = WHITE_THRESHOLD,
) -> np.ndarray:
    """Non-white template pixels = plate/bowl ceramic region."""
    return np.any(template_bgr < threshold, axis=2).astype(np.uint8) * 255


def build_interior_mask(
    container_mask: np.ndarray,
    *,
    erode_iterations: int = INTERIOR_ERODE_ITERATIONS,
) -> np.ndarray:
    """Shrink container mask to the inner cavity where food sits."""
    if erode_iterations <= 0:
        return container_mask
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (11, 11))
    interior = cv2.erode(container_mask, kernel, iterations=erode_iterations)
    return interior


def remove_small_components(mask: np.ndarray, min_area: int) -> np.ndarray:
    num_labels, labels, stats, _centroids = cv2.connectedComponentsWithStats(mask, 8)
    cleaned = np.zeros_like(mask)
    for label in range(1, num_labels):
        area = int(stats[label, cv2.CC_STAT_AREA])
        if area >= min_area:
            cleaned[labels == label] = 255
    return cleaned


def feather_alpha(mask: np.ndarray, radius: int) -> np.ndarray:
    if radius <= 0:
        return mask
    ksize = radius * 2 + 1
    blurred = cv2.GaussianBlur(mask, (ksize, ksize), 0)
    return blurred


def save_debug_masks(
    debug_dir: Path,
    stem: str,
    masks: dict[str, np.ndarray],
) -> None:
    debug_dir.mkdir(parents=True, exist_ok=True)
    for name, mask in masks.items():
        out_path = debug_dir / f"{stem}_{name}.png"
        if mask.ndim == 2:
            cv2.imwrite(str(out_path), mask)
        else:
            cv2.imwrite(str(out_path), mask)


def cutout_food_only(
    generated_bgr: np.ndarray,
    template_bgr: np.ndarray,
    *,
    debug: bool = False,
    debug_dir: Path | None = None,
    debug_stem: str = "",
) -> tuple[np.ndarray | None, str | None]:
    """Return RGBA image with food only, or (None, reason) on failure."""
    if generated_bgr is None or template_bgr is None:
        return None, "failed_to_read_image"

    target_h, target_w = generated_bgr.shape[:2]
    if target_h < 32 or target_w < 32:
        return None, "image_too_small"

    template_resized = cv2.resize(
        template_bgr,
        (target_w, target_h),
        interpolation=cv2.INTER_LINEAR,
    )

    # Masks
    bg_generated = white_mask_bgr(generated_bgr)
    container_mask = container_mask_from_template(template_resized)
    interior_mask = build_interior_mask(container_mask)

    if cv2.countNonZero(interior_mask) < MIN_FOOD_AREA:
        return None, "empty_container_interior_mask"

    # Pixel difference inside the container cavity.
    diff = cv2.absdiff(generated_bgr, template_resized)
    diff_gray = cv2.cvtColor(diff, cv2.COLOR_BGR2GRAY)
    _, food_raw = cv2.threshold(
        diff_gray,
        DIFF_THRESHOLD,
        255,
        cv2.THRESH_BINARY,
    )

    food_mask = cv2.bitwise_and(food_raw, interior_mask)
    food_mask = cv2.bitwise_and(food_mask, cv2.bitwise_not(bg_generated))

    # Drop pixels that still match the empty template (plate/bowl ceramic).
    template_match = cv2.inRange(diff_gray, 0, max(6, DIFF_THRESHOLD - 8))
    food_mask = cv2.bitwise_and(food_mask, cv2.bitwise_not(template_match))

    # Morphology: denoise + fill small holes.
    kernel_open = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (3, 3))
    kernel_close = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (9, 9))
    food_mask = cv2.morphologyEx(food_mask, cv2.MORPH_OPEN, kernel_open, iterations=1)
    food_mask = cv2.morphologyEx(food_mask, cv2.MORPH_CLOSE, kernel_close, iterations=2)
    food_mask = remove_small_components(food_mask, MIN_FOOD_AREA)

    if cv2.countNonZero(food_mask) < MIN_FOOD_AREA:
        return None, "no_food_region_detected"

    alpha = feather_alpha(food_mask, FEATHER_RADIUS)
    rgba = cv2.cvtColor(generated_bgr, cv2.COLOR_BGR2BGRA)
    rgba[:, :, 3] = alpha

    if debug and debug_dir is not None:
        save_debug_masks(
            debug_dir,
            debug_stem,
            {
                "container_mask": container_mask,
                "interior_mask": interior_mask,
                "diff_gray": diff_gray,
                "food_mask": food_mask,
                "alpha": alpha,
            },
        )

    return rgba, None


def output_filename_for(input_path: Path) -> str:
    return f"{input_path.stem}_food.png"


def write_results_csv(rows: list[dict[str, Any]]) -> Path:
    log_path = resolve_path("logs") / "cutout_food_only_results.csv"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with open(log_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=CUTOUT_LOG_FIELDS)
        writer.writeheader()
        writer.writerows(rows)
    return log_path


def process_image(
    image_path: Path,
    *,
    container_map: dict[str, str],
    config: dict[str, Any],
    output_dir: Path,
    overwrite: bool,
    debug: bool,
) -> dict[str, Any]:
    file_name = image_path.name
    dish_id = parse_dish_id_from_filename(file_name)
    row: dict[str, Any] = {
        "file_name": file_name,
        "dish_id": dish_id or "",
        "container_type": "",
        "status": "failed",
        "reason": "",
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
    template_path = container_asset_path(config, container_type)
    if not template_path.exists():
        row["reason"] = f"missing_template:{template_path.name}"
        print(
            f"[FAIL] {file_name}: dish_id={dish_id} container_type={container_type} "
            f"missing template {template_path}"
        )
        return row

    out_name = output_filename_for(image_path)
    out_path = output_dir / out_name
    row["output_path"] = str(out_path.resolve())

    if out_path.exists() and not overwrite:
        row["status"] = "skipped"
        row["reason"] = "output_exists"
        print(
            f"[SKIP] {file_name}: dish_id={dish_id} container_type={container_type} "
            f"output already exists"
        )
        return row

    print(
        f"[PROC] {file_name}: dish_id={dish_id} container_type={container_type}"
    )

    generated_bgr = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    template_bgr = cv2.imread(str(template_path), cv2.IMREAD_COLOR)
    if generated_bgr is None:
        row["reason"] = "failed_to_read_input_image"
        print(f"[FAIL] {file_name}: cannot read input image")
        return row
    if template_bgr is None:
        row["reason"] = "failed_to_read_template_image"
        print(f"[FAIL] {file_name}: cannot read template {template_path}")
        return row

    debug_dir = output_dir / "debug" if debug else None
    rgba, error = cutout_food_only(
        generated_bgr,
        template_bgr,
        debug=debug,
        debug_dir=debug_dir,
        debug_stem=image_path.stem,
    )
    if rgba is None:
        row["reason"] = error or "cutout_failed"
        print(
            f"[FAIL] {file_name}: dish_id={dish_id} container_type={container_type} "
            f"reason={row['reason']}"
        )
        return row

    output_dir.mkdir(parents=True, exist_ok=True)
    if not cv2.imwrite(str(out_path), rgba):
        row["reason"] = "failed_to_write_output"
        print(f"[FAIL] {file_name}: failed to write {out_path}")
        return row

    row["status"] = "success"
    row["reason"] = ""
    print(
        f"[OK] {file_name}: dish_id={dish_id} container_type={container_type} "
        f"-> {out_path.relative_to(ROOT)}"
    )
    return row


def main() -> int:
    args = parse_args()
    config = load_config()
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
            if (parse_dish_id_from_filename(path.name) in target_ids)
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
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
