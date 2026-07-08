"""OpenCV quality checks for candidate images."""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import cv2
import numpy as np

from utils import (
    ensure_output_dirs,
    list_candidate_images,
    load_config,
    parse_candidate_filename,
    resolve_path,
    utc_now,
)


OPENCV_FIELDS = [
    "image_path",
    "dish_id",
    "attempt",
    "candidate_idx",
    "passed",
    "width",
    "height",
    "blur_score",
    "background_white_ratio",
    "subject_area_ratio",
    "center_offset_x",
    "center_offset_y",
    "bbox_center_offset_x",
    "bbox_center_offset_y",
    "issues",
    "timestamp",
]


def check_white_background(
    image: np.ndarray, threshold: int, edge_ratio: float = 0.08
) -> tuple[float, list[str]]:
    h, w = image.shape[:2]
    margin_x = max(1, int(w * edge_ratio))
    margin_y = max(1, int(h * edge_ratio))
    strips = [
        image[:margin_y, :],
        image[h - margin_y :, :],
        image[:, :margin_x],
        image[:, w - margin_x :],
    ]
    edge_pixels = np.concatenate([strip.reshape(-1, 3) for strip in strips], axis=0)
    white_pixels = np.all(edge_pixels >= threshold, axis=1)
    ratio = float(np.mean(white_pixels))
    issues: list[str] = []
    if ratio < 0.92:
        issues.append("背景不够白")
    return ratio, issues


def describe_horizontal_offset(bbox_center_x: float, tolerance: float) -> str | None:
    if bbox_center_x < 0.5 - tolerance:
        return "主体明显偏左"
    if bbox_center_x > 0.5 + tolerance:
        return "主体明显偏右"
    return None


def describe_vertical_offset(bbox_center_y: float, tolerance: float) -> str | None:
    if bbox_center_y < 0.5 - tolerance:
        return "主体明显偏上"
    if bbox_center_y > 0.5 + tolerance:
        return "主体明显偏下"
    return None


def analyze_subject(
    image: np.ndarray,
    threshold: int,
    min_ratio: float,
    max_ratio: float,
    center_tolerance: float,
    min_food_ratio: float,
    ideal_min_ratio: float | None = None,
    ideal_max_ratio: float | None = None,
) -> tuple[float, float, float, float, float, list[str]]:
    h, w = image.shape[:2]
    non_white = np.any(image < threshold, axis=2)
    subject_pixels = int(np.count_nonzero(non_white))
    total_pixels = h * w
    area_ratio = subject_pixels / total_pixels
    issues: list[str] = []

    if subject_pixels == 0:
        return area_ratio, 1.0, 1.0, 1.0, 1.0, ["未检测到主体内容"]

    ys, xs = np.where(non_white)
    centroid_x = float(np.mean(xs)) / w
    centroid_y = float(np.mean(ys)) / h
    bbox_center_x = float(xs.min() + xs.max()) / 2 / w
    bbox_center_y = float(ys.min() + ys.max()) / 2 / h
    offset_x = abs(bbox_center_x - 0.5)
    offset_y = abs(bbox_center_y - 0.5)

    if area_ratio < min_ratio:
        issues.append("主体过小或容器被裁切")
    if area_ratio < min_food_ratio:
        issues.append("主体过小或容器显得太空")
    if ideal_min_ratio is not None and area_ratio < ideal_min_ratio:
        issues.append("主体面积偏小，可能菜量低于容器容量约70%")
    if ideal_max_ratio is not None and area_ratio > ideal_max_ratio:
        issues.append("主体面积偏大，可能过满或超出容器容量约85%")
    if area_ratio > max_ratio:
        issues.append("主体过大或背景不足")

    horizontal_issue = describe_horizontal_offset(bbox_center_x, center_tolerance)
    vertical_issue = describe_vertical_offset(bbox_center_y, center_tolerance)
    if horizontal_issue:
        issues.append(horizontal_issue)
    if vertical_issue:
        issues.append(vertical_issue)
    if offset_x > center_tolerance or offset_y > center_tolerance:
        if "主体未居中" not in issues and not (horizontal_issue or vertical_issue):
            issues.append("主体未居中")

    if xs.min() <= 2 or ys.min() <= 2 or xs.max() >= w - 3 or ys.max() >= h - 3:
        issues.append("主体贴近边缘，可能存在裁切")

    return (
        area_ratio,
        abs(centroid_x - 0.5),
        abs(centroid_y - 0.5),
        offset_x,
        offset_y,
        issues,
    )


def blur_score(image: np.ndarray) -> float:
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def inspect_image(image_path: Path, config: dict) -> dict:
    qc_cfg = config["opencv_qc"]
    expected_w, expected_h = qc_cfg["expected_size"]
    threshold = qc_cfg["white_background_threshold"]
    image = cv2.imread(str(image_path))
    if image is None:
        return {
            "passed": False,
            "width": 0,
            "height": 0,
            "blur_score": 0.0,
            "background_white_ratio": 0.0,
            "subject_area_ratio": 0.0,
            "center_offset_x": 1.0,
            "center_offset_y": 1.0,
            "bbox_center_offset_x": 1.0,
            "bbox_center_offset_y": 1.0,
            "issues": ["无法读取图片"],
        }

    issues: list[str] = []
    height, width = image.shape[:2]
    if width != expected_w or height != expected_h:
        issues.append(f"尺寸不是 {expected_w}x{expected_h}")

    blur = blur_score(image)
    if blur < 80:
        issues.append("画面偏模糊")

    white_ratio, bg_issues = check_white_background(image, threshold)
    issues.extend(bg_issues)

    (
        area_ratio,
        centroid_offset_x,
        centroid_offset_y,
        bbox_offset_x,
        bbox_offset_y,
        subject_issues,
    ) = analyze_subject(
        image,
        threshold=threshold,
        min_ratio=qc_cfg["min_subject_area_ratio"],
        max_ratio=qc_cfg["max_subject_area_ratio"],
        center_tolerance=qc_cfg["center_tolerance"],
        min_food_ratio=qc_cfg.get("min_food_area_ratio", qc_cfg["min_subject_area_ratio"]),
        ideal_min_ratio=qc_cfg.get("ideal_subject_area_min"),
        ideal_max_ratio=qc_cfg.get("ideal_subject_area_max"),
    )
    issues.extend(subject_issues)

    return {
        "passed": len(issues) == 0,
        "width": width,
        "height": height,
        "blur_score": round(blur, 2),
        "background_white_ratio": round(white_ratio, 4),
        "subject_area_ratio": round(area_ratio, 4),
        "center_offset_x": round(centroid_offset_x, 4),
        "center_offset_y": round(centroid_offset_y, 4),
        "bbox_center_offset_x": round(bbox_offset_x, 4),
        "bbox_center_offset_y": round(bbox_offset_y, 4),
        "issues": "; ".join(issues),
    }


def write_report(rows: list[dict]) -> None:
    config = load_config()
    log_path = resolve_path(config["paths"]["logs_dir"]) / "qc_opencv_report.csv"
    with open(log_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=OPENCV_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def main() -> int:
    config = load_config()
    ensure_output_dirs(config)
    candidates = list_candidate_images(config)
    if not candidates:
        print("No candidate images found for OpenCV QC.")
        write_report([])
        return 0

    rows: list[dict] = []
    passed_count = 0
    for image_path in candidates:
        meta = parse_candidate_filename(image_path.name) or {
            "dish_id": "",
            "attempt": "",
            "candidate_idx": "",
        }
        result = inspect_image(image_path, config)
        row = {
            "image_path": str(image_path.relative_to(resolve_path("."))),
            "dish_id": meta["dish_id"],
            "attempt": meta["attempt"],
            "candidate_idx": meta["candidate_idx"],
            "passed": str(result["passed"]).lower(),
            "width": result["width"],
            "height": result["height"],
            "blur_score": result["blur_score"],
            "background_white_ratio": result["background_white_ratio"],
            "subject_area_ratio": result["subject_area_ratio"],
            "center_offset_x": result["center_offset_x"],
            "center_offset_y": result["center_offset_y"],
            "bbox_center_offset_x": result["bbox_center_offset_x"],
            "bbox_center_offset_y": result["bbox_center_offset_y"],
            "issues": result["issues"],
            "timestamp": utc_now(),
        }
        rows.append(row)
        if result["passed"]:
            passed_count += 1
        print(
            f"{image_path.name}: "
            f"{'PASS' if result['passed'] else 'FAIL'} "
            f"({result['issues'] or 'ok'})"
        )

    write_report(rows)
    print(f"OpenCV QC finished: {passed_count}/{len(rows)} passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
