"""Download reference images from dishes.xlsx URLs into references/."""

from __future__ import annotations

import argparse
import csv
import sys
from io import BytesIO
from pathlib import Path
from typing import Any

import requests
from openpyxl import load_workbook
from PIL import Image

from utils import format_dish_id, load_config, resolve_path, utc_now

LOG_NAME = "download_reference_images_log.csv"
LOG_FIELDS = [
    "dish_id",
    "dish_name",
    "reference_url",
    "output_path",
    "status",
    "error",
    "timestamp",
]
REQUIRED_COLUMNS = ("dish_id", "dish_name", "container_type", "reference_url")
USER_AGENT = "food_image_pipeline/1.0"


def append_log(log_path: Path, row: dict[str, Any]) -> None:
    write_header = not log_path.exists() or log_path.stat().st_size == 0
    with open(log_path, "a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow({key: row.get(key, "") for key in LOG_FIELDS})


def normalize_url(value: Any) -> str:
    if value is None or (isinstance(value, float) and str(value) == "nan"):
        return ""
    text = str(value).strip()
    if not text or text.lower() in {"nan", "none"}:
        return ""
    return text


def read_dish_rows(excel_path: Path) -> list[dict[str, str]]:
    workbook = load_workbook(excel_path, data_only=True)
    sheet = workbook.active
    headers = [str(cell.value).strip() if cell.value is not None else "" for cell in sheet[1]]
    header_index = {name: idx for idx, name in enumerate(headers)}

    missing = [col for col in REQUIRED_COLUMNS if col not in header_index]
    if missing:
        raise ValueError(f"dishes.xlsx missing columns: {', '.join(missing)}")

    url_col = header_index["reference_url"] + 1
    records: list[dict[str, str]] = []

    for row_idx in range(2, sheet.max_row + 1):
        row_values = {
            header: sheet.cell(row=row_idx, column=header_index[header] + 1).value
            for header in REQUIRED_COLUMNS
        }
        if all(
            value is None or str(value).strip() == ""
            for value in row_values.values()
        ):
            continue

        dish_id = format_dish_id(row_values["dish_id"])
        dish_name = str(row_values["dish_name"]).strip()
        container_type = str(row_values["container_type"]).strip().lower()
        cell = sheet.cell(row=row_idx, column=url_col)
        reference_url = normalize_url(cell.value)

        if cell.hyperlink and cell.hyperlink.target:
            reference_url = normalize_url(cell.hyperlink.target) or reference_url

        records.append(
            {
                "dish_id": dish_id,
                "dish_name": dish_name,
                "container_type": container_type,
                "reference_url": reference_url,
            }
        )

    if not records:
        raise ValueError("dishes.xlsx has no data rows")
    return records


def download_bytes(url: str, timeout: int = 30) -> bytes:
    response = requests.get(
        url,
        headers={"User-Agent": USER_AGENT},
        timeout=timeout,
    )
    response.raise_for_status()
    return response.content


def save_as_jpg(image_bytes: bytes, output_path: Path) -> None:
    with Image.open(BytesIO(image_bytes)) as image:
        rgb = image.convert("RGB")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        rgb.save(output_path, format="JPEG", quality=95)


def download_reference(
    *,
    dish_id: str,
    dish_name: str,
    reference_url: str,
    output_path: Path,
    force: bool,
    log_path: Path,
) -> bool:
    rel_output = str(output_path.relative_to(resolve_path(".")))

    if output_path.exists() and not force:
        append_log(
            log_path,
            {
                "dish_id": dish_id,
                "dish_name": dish_name,
                "reference_url": reference_url,
                "output_path": rel_output,
                "status": "skipped",
                "error": "",
                "timestamp": utc_now(),
            },
        )
        print(f"skip {dish_id}: {output_path.name} already exists")
        return True

    if not reference_url:
        append_log(
            log_path,
            {
                "dish_id": dish_id,
                "dish_name": dish_name,
                "reference_url": reference_url,
                "output_path": rel_output,
                "status": "failed",
                "error": "reference_url is empty",
                "timestamp": utc_now(),
            },
        )
        print(f"failed {dish_id}: reference_url is empty")
        return False

    try:
        image_bytes = download_bytes(reference_url)
        save_as_jpg(image_bytes, output_path)
        append_log(
            log_path,
            {
                "dish_id": dish_id,
                "dish_name": dish_name,
                "reference_url": reference_url,
                "output_path": rel_output,
                "status": "success",
                "error": "",
                "timestamp": utc_now(),
            },
        )
        print(f"downloaded {dish_id} -> {output_path.name}")
        return True
    except (requests.RequestException, OSError, ValueError) as exc:
        append_log(
            log_path,
            {
                "dish_id": dish_id,
                "dish_name": dish_name,
                "reference_url": reference_url,
                "output_path": rel_output,
                "status": "failed",
                "error": str(exc),
                "timestamp": utc_now(),
            },
        )
        print(f"failed {dish_id}: {exc}")
        return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Download reference images from dishes.xlsx URLs."
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-download and overwrite existing reference images.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Only download the first N rows from dishes.xlsx for quick testing.",
    )
    args = parser.parse_args()

    config = load_config()
    excel_path = resolve_path(config["paths"]["excel"])
    references_dir = resolve_path(config["paths"]["references_dir"])
    log_path = resolve_path(config["paths"]["logs_dir"]) / LOG_NAME

    if not excel_path.exists():
        print(f"ERROR: missing Excel file: {excel_path}")
        return 1

    references_dir.mkdir(parents=True, exist_ok=True)
    log_path.parent.mkdir(parents=True, exist_ok=True)

    try:
        rows = read_dish_rows(excel_path)
    except ValueError as exc:
        print(f"ERROR: {exc}")
        return 1

    if args.limit is not None and args.limit > 0:
        rows = rows[: args.limit]

    success_count = 0
    skipped_count = 0
    failed_count = 0

    for row in rows:
        dish_id = row["dish_id"]
        output_path = references_dir / f"{dish_id}.jpg"
        existed_before = output_path.exists()

        ok = download_reference(
            dish_id=dish_id,
            dish_name=row["dish_name"],
            reference_url=row["reference_url"],
            output_path=output_path,
            force=args.force,
            log_path=log_path,
        )

        if ok and output_path.exists():
            if existed_before and not args.force:
                skipped_count += 1
            else:
                success_count += 1
        else:
            failed_count += 1

    print(
        "Download finished: "
        f"{success_count} downloaded, {skipped_count} skipped, {failed_count} failed."
    )
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
