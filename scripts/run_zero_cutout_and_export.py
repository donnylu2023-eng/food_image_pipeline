"""Run Zero placement + cutout + URL export.

Strategies:

1. food_only — local food-only cutout, place on Zero template plate:
   05_cutout_food_only.py -> zero_batch_place_food.py -> export

2. zero_plate_cutout — keep plate+food, remove outer white background:
   05_cutout_plate_and_food.py (local, same visual goal as Zero 一键抠图) ->
   zero_batch_place_food.py -> export

Note: Zero MCP invoke_plugin only opens the 一键抠图 UI and does NOT batch-apply
cutout headlessly (plugin has no aiCapabilities). Use --use-zero-plugin-cutout only
if you will confirm cutout manually in Zero while the script waits.

Example:
  NO_PROXY=127.0.0.1,localhost python3 scripts/run_zero_cutout_and_export.py \\
    --mode apply --strategy zero_plate_cutout \\
    --design-url 'https://relay.jd.com/file/design?id=1998737333305757698&page_id=2619%3A4' \\
    --start-id 0001 --end-id 0005 --overwrite
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PYTHON = sys.executable


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Zero placement + cutout + URL export (food_only or zero_plate_cutout)."
    )
    parser.add_argument("--mode", choices=("dry_run", "apply"), default="dry_run")
    parser.add_argument(
        "--strategy",
        choices=("food_only", "zero_plate_cutout"),
        default="food_only",
        help="food_only: transparent food on template. zero_plate_cutout: plate+food, no outer white bg.",
    )
    parser.add_argument("--start-id", default="")
    parser.add_argument("--end-id", default="")
    parser.add_argument("--dish-id", action="append", default=[])
    parser.add_argument(
        "--design-url",
        default="",
        help="Override Zero design URL (must match the page open in Zero desktop).",
    )
    parser.add_argument("--overwrite", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument(
        "--skip-local-cutout",
        action="store_true",
        help="Skip local cutout step (food_only or zero_plate_cutout).",
    )
    parser.add_argument(
        "--skip-place",
        action="store_true",
        help="Skip zero_batch_place_food.py.",
    )
    parser.add_argument(
        "--use-zero-plugin-cutout",
        action="store_true",
        help="After place, try Zero 一键抠图 plugin (UI/manual; verifies imageHash change).",
    )
    parser.add_argument(
        "--skip-zero-cutout",
        action="store_true",
        help="Skip zero_batch_cutout_in_design.py.",
    )
    parser.add_argument("--skip-export", action="store_true")
    parser.add_argument(
        "--candidates-dir",
        default="output/candidates",
        help="Full AI PNGs input.",
    )
    parser.add_argument(
        "--cutout-dir",
        default="output/cutout",
        help="Local food-only cutout dir (food_only strategy).",
    )
    parser.add_argument(
        "--cutout-plate-dir",
        default="output/cutout_plate",
        help="Local plate+food cutout dir (zero_plate_cutout strategy).",
    )
    parser.add_argument(
        "--cutout-plate-method",
        default="clean_white_bg",
        choices=("clean_white_bg", "template_mask", "rembg", "hybrid", "ai_matting"),
        help="Method for 05_cutout_plate_and_food.py (default: clean_white_bg).",
    )
    parser.add_argument(
        "--cutout-sleep-seconds",
        type=float,
        default=None,
        help="Pause between Zero plugin cutout invocations.",
    )
    parser.add_argument(
        "--cutout-wait-seconds",
        type=float,
        default=None,
        help="Wait for imageHash change when using Zero plugin cutout.",
    )
    return parser.parse_args()


def build_id_range_args(args: argparse.Namespace) -> list[str]:
    extra: list[str] = []
    if args.start_id and args.end_id:
        extra.extend(["--start-id", args.start_id, "--end-id", args.end_id])
    for dish_id in args.dish_id:
        extra.extend(["--dish-id", dish_id])
    return extra


def build_zero_args(args: argparse.Namespace) -> list[str]:
    extra = build_id_range_args(args)
    if args.design_url.strip():
        extra.extend(["--design-url", args.design_url.strip()])
    return extra


def run_step(script: str, step_args: list[str]) -> int:
    command = [PYTHON, str(SCRIPTS / script), *step_args]
    print(f"\n>>> {' '.join(command)}", flush=True)
    return int(subprocess.run(command, cwd=ROOT).returncode)


def main() -> int:
    args = parse_args()
    id_range_args = build_id_range_args(args)
    zero_args = build_zero_args(args)

    use_zero_plate_cutout = args.strategy == "zero_plate_cutout"
    run_zero_plugin = args.use_zero_plugin_cutout and not args.skip_zero_cutout

    if not args.skip_local_cutout:
        if use_zero_plate_cutout:
            local_args = [
                "--input-dir",
                args.candidates_dir,
                "--output-dir",
                args.cutout_plate_dir,
                "--method",
                args.cutout_plate_method,
                *id_range_args,
            ]
            if args.mode == "apply" and args.overwrite:
                local_args.append("--overwrite")
            code = run_step("05_cutout_plate_and_food.py", local_args)
            if code != 0:
                print(f"Stopped at 05_cutout_plate_and_food.py (exit {code})")
                return code
        else:
            local_args = [
                "--input-dir",
                args.candidates_dir,
                "--output-dir",
                args.cutout_dir,
                *id_range_args,
            ]
            if args.mode == "apply" and args.overwrite:
                local_args.append("--overwrite")
            code = run_step("05_cutout_food_only.py", local_args)
            if code != 0:
                print(f"Stopped at 05_cutout_food_only.py (exit {code})")
                return code

    if not args.skip_place:
        place_dir = (
            args.cutout_plate_dir
            if use_zero_plate_cutout
            else args.cutout_dir
        )
        image_pref = "plate_cutout" if use_zero_plate_cutout else "food_cutout"
        place_args = [
            "--mode",
            args.mode,
            "--cutout-dir",
            place_dir,
            "--image-preference",
            image_pref,
            *zero_args,
        ]
        if use_zero_plate_cutout:
            place_args.append("--hide-template-ceramic")
        if args.mode == "apply":
            place_args.append("--overwrite")
        if args.verbose:
            place_args.append("--verbose")
        code = run_step("zero_batch_place_food.py", place_args)
        if code != 0:
            print(f"Stopped at zero_batch_place_food.py (exit {code})")
            return code

    if run_zero_plugin:
        cutout_args = [
            "--mode",
            args.mode,
            "--source",
            "zero_frames",
            "--method",
            "auto",
            "--require-hash-change",
            *zero_args,
        ]
        if args.cutout_sleep_seconds is not None:
            cutout_args.extend(["--sleep-seconds", str(args.cutout_sleep_seconds)])
        if args.cutout_wait_seconds is not None:
            cutout_args.extend(["--wait-seconds", str(args.cutout_wait_seconds)])
        if args.verbose:
            cutout_args.append("--verbose")
        code = run_step("zero_batch_cutout_in_design.py", cutout_args)
        if code != 0 and args.mode == "apply":
            print(f"Stopped at zero_batch_cutout_in_design.py (exit {code})")
            return code

    if not args.skip_export:
        export_args = ["--mode", args.mode, *zero_args]
        if args.mode == "apply" and args.overwrite:
            export_args.append("--overwrite")
        if args.verbose:
            export_args.append("--verbose")
        code = run_step("zero_export_png_urls_to_excel.py", export_args)
        if code != 0:
            print(f"Stopped at zero_export_png_urls_to_excel.py (exit {code})")
            return code

    if use_zero_plate_cutout:
        print(
            "\nPipeline finished: local plate+food cutout -> Zero place -> URL export."
        )
        if not run_zero_plugin:
            print(
                "Zero 一键抠图 plugin was skipped (MCP cannot batch-apply it headlessly)."
            )
    else:
        print("\nPipeline finished: local food cutout -> Zero place -> URL export.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
