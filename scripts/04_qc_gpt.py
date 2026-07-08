"""GPT-based quality checks and routing of candidate images."""

from __future__ import annotations

import argparse
import csv
import json
import shutil
import sys
from pathlib import Path

from openai import OpenAI

from utils import (
    encode_image_file_for_data_url,
    get_api_key,
    ensure_output_dirs,
    list_candidate_images,
    load_config,
    load_dishes,
    parse_candidate_filename,
    read_csv_log,
    resolve_path,
    utc_now,
)


GPT_FIELDS = [
    "image_path",
    "dish_id",
    "dish_name",
    "container_type",
    "attempt",
    "candidate_idx",
    "passed",
    "score",
    "dish_correct",
    "container_correct",
    "product_standard",
    "feedback",
    "raw_json",
    "timestamp",
]


def load_opencv_results() -> dict[str, dict[str, str]]:
    return {Path(row["image_path"]).name: row for row in read_csv_log("qc_opencv_report.csv")}


CRITICAL_GPT_FIELDS = (
    "container_matches_fixed",
    "container_color_matches_template",
    "container_matte_ceramic",
    "container_centered",
    "container_angle_matches_fixed",
    "dish_centered_in_container",
    "food_amount_ok",
    "food_amount_in_range",
    "food_not_overfilled",
    "not_empty_container",
    "correct_container_type",
    "dish_matches_reference",
    "angle_45_degree",
    "food_appetizing",
    "food_not_oversaturated",
    "no_props_text_watermark",
    "container_style_consistent",
)


def build_gpt_prompt(
    dish_name: str,
    container_type: str,
    opencv_issues: str,
) -> str:
    fixed_container = "fixed_plate" if container_type == "plate" else "fixed_bowl"
    if container_type == "plate":
        container_label = "浅米白哑光陶瓷浅盘"
        container_template = (
            "浅米白/暖米白/米杏色哑光陶瓷浅盘，低 profile、开口宽、内弧平缓、沿口厚实圆润"
        )
    else:
        container_label = "浅米白哑光陶瓷圆碗"
        container_template = (
            "浅米白/暖米白/米杏色哑光陶瓷圆碗，中等深度、侧壁相对较高、沿口厚实圆润"
        )
    return f"""
你是电商菜品商品图质检员。请严格检查这张生成图是否符合标准。

目标菜品：{dish_name}
目标容器：{container_type}（{container_label}）
固定容器参考：{fixed_container}
容器模板：{container_template}
OpenCV 预检问题：{opencv_issues or "无"}

必须逐项检查：
1. 容器是否与 fixed_plate / fixed_bowl 一致，样式、比例、沿口宽度/厚度是否稳定一致。
2. 容器颜色是否与模板一致（浅米白/暖米白/米杏色），是否为哑光陶瓷风格，无花纹、无装饰。
3. 容器是否误用纯白盘/纯白碗、亮白瓷或错误容器颜色（container_color_mismatch）。
4. 容器是否位于画面正中心。
5. 容器角度是否与 fixed_plate / fixed_bowl 一致，是否出现顶视图、正俯视或与固定容器参考角度明显不一致。
6. 菜品是否位于容器视觉正中心，是否上下左右居中。
7. 菜品是否明显偏上/偏下/偏左/偏右。
8. 菜量是否过少（低于容器可见内部约 70%），是否只有一小撮菜。
9. 菜量是否过多（高于容器可见内部约 85%），是否过满或溢出容器。
10. 是否出现空盘/空碗感或大面积空容器。
11. 是否出现错误容器类型（例如应为 plate 却像 bowl，或反之）。
12. 是否为 45 度俯拍商品摄影角度，而非顶视图/正俯视。
13. 菜品是否明显灰暗、发白、发干、缺乏食欲；是否出现过度饱和或不自然颜色。
14. 是否出现筷子、勺子、桌布、餐垫、文字、水印、复杂背景或额外道具。
15. 是否出现容器样式变化、盘沿/碗沿比例不一致、容器颜色与模板不符等问题。
16. 菜品内容是否接近目标菜品的主要食材、颜色、形态和烹饪特征（dish_matches_reference）。
17. 是否符合纯白背景、45度俯拍、真实商品摄影风格。

以下任一问题成立时，对应字段必须为 false，且该图应判为不合格：
- 容器样式不一致
- 容器角度与固定参考不一致
- 容器颜色与模板不符（container_color_mismatch：非浅米白/暖米白/米杏色，或误用纯白/亮白瓷）
- 容器非哑光陶瓷风格
- 菜品不居中
- 菜量过少或过多（不在约 70%-85%）
- 容器不在画面中心
- 错误容器类型
- 菜品与参考图差异过大（食材、颜色、质感、摆盘明显不符）
- 顶视图/正俯视
- 明显缺乏食欲感或过度饱和

只返回 JSON，格式如下：
{{
  "container_matches_fixed": true,
  "container_color_matches_template": true,
  "container_matte_ceramic": true,
  "container_centered": true,
  "container_angle_matches_fixed": true,
  "dish_centered_in_container": true,
  "dish_offset": false,
  "food_amount_ok": true,
  "food_amount_in_range": true,
  "food_not_overfilled": true,
  "not_empty_container": true,
  "correct_container_type": true,
  "dish_matches_reference": true,
  "angle_45_degree": true,
  "food_appetizing": true,
  "food_not_oversaturated": true,
  "no_props_text_watermark": true,
  "container_style_consistent": true,
  "dish_correct": true,
  "container_correct": true,
  "product_standard": true,
  "score": 90,
  "feedback": "简短中文说明",
  "issues": ["问题1", "问题2"]
}}
""".strip()


def evaluate_gpt_pass(parsed: dict, pass_score: int) -> bool:
    score = int(parsed.get("score", 0))
    if score < pass_score:
        return False

    for field in CRITICAL_GPT_FIELDS:
        if not bool(parsed.get(field)):
            return False

    if bool(parsed.get("dish_offset")):
        return False

    legacy_checks = (
        parsed.get("dish_correct"),
        parsed.get("container_correct"),
        parsed.get("product_standard"),
    )
    if any(value is not None and not bool(value) for value in legacy_checks):
        return False

    return True


def inspect_with_gpt(
    client: OpenAI,
    config: dict,
    image_path: Path,
    dish_name: str,
    container_type: str,
    opencv_issues: str,
) -> dict:
    model = config["gpt_qc"].get("model", "gpt-4o")
    prompt = build_gpt_prompt(dish_name, container_type, opencv_issues)
    response = client.chat.completions.create(
        model=model,
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {"url": encode_image_file_for_data_url(image_path)},
                    },
                ],
            }
        ],
        response_format={"type": "json_object"},
    )
    content = response.choices[0].message.content or "{}"
    parsed = json.loads(content)
    score = int(parsed.get("score", 0))
    pass_score = int(config["gpt_qc"]["pass_score"])
    passed = evaluate_gpt_pass(parsed, pass_score)
    feedback = parsed.get("feedback", "")
    issues = parsed.get("issues") or []
    if issues and not feedback:
        feedback = "; ".join(str(item) for item in issues)
    return {
        "passed": passed,
        "score": score,
        "dish_correct": bool(parsed.get("dish_correct")),
        "container_correct": bool(parsed.get("container_correct")),
        "product_standard": bool(parsed.get("product_standard")),
        "feedback": feedback,
        "raw_json": content,
    }


def write_report(rows: list[dict]) -> None:
    config = load_config()
    log_path = resolve_path(config["paths"]["logs_dir"]) / "qc_gpt_report.csv"
    with open(log_path, "w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=GPT_FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def route_images(config: dict, rows: list[dict], route: bool) -> None:
    if not route:
        return

    passed_dir = resolve_path(config["paths"]["output_passed"])
    failed_dir = resolve_path(config["paths"]["output_failed"])
    candidates_dir = resolve_path(config["paths"]["output_candidates"])

    dishes_best: dict[str, dict] = {}
    for row in rows:
        if row["passed"] != "true":
            continue
        dish_id = row["dish_id"]
        current = dishes_best.get(dish_id)
        if current is None or int(row["score"]) > int(current["score"]):
            dishes_best[dish_id] = row

    routed_passed = 0
    routed_failed = 0
    for row in rows:
        image_path = resolve_path(row["image_path"])
        if not image_path.exists():
            continue
        dish_id = row["dish_id"]
        if row["passed"] == "true" and dishes_best.get(dish_id) is row:
            target = passed_dir / image_path.name
            shutil.move(str(image_path), target)
            routed_passed += 1
        elif image_path.exists():
            target = failed_dir / image_path.name
            shutil.move(str(image_path), target)
            routed_failed += 1

    print(
        f"Routing finished: {routed_passed} moved to passed/, "
        f"{routed_failed} moved to failed/."
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="Run GPT QC on candidate images.")
    parser.add_argument(
        "--no-route",
        action="store_true",
        help="Only write GPT QC report without moving files.",
    )
    args = parser.parse_args()

    config = load_config()
    ensure_output_dirs(config)
    dishes = load_dishes(config)
    dish_map = dishes.set_index("dish_id").to_dict("index")
    opencv_results = load_opencv_results()
    candidates = list_candidate_images(config)

    if not candidates:
        print("No candidate images found for GPT QC.")
        write_report([])
        return 0

    client = OpenAI(api_key=get_api_key())
    rows: list[dict] = []
    passed_count = 0

    for image_path in candidates:
        meta = parse_candidate_filename(image_path.name)
        if not meta:
            print(f"skip unrecognized filename: {image_path.name}")
            continue

        dish_id = meta["dish_id"]
        dish_info = dish_map.get(dish_id)
        if not dish_info:
            print(f"skip unknown dish_id: {dish_id}")
            continue

        opencv_row = opencv_results.get(image_path.name, {})
        opencv_passed = opencv_row.get("passed", "false").lower() == "true"
        opencv_issues = opencv_row.get("issues", "")

        if not opencv_passed:
            result = {
                "passed": False,
                "score": 0,
                "dish_correct": False,
                "container_correct": False,
                "product_standard": False,
                "feedback": f"未通过 OpenCV 预检: {opencv_issues or '未知问题'}",
                "raw_json": json.dumps(
                    {"skipped_gpt": True, "opencv_issues": opencv_issues},
                    ensure_ascii=False,
                ),
            }
        else:
            try:
                result = inspect_with_gpt(
                    client,
                    config,
                    image_path,
                    dish_info["dish_name"],
                    dish_info["container_type"],
                    opencv_issues,
                )
            except Exception as exc:  # noqa: BLE001
                result = {
                    "passed": False,
                    "score": 0,
                    "dish_correct": False,
                    "container_correct": False,
                    "product_standard": False,
                    "feedback": f"GPT 质检失败: {exc}",
                    "raw_json": json.dumps({"error": str(exc)}, ensure_ascii=False),
                }

        row = {
            "image_path": str(image_path.relative_to(resolve_path("."))),
            "dish_id": dish_id,
            "dish_name": dish_info["dish_name"],
            "container_type": dish_info["container_type"],
            "attempt": meta["attempt"],
            "candidate_idx": meta["candidate_idx"],
            "passed": str(result["passed"]).lower(),
            "score": result["score"],
            "dish_correct": str(result["dish_correct"]).lower(),
            "container_correct": str(result["container_correct"]).lower(),
            "product_standard": str(result["product_standard"]).lower(),
            "feedback": result["feedback"],
            "raw_json": result["raw_json"],
            "timestamp": utc_now(),
        }
        rows.append(row)
        if result["passed"]:
            passed_count += 1
        print(
            f"{image_path.name}: "
            f"{'PASS' if result['passed'] else 'FAIL'} "
            f"score={result['score']} ({result['feedback']})"
        )

    write_report(rows)
    route_images(config, rows, route=not args.no_route)
    print(f"GPT QC finished: {passed_count}/{len(rows)} passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
