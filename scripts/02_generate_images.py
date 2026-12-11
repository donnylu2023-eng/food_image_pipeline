"""Generate candidate food images via configurable image providers."""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from image_provider import generate_image, resolve_model_name, resolve_provider_name
from providers.company_gemini_provider import (
    is_deferred_retry_failure_kind as is_gemini_deferred_retry_failure_kind,
    print_company_gemini_startup,
    sleep_before_retry_pass as gemini_sleep_before_retry_pass,
)
from providers.company_gpt_image_edit_provider import (
    is_deferred_retry_failure_kind as is_gpt_edit_deferred_retry_failure_kind,
    print_startup as print_gpt_image_edit_startup,
    sleep_before_retry_pass as gpt_edit_sleep_before_retry_pass,
)
from providers.jd_lingjing_provider import (
    MODEL_FAMILY_KLING_V2_IMG2IMG,
    resolve_model_family as resolve_jd_lingjing_model_family,
)
from utils import (
    GenerationStatusRecorder,
    append_csv_log,
    build_core_generation_prompt,
    build_core_image_role_suffix,
    candidate_filename,
    container_asset_path,
    dish_has_passed_image,
    ensure_output_dirs,
    format_dish_id,
    format_failed_dish_id_summary,
    list_candidate_images,
    load_config,
    load_dishes,
    read_failed_dish_ids,
    resolve_container_reference_url,
    resolve_dish_reference,
    resolve_path,
    utc_now,
    write_failed_dish_ids,
    DishReferenceImageResult,
)

SLEEP_BETWEEN_DISHES = 2.0
COMPANY_PROVIDER_MIN_SLEEP_BETWEEN_DISHES = 10.0


def is_deferred_retry_failure_kind(failure_kind: str | None) -> bool:
    return (
        is_gemini_deferred_retry_failure_kind(failure_kind)
        or is_gpt_edit_deferred_retry_failure_kind(failure_kind)
    )


def sleep_before_company_retry_pass(config: dict) -> None:
    provider_name = resolve_provider_name(config)
    if provider_name == "company_gemini":
        gemini_sleep_before_retry_pass(config)
    elif provider_name == "company_gpt_image_edit":
        gpt_edit_sleep_before_retry_pass(config)

GENERATION_FIELDS = [
    "dish_id",
    "dish_name",
    "container_type",
    "attempt",
    "candidate_idx",
    "output_path",
    "status",
    "provider",
    "model",
    "api_try",
    "timestamp",
    "error",
]


def log_generation_event(
    *,
    dish_id: str,
    dish_name: str,
    container_type: str,
    attempt: int,
    candidate_idx: int,
    output_path: Path,
    status: str,
    provider: str = "",
    model: str = "",
    error: str = "",
) -> None:
    append_csv_log(
        "generation_log.csv",
        GENERATION_FIELDS,
        {
            "dish_id": dish_id,
            "dish_name": dish_name,
            "container_type": container_type,
            "attempt": attempt,
            "candidate_idx": candidate_idx,
            "output_path": str(output_path.relative_to(resolve_path("."))),
            "status": status,
            "provider": provider,
            "model": model,
            "api_try": 1,
            "timestamp": utc_now(),
            "error": error,
        },
    )


def request_image_once(
    config: dict,
    *,
    ref_path: Path,
    container_path: Path,
    prompt: str,
    dish_id: str,
    dish_name: str,
    container_type: str,
    attempt: int,
    candidate_idx: int,
    output_path: Path,
    container_reference_url: str | None = None,
    reference_image_url: str | None = None,
    container_type_for_provider: str | None = None,
    dish_visual_desc: str = "",
    dish_reference: DishReferenceImageResult | None = None,
) -> tuple[bool, str | None]:
    provider_name = resolve_provider_name(config)
    model_name = resolve_model_name(config)
    is_retry = attempt > 0
    if provider_name in {"company_gemini", "company_gpt_image_edit"}:
        full_prompt = prompt
    elif (
        provider_name == "jd_lingjing"
        and resolve_jd_lingjing_model_family(config) == MODEL_FAMILY_KLING_V2_IMG2IMG
    ):
        full_prompt = prompt
    else:
        full_prompt = (
            f"{prompt}\n\n"
            f"{build_core_image_role_suffix(container_type=container_type_for_provider, is_retry=is_retry)}"
        )

    result = generate_image(
        config,
        prompt=full_prompt,
        reference_path=container_path,
        container_path=container_path,
        container_reference_url=container_reference_url,
        reference_image_url=None,
        container_type=container_type_for_provider,
        is_retry=is_retry,
        dish_name=dish_name,
        dish_visual_desc=dish_visual_desc,
        dish_id=dish_id,
        dish_reference_bytes=dish_reference.image_bytes if dish_reference else None,
        dish_reference_mime=dish_reference.mime_type if dish_reference else None,
    )
    result_provider = str(result.meta.get("provider", provider_name))
    result_model = str(result.meta.get("model", model_name))

    if result.success and result.image_bytes:
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_bytes(result.image_bytes)
        log_generation_event(
            dish_id=dish_id,
            dish_name=dish_name,
            container_type=container_type,
            attempt=attempt,
            candidate_idx=candidate_idx,
            output_path=output_path,
            status="success",
            provider=result_provider,
            model=result_model,
        )
        print(f"  generated {output_path.name}")
        return True, None

    error_message = result.error or "Unknown image generation error"
    failure_kind = str(result.meta.get("failure_kind", "") or "").strip() or None
    status = (
        "temporary_api_error"
        if is_deferred_retry_failure_kind(failure_kind)
        else "failed"
    )
    log_generation_event(
        dish_id=dish_id,
        dish_name=dish_name,
        container_type=container_type,
        attempt=attempt,
        candidate_idx=candidate_idx,
        output_path=output_path,
        status=status,
        provider=result_provider,
        model=result_model,
        error=f"[{result_provider}/{result_model}] {error_message}",
    )
    if status == "temporary_api_error":
        print(
            f"  temporary_api_error {dish_id} cand {candidate_idx}: {error_message}"
        )
    else:
        print(f"  failed {dish_id} cand {candidate_idx}: {error_message}")
    return False, failure_kind


def relative_output_path(path: Path) -> str:
    return str(path.relative_to(resolve_path(".")))


def first_generated_output_path(
    config: dict,
    dish_id: str,
    attempt: int,
) -> str:
    candidates_dir = resolve_path(config["paths"]["output_candidates"])
    matches = sorted(candidates_dir.glob(f"{dish_id}_attempt{attempt}_cand*.png"))
    if not matches:
        return ""
    return relative_output_path(matches[0])


def generate_for_dish(
    config: dict,
    dish_id: str,
    dish_name: str,
    container_type: str,
    attempt: int,
    *,
    force: bool = False,
    dish_reference: DishReferenceImageResult | None = None,
    dish_visual_desc: str = "",
    status_recorder: GenerationStatusRecorder | None = None,
) -> tuple[int, str]:
    candidates_dir = resolve_path(config["paths"]["output_candidates"])
    existing = sorted(candidates_dir.glob(f"{dish_id}_attempt{attempt}_cand*.png"))
    if existing and not force:
        print(f"  skip {dish_id}: attempt {attempt} candidates already exist")
        if status_recorder is not None:
            status_recorder.record(
                dish_id=dish_id,
                dish_name=dish_name,
                status="skipped",
                reason="output_exists",
                output_path=relative_output_path(existing[0]),
            )
        return 0, "skipped"

    if dish_reference is None or not dish_reference.image_bytes:
        print(f"  failed {dish_id}: reference_url_missing")
        if status_recorder is not None:
            status_recorder.record(
                dish_id=dish_id,
                dish_name=dish_name,
                status="skipped",
                reason="reference_url_missing",
            )
        return 0, "failed"

    container_reference_url, container_error = resolve_container_reference_url(
        config, container_type
    )
    if container_error:
        print(f"  failed {dish_id}: {container_error}")
        if status_recorder is not None:
            status_recorder.record(
                dish_id=dish_id,
                dish_name=dish_name,
                status="failed",
                reason=container_error,
            )
        return 0, "failed"

    container_path = container_asset_path(config, container_type)
    if resolve_provider_name(config) in {"company_gemini", "company_gpt_image_edit"}:
        prompt = ""
    else:
        prompt = build_core_generation_prompt(
            dish_name, container_type, dish_visual_desc
        )
    image_cfg = config["image"]
    generated = 0
    attempted = False
    last_failure_kind: str | None = None

    for candidate_idx in range(1, image_cfg["candidates_per_dish"] + 1):
        output_path = candidates_dir / candidate_filename(
            dish_id, attempt, candidate_idx
        )
        if output_path.exists() and not force:
            continue

        if force and output_path.exists():
            output_path.unlink()

        attempted = True
        success, failure_kind = request_image_once(
            config,
            ref_path=container_path,
            container_path=container_path,
            prompt=prompt,
            dish_id=dish_id,
            dish_name=dish_name,
            container_type=container_type,
            attempt=attempt,
            candidate_idx=candidate_idx,
            output_path=output_path,
            container_reference_url=container_reference_url,
            container_type_for_provider=container_type,
            dish_visual_desc=dish_visual_desc,
            dish_reference=dish_reference,
        )
        if success:
            generated += 1
        else:
            last_failure_kind = failure_kind
            if resolve_provider_name(config) in {
                "company_gemini",
                "company_gpt_image_edit",
            }:
                break
            if is_deferred_retry_failure_kind(failure_kind):
                break

    if not attempted:
        if status_recorder is not None:
            status_recorder.record(
                dish_id=dish_id,
                dish_name=dish_name,
                status="skipped",
                reason="output_exists",
                output_path=first_generated_output_path(config, dish_id, attempt),
            )
        return 0, "skipped"
    if generated > 0:
        if status_recorder is not None:
            status_recorder.record(
                dish_id=dish_id,
                dish_name=dish_name,
                status="generated",
                output_path=first_generated_output_path(config, dish_id, attempt),
            )
        return generated, "success"
    if is_deferred_retry_failure_kind(last_failure_kind):
        if status_recorder is not None:
            status_recorder.record(
                dish_id=dish_id,
                dish_name=dish_name,
                status="failed",
                reason="temporary_api_error",
            )
        return 0, "temporary_api_error"
    if status_recorder is not None:
        status_recorder.record(
            dish_id=dish_id,
            dish_name=dish_name,
            status="failed",
            reason="generation_failed",
        )
    return 0, "failed"


def resolve_target_dish_ids(
    args: argparse.Namespace,
    config: dict,
) -> set[str] | None:
    explicit_ids = {format_dish_id(dish_id) for dish_id in args.dish_id}
    if args.retry_failed:
        failed_ids = set(read_failed_dish_ids(config))
        if explicit_ids:
            return failed_ids & explicit_ids
        return failed_ids
    if explicit_ids:
        return explicit_ids
    return None


def resolve_sleep_between_dishes(config: dict) -> float:
    base = float(config["image"].get("sleep_between_dishes", 2))
    if resolve_provider_name(config) in {"company_gemini", "company_gpt_image_edit"}:
        return max(base, COMPANY_PROVIDER_MIN_SLEEP_BETWEEN_DISHES)
    return base


def sleep_before_next_dish(index: int, total: int) -> None:
    if index >= total - 1:
        return
    print(f"  sleeping {SLEEP_BETWEEN_DISHES}s before next dish")
    time.sleep(SLEEP_BETWEEN_DISHES)


def collect_rows_to_process(
    dishes,
    *,
    target_ids: set[str] | None,
    retry_failed: bool,
    attempt: int,
    force: bool,
    limit: int | None,
    config: dict,
    status_recorder: GenerationStatusRecorder | None = None,
) -> list:
    dish_rows = list(dishes.iterrows())
    if not retry_failed and limit is not None and limit > 0:
        dish_rows = dish_rows[:limit]

    rows_to_process: list = []
    for _, row in dish_rows:
        dish_id = row["dish_id"]
        if target_ids is not None and dish_id not in target_ids:
            continue
        if (
            not retry_failed
            and attempt == 0
            and dish_has_passed_image(config, dish_id)
            and not force
        ):
            print(f"skip {dish_id}: already has passed image")
            if status_recorder is not None:
                status_recorder.record(
                    dish_id=dish_id,
                    dish_name=row["dish_name"],
                    status="skipped",
                    reason="output_exists",
                )
            continue
        rows_to_process.append(row)
    return rows_to_process


def run_generation_round(
    config: dict,
    *,
    rows_to_process: list,
    attempt: int,
    force: bool,
    mode_label: str,
    status_recorder: GenerationStatusRecorder | None = None,
) -> tuple[int, set[str], set[str]]:
    total_generated = 0
    round_failed: set[str] = set()
    round_deferred: set[str] = set()

    for index, row in enumerate(rows_to_process):
        dish_id = row["dish_id"]
        print(
            f"generating {dish_id} ({row['dish_name']}) attempt {attempt} "
            f"[{mode_label}]"
        )
        container_type = row["container_type"]
        dish_ref, ref_error = resolve_dish_reference(config, row)
        if ref_error:
            print(f"  failed {dish_id}: {ref_error}")
            candidates_dir = resolve_path(config["paths"]["output_candidates"])
            log_generation_event(
                dish_id=dish_id,
                dish_name=row["dish_name"],
                container_type=container_type,
                attempt=attempt,
                candidate_idx=1,
                output_path=candidates_dir / candidate_filename(dish_id, attempt, 1),
                status="failed",
                provider=resolve_provider_name(config),
                model=resolve_model_name(config),
                error=ref_error,
            )
            if status_recorder is not None:
                status_recorder.record(
                    dish_id=dish_id,
                    dish_name=row["dish_name"],
                    status="skipped",
                    reason=ref_error,
                )
            round_failed.add(dish_id)
            sleep_before_next_dish(index, len(rows_to_process))
            continue
        dish_visual_desc = str(row.get("dish_visual_desc", "") or "").strip()
        generated, outcome = generate_for_dish(
            config,
            dish_id,
            row["dish_name"],
            container_type,
            attempt,
            force=force,
            dish_reference=dish_ref,
            dish_visual_desc=dish_visual_desc,
            status_recorder=status_recorder,
        )
        total_generated += generated

        if outcome == "success":
            round_failed.discard(dish_id)
            round_deferred.discard(dish_id)
        elif outcome == "temporary_api_error":
            round_failed.add(dish_id)
            round_deferred.add(dish_id)
            print(
                f"  keep failed without immediate retry after temporary API error: {dish_id}"
            )
        elif outcome == "failed":
            round_failed.add(dish_id)
            print(f"  continue to next dish after failure: {dish_id}")

        if outcome in {"success", "failed", "temporary_api_error"}:
            sleep_before_next_dish(index, len(rows_to_process))

    return total_generated, round_failed, round_deferred


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate candidate dish images.")
    parser.add_argument("--attempt", type=int, default=0, help="Generation attempt number.")
    parser.add_argument(
        "--dish-id",
        action="append",
        default=[],
        help="Only generate for specific dish IDs. Can be repeated.",
    )
    parser.add_argument(
        "--retry-failed",
        action="store_true",
        help="Retry dish_ids listed in logs/failed_dish_ids.txt.",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Regenerate even if candidate files already exist.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="Process only the first N dishes (or first N failed dish_ids with --retry-failed).",
    )
    parser.add_argument(
        "--excel-path",
        default="",
        help="Override Excel path (default: config paths.excel).",
    )
    parser.add_argument(
        "--no-auto-retry",
        action="store_true",
        help="Skip automatic retry pass after the first pass completes.",
    )
    parser.add_argument(
        "--panel-task",
        action="store_true",
        help="Write logs/generation_status.csv and logs/skipped_dish_ids.txt for this run.",
    )
    args = parser.parse_args()

    if args.retry_failed:
        args.force = True

    config = load_config()
    ensure_output_dirs(config)
    excel_override = args.excel_path.strip() or None
    dishes = load_dishes(config, excel_path=excel_override)
    global SLEEP_BETWEEN_DISHES
    SLEEP_BETWEEN_DISHES = resolve_sleep_between_dishes(config)
    provider_name = resolve_provider_name(config)
    model_name = resolve_model_name(config)
    print(f"Image provider: {provider_name} (model: {model_name})")
    if provider_name == "company_gemini":
        print_company_gemini_startup(config)
    elif provider_name == "company_gpt_image_edit":
        print_gpt_image_edit_startup(config)

    status_recorder = GenerationStatusRecorder(
        config,
        provider_name,
        enabled=args.panel_task,
    )

    if args.retry_failed:
        failed_ids = read_failed_dish_ids(config)
        if args.dish_id:
            target_ids = {format_dish_id(dish_id) for dish_id in args.dish_id}
            failed_ids = sorted(set(failed_ids) & target_ids)
        if args.limit is not None and args.limit > 0:
            failed_ids = failed_ids[: args.limit]
        if not failed_ids:
            print("No failed dishes found in logs/failed_dish_ids.txt.")
            return 0
        print(f"Retrying failed dish_ids: {format_failed_dish_id_summary(failed_ids)}")
        target_ids = set(failed_ids)
    else:
        target_ids = resolve_target_dish_ids(args, config)

    rows_to_process = collect_rows_to_process(
        dishes,
        target_ids=target_ids,
        retry_failed=args.retry_failed,
        attempt=args.attempt,
        force=args.force,
        limit=args.limit,
        config=config,
        status_recorder=status_recorder,
    )

    if args.retry_failed:
        if provider_name in {"company_gemini", "company_gpt_image_edit"}:
            sleep_before_company_retry_pass(config)
        total_generated, round_failed, _round_deferred = run_generation_round(
            config,
            rows_to_process=rows_to_process,
            attempt=args.attempt,
            force=args.force,
            mode_label="retry pass",
            status_recorder=status_recorder,
        )
        if total_generated == 0 and not list_candidate_images(config):
            print("No candidate images were generated.")
        else:
            print(f"Generation finished. New images: {total_generated}")

        write_failed_dish_ids(config, round_failed)
        print(
            "Remaining failed dish_ids after retry pass: "
            f"{format_failed_dish_id_summary(sorted(round_failed))}"
        )
        status_recorder.flush()
        return 0

    total_generated, first_pass_failed, first_pass_deferred = run_generation_round(
        config,
        rows_to_process=rows_to_process,
        attempt=args.attempt,
        force=args.force,
        mode_label="first pass",
        status_recorder=status_recorder,
    )

    write_failed_dish_ids(config, first_pass_failed)
    print(
        "Failed dish_ids after first pass: "
        f"{format_failed_dish_id_summary(sorted(first_pass_failed))}"
    )
    if first_pass_deferred:
        print(
            "Deferred-retry dish_ids after first pass: "
            f"{format_failed_dish_id_summary(sorted(first_pass_deferred))}"
        )

    remaining_failed = set(first_pass_failed)
    retryable_failed = first_pass_failed - first_pass_deferred
    if retryable_failed and not args.no_auto_retry:
        retry_attempt = args.attempt + 1
        print(
            "Retrying failed dish_ids: "
            f"{format_failed_dish_id_summary(sorted(retryable_failed))}"
        )
        if first_pass_deferred:
            print(
                "Skipping immediate retry for temporary API error dish_ids: "
                f"{format_failed_dish_id_summary(sorted(first_pass_deferred))}"
            )
        if provider_name in {"company_gemini", "company_gpt_image_edit"}:
            sleep_before_company_retry_pass(config)
        retry_rows = [
            row
            for _, row in dishes.iterrows()
            if row["dish_id"] in retryable_failed
        ]
        retry_generated, remaining_failed, _retry_deferred = run_generation_round(
            config,
            rows_to_process=retry_rows,
            attempt=retry_attempt,
            force=True,
            mode_label="retry pass",
            status_recorder=status_recorder,
        )
        remaining_failed |= first_pass_deferred
        total_generated += retry_generated
        write_failed_dish_ids(config, remaining_failed)
        print(
            "Remaining failed dish_ids after retry pass: "
            f"{format_failed_dish_id_summary(sorted(remaining_failed))}"
        )
    elif not first_pass_failed:
        print("Remaining failed dish_ids after retry pass: none")
    elif not retryable_failed:
        print(
            "Auto retry pass skipped for rate-limited failures. "
            f"Remaining failed dish_ids: "
            f"{format_failed_dish_id_summary(sorted(remaining_failed))}"
        )

    if total_generated == 0 and not list_candidate_images(config):
        print("No candidate images were generated.")
    else:
        print(f"Generation finished. New images: {total_generated}")

    status_recorder.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
