"""Check whether food_image_pipeline is ready to run.

Usage (from repo root):
  python3 scripts/check_skill_ready.py
  python3 scripts/check_skill_ready.py --check-zero
  python3 scripts/check_skill_ready.py --strict   # WARN on .env missing → fail
"""

from __future__ import annotations

import argparse
import importlib
import os
import socket
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
ROOT = SCRIPTS_DIR.parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from dotenv import load_dotenv

import yaml

REQUIRED_PACKAGES = [
    ("openai", "openai"),
    ("cv2", "opencv-python"),
    ("PIL", "Pillow"),
    ("pandas", "pandas"),
    ("openpyxl", "openpyxl"),
    ("yaml", "PyYAML"),
    ("dotenv", "python-dotenv"),
    ("numpy", "numpy"),
    ("requests", "requests"),
]

OPTIONAL_PACKAGES = [
    ("streamlit", "streamlit (app.py panel)"),
    ("rembg", "rembg (05_cutout_plate_and_food ai_matting)"),
]

PROVIDER_ENV: dict[str, list[str]] = {
    "company_gemini": ["COMPANY_AI_API_KEY", "COMPANY_AI_BASE_URL"],
    "company_gpt_image_edit": ["COMPANY_AI_API_KEY", "COMPANY_AI_BASE_URL"],
    "company_openai": ["COMPANY_AI_API_KEY", "COMPANY_AI_BASE_URL"],
    "openai": ["OPENAI_API_KEY"],
    "jd_lingjing": ["JD_LINGJING_API_KEY"],
    "runware": ["RUNWARE_API_KEY"],
}

GPT_QC_ENV = ["OPENAI_API_KEY"]


class CheckResult:
    def __init__(self) -> None:
        self.ok: list[str] = []
        self.warn: list[str] = []
        self.fail: list[str] = []

    def add_ok(self, msg: str) -> None:
        self.ok.append(msg)

    def add_warn(self, msg: str) -> None:
        self.warn.append(msg)

    def add_fail(self, msg: str) -> None:
        self.fail.append(msg)

    @property
    def passed(self) -> bool:
        return len(self.fail) == 0


def check_python(result: CheckResult) -> None:
    major, minor = sys.version_info[:2]
    if (major, minor) < (3, 10):
        result.add_fail(f"Python {major}.{minor} — need 3.10+")
    else:
        result.add_ok(f"Python {major}.{minor}")


def check_imports(result: CheckResult) -> None:
    for module_name, label in REQUIRED_PACKAGES:
        try:
            importlib.import_module(module_name)
            result.add_ok(f"import {label}")
        except ImportError:
            result.add_fail(f"missing package: {label} (pip install -r requirements.txt)")

    for module_name, label in OPTIONAL_PACKAGES:
        try:
            importlib.import_module(module_name)
            result.add_ok(f"import {label}")
        except ImportError:
            result.add_warn(f"optional missing: {label}")


def check_paths(result: CheckResult, config: dict) -> None:
    required_files = [
        ROOT / "README.md",
        ROOT / "QUICK_START.md",
        ROOT / ".env.example",
        ROOT / "requirements.txt",
        ROOT / "config.yaml",
        ROOT / "skills" / "food_image_batch_pipeline" / "SKILL.md",
    ]
    for path in required_files:
        if path.exists():
            result.add_ok(f"file {path.relative_to(ROOT)}")
        else:
            result.add_fail(f"missing file {path.relative_to(ROOT)}")

    excel_rel = config.get("paths", {}).get("excel", "data/dishes.xlsx")
    excel_path = ROOT / excel_rel
    if excel_path.exists():
        result.add_ok(f"excel {excel_rel}")
    else:
        result.add_warn(f"missing excel {excel_rel} — prepare before generate")

    for key in ("plate", "bowl"):
        asset_rel = config.get("assets", {}).get(key, f"assets/fixed_{key}.png")
        asset_path = ROOT / asset_rel
        if asset_path.exists():
            result.add_ok(f"asset {asset_rel}")
        else:
            result.add_fail(f"missing asset {asset_rel}")

    for sub in ("candidates", "cutout", "logs"):
        dir_path = ROOT / "output" / sub if sub != "logs" else ROOT / "logs"
        if sub == "logs":
            dir_path = ROOT / "logs"
        dir_path.mkdir(parents=True, exist_ok=True)
        result.add_ok(f"dir {dir_path.relative_to(ROOT)}/")


def check_env(result: CheckResult, config: dict, *, strict: bool) -> None:
    env_path = ROOT / ".env"
    example_path = ROOT / ".env.example"

    if example_path.exists():
        result.add_ok(".env.example present")
    else:
        result.add_warn(".env.example missing")

    if env_path.exists():
        result.add_ok(".env present")
        load_dotenv(env_path)
    else:
        msg = ".env missing — copy from .env.example"
        if strict:
            result.add_fail(msg)
        else:
            result.add_warn(msg)

    provider = str(config.get("image", {}).get("provider", "company_gemini")).strip()
    for var in PROVIDER_ENV.get(provider, []):
        if os.getenv(var, "").strip():
            result.add_ok(f"env {var} set (provider={provider})")
        else:
            result.add_fail(f"env {var} empty/missing (provider={provider})")

    for var in GPT_QC_ENV:
        if os.getenv(var, "").strip():
            result.add_ok(f"env {var} set (GPT QC)")
        else:
            result.add_warn(f"env {var} empty — 04_qc_gpt.py will fail")


def check_zero_config(result: CheckResult, config: dict) -> None:
    zero = config.get("zero") or {}
    for key in ("design_url", "design_id", "page_id", "mcp_url"):
        value = str(zero.get(key, "")).strip()
        if value:
            result.add_ok(f"config zero.{key}")
        else:
            result.add_fail(f"config zero.{key} missing")


def check_zero_mcp(result: CheckResult, mcp_url: str) -> None:
    host = "127.0.0.1"
    port = 27618
    if mcp_url.startswith("http"):
        from urllib.parse import urlparse

        parsed = urlparse(mcp_url)
        host = parsed.hostname or host
        port = parsed.port or port

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(2)
    try:
        sock.connect((host, port))
        result.add_ok(f"Zero MCP reachable at {host}:{port}")
    except OSError:
        result.add_warn(
            f"Zero MCP not reachable at {host}:{port} — open Zero app + target design"
        )
    finally:
        sock.close()


def print_report(result: CheckResult) -> None:
    print("=== food_image_pipeline readiness ===\n")
    for msg in result.ok:
        print(f"  [OK]   {msg}")
    for msg in result.warn:
        print(f"  [WARN] {msg}")
    for msg in result.fail:
        print(f"  [FAIL] {msg}")
    print()
    if result.passed:
        print("Result: PASSED (review WARN items before Zero batch ops)")
    else:
        print("Result: FAILED — fix FAIL items before running pipeline")
    print(f"  OK={len(result.ok)} WARN={len(result.warn)} FAIL={len(result.fail)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Check food_image_pipeline run readiness.")
    parser.add_argument(
        "--check-zero",
        action="store_true",
        help="Also probe Zero MCP port (127.0.0.1:27618 by default).",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Treat missing .env as FAIL instead of WARN.",
    )
    args = parser.parse_args()

    config_path = ROOT / "config.yaml"
    if not config_path.exists():
        print("FAIL: config.yaml not found")
        return 1

    with open(config_path, encoding="utf-8") as handle:
        config = yaml.safe_load(handle)

    result = CheckResult()
    check_python(result)
    check_imports(result)
    check_paths(result, config)
    check_env(result, config, strict=args.strict)
    check_zero_config(result, config)

    if args.check_zero:
        mcp_url = str((config.get("zero") or {}).get("mcp_url", "http://127.0.0.1:27618/mcp"))
        check_zero_mcp(result, mcp_url)

    print_report(result)
    return 0 if result.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
