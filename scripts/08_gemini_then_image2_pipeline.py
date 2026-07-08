"""Run Gemini first pass, then image2 fallback for remaining failures."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
GENERATE_SCRIPT = ROOT / "scripts" / "02_generate_images.py"
FALLBACK_LOG = ROOT / "logs" / "fallback_to_image2.txt"


def load_config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def save_config(config: dict) -> None:
    with open(ROOT / "config.yaml", "w", encoding="utf-8") as handle:
        yaml.safe_dump(config, handle, allow_unicode=True, sort_keys=False)


def set_provider(config: dict, provider: str) -> dict:
    config.setdefault("image", {})["provider"] = provider
    return config


def build_generate_cmd(args: argparse.Namespace, *, retry_failed: bool) -> list[str]:
    cmd = [sys.executable, str(GENERATE_SCRIPT), "--no-auto-retry"]
    if args.force:
        cmd.append("--force")
    if retry_failed:
        cmd.append("--retry-failed")
    if getattr(args, "panel_task", False):
        cmd.append("--panel-task")
    for dish_id in args.dish_id:
        cmd.extend(["--dish-id", dish_id])
    if args.limit is not None:
        cmd.extend(["--limit", str(args.limit)])
    return cmd


def read_failed_ids() -> list[str]:
    path = ROOT / "logs" / "failed_dish_ids.txt"
    if not path.exists():
        return []
    ids: list[str] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text:
            ids.append(text)
    return ids


def write_fallback_list(dish_ids: list[str]) -> None:
    FALLBACK_LOG.parent.mkdir(parents=True, exist_ok=True)
    FALLBACK_LOG.write_text("\n".join(dish_ids) + ("\n" if dish_ids else ""), encoding="utf-8")


def run_step(cmd: list[str]) -> int:
    print(f"\n>>> Running: {' '.join(cmd)}", flush=True)
    completed = subprocess.run(cmd, cwd=ROOT)
    return int(completed.returncode)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Gemini first pass, then image2 fallback for failures."
    )
    parser.add_argument("--dish-id", action="append", default=[])
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument(
        "--panel-task",
        action="store_true",
        help="Write generation_status.csv and skipped_dish_ids.txt for each generate step.",
    )
    args = parser.parse_args()

    original_config = load_config()
    config = yaml.safe_load(yaml.safe_dump(original_config))

    set_provider(config, "company_gemini")
    save_config(config)
    gemini_code = run_step(build_generate_cmd(args, retry_failed=False))

    failed_ids = read_failed_ids()
    write_fallback_list(failed_ids)
    if not failed_ids:
        print("No failures after Gemini pass. Skipping image2 fallback.")
        save_config(original_config)
        return gemini_code

    fallback_args = argparse.Namespace(
        dish_id=failed_ids,
        force=True,
        limit=None,
        panel_task=getattr(args, "panel_task", False),
    )
    set_provider(config, "company_gpt_image_edit")
    save_config(config)
    image2_code = run_step(build_generate_cmd(fallback_args, retry_failed=False))

    save_config(original_config)
    return max(gemini_code, image2_code)


if __name__ == "__main__":
    sys.exit(main())
