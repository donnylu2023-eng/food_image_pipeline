"""Download and crop dish reference images to references_clean/."""

from __future__ import annotations

import argparse
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import numpy as np
import requests
from PIL import Image

from utils import (
    clean_reference_path,
    format_dish_id,
    load_config,
    load_dishes,
    resolve_path,
    utc_now,
)

USER_AGENT = "food_image_pipeline/1.0"
DEFAULT_BG_THRESHOLD = 235


def download_bytes(url: str) -> bytes:
    response = requests.get(
        url,
        timeout=120,
        headers={"User-Agent": USER_AGENT},
    )
    response.raise_for_status()
    return response.content


def crop_food_subject(image: Image.Image, bg_threshold: int = DEFAULT_BG_THRESHOLD) -> Image.Image:
    """Crop to non-background bounding box and center on white square canvas."""
    rgb = image.convert("RGB")
    arr = np.array(rgb)
    non_bg = np.any(arr < bg_threshold, axis=2)
    if not np.any(non_bg):
        return rgb

    ys, xs = np.where(non_bg)
    ymin, ymax = int(ys.min()), int(ys.max())
    xmin, xmax = int(xs.min()), int(xs.max())
    pad_y = max(4, int((ymax - ymin) * 0.06))
    pad_x = max(4, int((xmax - xmin) * 0.06))
    h, w = arr.shape[:2]
    ymin = max(0, ymin - pad_y)
    ymax = min(h - 1, ymax + pad_y)
    xmin = max(0, xmin - pad_x)
    xmax = min(w - 1, xmax + pad_x)

    cropped = rgb.crop((xmin, ymin, xmax + 1, ymax + 1))
    side = max(cropped.width, cropped.height)
    canvas = Image.new("RGB", (side, side), (255, 255, 255))
    offset_x = (side - cropped.width) // 2
    offset_y = (side - cropped.height) // 2
    canvas.paste(cropped, (offset_x, offset_y))
    return canvas


def process_dish(
    *,
    dish_id: str,
    reference_url: str,
    output_path: Path,
    force: bool,
    bg_threshold: int,
) -> tuple[str, str]:
    if output_path.exists() and not force:
        return "skipped", ""

    if not reference_url.startswith(("http://", "https://")):
        return "failed", "reference_url is empty or invalid"

    try:
        image_bytes = download_bytes(reference_url)
        with Image.open(BytesIO(image_bytes)) as image:
            cleaned = crop_food_subject(image, bg_threshold=bg_threshold)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            cleaned.save(output_path, format="JPEG", quality=92)
        return "success", ""
    except Exception as exc:  # noqa: BLE001
        return "failed", str(exc)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download and clean dish reference images into references_clean/."
    )
    parser.add_argument("--limit", type=int, default=None, help="Process first N rows.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing files.")
    parser.add_argument(
        "--bg-threshold",
        type=int,
        default=DEFAULT_BG_THRESHOLD,
        help="Pixels brighter than this are treated as background.",
    )
    args = parser.parse_args()

    config = load_config()
    dishes = load_dishes(config)
    rows = list(dishes.iterrows())
    if args.limit is not None and args.limit > 0:
        rows = rows[: args.limit]

    success_count = 0
    failed_count = 0
    skipped_count = 0

    for _, row in rows:
        dish_id = row["dish_id"]
        reference_url = str(row.get("reference_url", "")).strip()
        output_path = clean_reference_path(config, dish_id)
        status, error = process_dish(
            dish_id=dish_id,
            reference_url=reference_url,
            output_path=output_path,
            force=args.force,
            bg_threshold=args.bg_threshold,
        )
        rel_path = output_path.relative_to(resolve_path("."))
        if status == "success":
            success_count += 1
            print(f"{dish_id}: cleaned -> {rel_path}")
        elif status == "skipped":
            skipped_count += 1
            print(f"{dish_id}: skip existing {rel_path}")
        else:
            failed_count += 1
            print(f"{dish_id}: failed ({error or 'unknown error'})")

    print(
        f"prepare_dish_refs finished at {utc_now()}: "
        f"success={success_count}, skipped={skipped_count}, failed={failed_count}"
    )
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
