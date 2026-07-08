"""Batch compress reference images in references/."""

from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path
from typing import Any

from PIL import Image

from utils import load_config, resolve_path

LOG_NAME = "compress_reference_images_log.csv"
LOG_FIELDS = [
    "filename",
    "original_size_kb",
    "compressed_size_kb",
    "original_width",
    "original_height",
    "new_width",
    "new_height",
    "status",
    "error",
    "timestamp",
]
SUPPORTED_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
MAX_LONG_EDGE = 1536
JPG_QUALITY = 85
BACKUP_DIR_NAME = "references_original_backup"


def append_log(log_path: Path, row: dict[str, Any]) -> None:
    write_header = not log_path.exists() or log_path.stat().st_size == 0
    with open(log_path, "a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=LOG_FIELDS)
        if write_header:
            writer.writeheader()
        writer.writerow({key: row.get(key, "") for key in LOG_FIELDS})


def list_reference_images(references_dir: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(references_dir.iterdir()):
        if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES:
            files.append(path)
    return files


def size_kb(path: Path) -> float:
    return round(path.stat().st_size / 1024, 2)


def resize_keep_aspect(image: Image.Image, max_long_edge: int) -> Image.Image:
    width, height = image.size
    long_edge = max(width, height)
    if long_edge <= max_long_edge:
        return image

    scale = max_long_edge / long_edge
    new_width = max(1, round(width * scale))
    new_height = max(1, round(height * scale))
    return image.resize((new_width, new_height), Image.Resampling.LANCZOS)


def backup_original(source_path: Path, backup_dir: Path) -> Path:
    backup_dir.mkdir(parents=True, exist_ok=True)
    backup_path = backup_dir / source_path.name
    if not backup_path.exists():
        shutil.copy2(source_path, backup_path)
    return backup_path


def compress_image(source_path: Path, output_path: Path) -> tuple[int, int]:
    with Image.open(source_path) as image:
        resized = resize_keep_aspect(image, MAX_LONG_EDGE)
        rgb = resized.convert("RGB")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        rgb.save(output_path, format="JPEG", quality=JPG_QUALITY, optimize=True)
        return rgb.size


def process_file(
    source_path: Path,
    references_dir: Path,
    backup_dir: Path,
    log_path: Path,
) -> bool:
    filename = source_path.name
    output_path = references_dir / f"{source_path.stem}.jpg"
    original_size_kb = size_kb(source_path)

    try:
        with Image.open(source_path) as image:
            original_width, original_height = image.size

        backup_original(source_path, backup_dir)
        new_width, new_height = compress_image(source_path, output_path)
        compressed_size_kb = size_kb(output_path)

        if source_path.resolve() != output_path.resolve() and source_path.exists():
            source_path.unlink()

        append_log(
            log_path,
            {
                "filename": filename,
                "original_size_kb": original_size_kb,
                "compressed_size_kb": compressed_size_kb,
                "original_width": original_width,
                "original_height": original_height,
                "new_width": new_width,
                "new_height": new_height,
                "status": "success",
                "error": "",
            },
        )
        print(
            f"compressed {filename} -> {output_path.name} "
            f"({original_width}x{original_height} -> {new_width}x{new_height}, "
            f"{original_size_kb}KB -> {compressed_size_kb}KB)"
        )
        return True
    except Exception as exc:  # noqa: BLE001
        append_log(
            log_path,
            {
                "filename": filename,
                "original_size_kb": original_size_kb,
                "compressed_size_kb": "",
                "original_width": "",
                "original_height": "",
                "new_width": "",
                "new_height": "",
                "status": "failed",
                "error": str(exc),
            },
        )
        print(f"failed {filename}: {exc}")
        return False


def main() -> int:
    config = load_config()
    references_dir = resolve_path(config["paths"]["references_dir"])
    backup_dir = resolve_path(BACKUP_DIR_NAME)
    log_path = resolve_path(config["paths"]["logs_dir"]) / LOG_NAME

    if not references_dir.exists():
        print(f"ERROR: references directory not found: {references_dir}")
        return 1

    log_path.parent.mkdir(parents=True, exist_ok=True)
    image_files = list_reference_images(references_dir)

    if not image_files:
        print(f"No supported images found in {references_dir}")
        return 0

    success_count = 0
    failed_count = 0

    for source_path in image_files:
        if process_file(source_path, references_dir, backup_dir, log_path):
            success_count += 1
        else:
            failed_count += 1

    total_count = len(image_files)
    print(
        f"Compression finished: total={total_count}, "
        f"success={success_count}, failed={failed_count}"
    )
    print(f"Backup directory: {backup_dir}")
    print(f"Log file: {log_path}")
    return 0 if failed_count == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
