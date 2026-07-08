"""Retry failed dish generations with enhanced prompts."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from image_provider import generate_image, resolve_model_name, resolve_provider_name
from providers.company_gemini_provider import sleep_before_retry_pass
from providers.jd_lingjing_provider import (
    MODEL_FAMILY_KLING_V2_IMG2IMG,
    resolve_model_family as resolve_jd_lingjing_model_family,
)
from utils import (
    append_csv_log,
    build_core_image_role_suffix,
    build_retry_prompt,
    build_retry_strengthen_suffix,
    candidate_filename,
    collect_failure_reasons,
    container_asset_path,
    dish_has_passed_image,
    ensure_output_dirs,
    latest_qc_results,
    load_config,
    load_dishes,
    resolve_container_reference_url,
    resolve_dish_reference,
    resolve_path,
    utc_now,
)


RETRY_FIELDS = [
    "dish_id",
    "dish_name",
    "container_type",
    "attempt",
    "candidate_idx",
    "failure_reasons",
    "output_path",
    "status",
    "provider",
    "model",
    "timestamp",
    "error",
]


def failed_dish_ids(config: dict) -> dict[str, list[str]]:
    failed_dir = resolve_path(config["paths"]["output_failed"])
    qc_results = latest_qc_results(config)
    grouped: dict[str, list[str]] = {}

    for image_path in sorted(failed_dir.glob("*.png")):
        meta = image_path.name
        parsed = meta.split("_")
        if not parsed:
            continue
        dish_id = parsed[0]
        reasons = collect_failure_reasons(qc_results.get(image_path.name, {}))
        grouped.setdefault(dish_id, [])
        for reason in reasons:
            if reason not in grouped[dish_id]:
                grouped[dish_id].append(reason)
    return grouped


def cleanup_failed_for_dish(config: dict, dish_id: str) -> None:
    failed_dir = resolve_path(config["paths"]["output_failed"])
    for path in failed_dir.glob(f"{dish_id}_*.png"):
        path.unlink(missing_ok=True)


def regenerate_dish(
    config: dict,
    dish_id: str,
    dish_name: str,
    container_type: str,
    attempt: int,
    failure_reasons: list[str],
    *,
    reference_url: str = "",
    dish_visual_desc: str = "",
) -> int:
    candidates_dir = resolve_path(config["paths"]["output_candidates"])
    container_reference_url, container_error = resolve_container_reference_url(
        config, container_type
    )
    if container_error:
        print(f"  retry skipped {dish_id}: {container_error}")
        return 0

    dish_ref, ref_error = resolve_dish_reference(
        config,
        {
            "dish_id": dish_id,
            "dish_name": dish_name,
            "container_type": container_type,
            "reference_url": reference_url,
        },
    )
    if ref_error or dish_ref is None:
        print(f"  retry skipped {dish_id}: {ref_error or 'reference_url_missing'}")
        return 0

    container_path = container_asset_path(config, container_type)
    prompt = build_retry_prompt(
        config,
        dish_name,
        container_type,
        failure_reasons,
        dish_visual_desc=dish_visual_desc,
    )
    image_cfg = config["image"]
    generated = 0

    for candidate_idx in range(1, image_cfg["candidates_per_dish"] + 1):
        output_path = candidates_dir / candidate_filename(
            dish_id, attempt, candidate_idx
        )
        try:
            provider_name = resolve_provider_name(config)
            if provider_name in {"company_gemini", "company_gpt_image_edit"}:
                full_prompt = prompt
            elif (
                provider_name == "jd_lingjing"
                and resolve_jd_lingjing_model_family(config) == MODEL_FAMILY_KLING_V2_IMG2IMG
            ):
                full_prompt = (
                    f"{prompt}\n\n"
                    f"{build_retry_strengthen_suffix()}\n"
                    "请严格修正上次问题并生成新的标准商品图。"
                )
            else:
                full_prompt = (
                    f"{prompt}\n\n"
                    f"{build_core_image_role_suffix(is_retry=True)}\n"
                    f"{build_retry_strengthen_suffix()}\n"
                    "请严格修正上次问题并生成新的标准商品图。"
                )
            result = generate_image(
                config,
                prompt=full_prompt,
                reference_path=container_path,
                container_path=container_path,
                container_reference_url=container_reference_url,
                reference_image_url=None,
                container_type=container_type,
                is_retry=True,
                dish_name=dish_name,
                dish_visual_desc=dish_visual_desc,
                dish_id=dish_id,
                dish_reference_bytes=dish_ref.image_bytes,
                dish_reference_mime=dish_ref.mime_type,
            )
            provider_name = str(result.meta.get("provider", resolve_provider_name(config)))
            model_name = str(result.meta.get("model", resolve_model_name(config)))

            if not result.success or not result.image_bytes:
                error_message = result.error or "Unknown image generation error"
                raise RuntimeError(f"[{provider_name}/{model_name}] {error_message}")

            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_bytes(result.image_bytes)
            append_csv_log(
                "retry_log.csv",
                RETRY_FIELDS,
                {
                    "dish_id": dish_id,
                    "dish_name": dish_name,
                    "container_type": container_type,
                    "attempt": attempt,
                    "candidate_idx": candidate_idx,
                    "failure_reasons": " | ".join(failure_reasons),
                    "output_path": str(output_path.relative_to(resolve_path("."))),
                    "status": "success",
                    "provider": provider_name,
                    "model": model_name,
                    "timestamp": utc_now(),
                    "error": "",
                },
            )
            generated += 1
            print(f"  regenerated {output_path.name}")
        except Exception as exc:  # noqa: BLE001
            provider_name = resolve_provider_name(config)
            model_name = resolve_model_name(config)
            append_csv_log(
                "retry_log.csv",
                RETRY_FIELDS,
                {
                    "dish_id": dish_id,
                    "dish_name": dish_name,
                    "container_type": container_type,
                    "attempt": attempt,
                    "candidate_idx": candidate_idx,
                    "failure_reasons": " | ".join(failure_reasons),
                    "output_path": str(output_path.relative_to(resolve_path("."))),
                    "status": "failed",
                    "provider": provider_name,
                    "model": model_name,
                    "timestamp": utc_now(),
                    "error": f"[{provider_name}/{model_name}] {exc}",
                },
            )
            print(f"  retry failed {dish_id} cand {candidate_idx}: {exc}")

    return generated


def move_remaining_failed_to_review(config: dict) -> int:
    failed_dir = resolve_path(config["paths"]["output_failed"])
    review_dir = resolve_path(config["paths"]["output_review"])
    moved = 0
    for path in sorted(failed_dir.glob("*.png")):
        dish_id = path.name.split("_", 1)[0]
        if dish_has_passed_image(config, dish_id):
            path.unlink(missing_ok=True)
            continue
        target = review_dir / path.name
        path.replace(target)
        moved += 1
    return moved


def main() -> int:
    parser = argparse.ArgumentParser(description="Retry failed dish image generation.")
    parser.add_argument("--attempt", type=int, required=True, help="Retry attempt number.")
    parser.add_argument(
        "--move-to-review",
        action="store_true",
        help="Move remaining failed images to review/ instead of regenerating.",
    )
    args = parser.parse_args()

    config = load_config()
    ensure_output_dirs(config)

    if args.move_to_review:
        moved = move_remaining_failed_to_review(config)
        print(f"Moved {moved} images to review/.")
        return 0

    dishes = load_dishes(config)
    dish_map = dishes.set_index("dish_id").to_dict("index")
    failures = failed_dish_ids(config)
    if not failures:
        print("No failed dishes to retry.")
        return 0

    if resolve_provider_name(config) == "company_gemini":
        sleep_before_retry_pass(config)

    total_generated = 0

    for dish_id, reasons in failures.items():
        if dish_has_passed_image(config, dish_id):
            cleanup_failed_for_dish(config, dish_id)
            continue

        dish_info = dish_map.get(dish_id)
        if not dish_info:
            print(f"skip unknown dish_id in failed/: {dish_id}")
            continue

        print(f"retry {dish_id} attempt {args.attempt}: {reasons}")
        cleanup_failed_for_dish(config, dish_id)
        total_generated += regenerate_dish(
            config,
            dish_id,
            dish_info["dish_name"],
            dish_info["container_type"],
            args.attempt,
            reasons,
            reference_url=str(dish_info.get("reference_url", "")),
            dish_visual_desc=str(dish_info.get("dish_visual_desc", "") or "").strip(),
        )

    print(f"Retry finished. New images: {total_generated}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
