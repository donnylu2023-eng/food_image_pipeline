"""Run the full food image pipeline end to end."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
PYTHON = sys.executable


def run_script(script: str, *args: str) -> int:
    command = [PYTHON, str(SCRIPTS / script), *args]
    print(f"\n=== {' '.join(command)} ===")
    result = subprocess.run(command, cwd=ROOT)
    return result.returncode


def load_max_retry() -> int:
    import yaml

    with open(ROOT / "config.yaml", encoding="utf-8") as handle:
        config = yaml.safe_load(handle)
    return int(config["image"]["max_retry"])


def main() -> int:
    steps: list[tuple[str, list[str]]] = [
        ("01_validate_inputs.py", []),
        ("02_generate_images.py", ["--attempt", "0"]),
        ("03_qc_opencv.py", []),
        ("04_qc_gpt.py", []),
    ]

    for script, args in steps:
        code = run_script(script, *args)
        if code != 0:
            print(f"Pipeline stopped at {script} (exit {code})")
            return code

    max_retry = load_max_retry()
    for retry_attempt in range(1, max_retry + 1):
        code = run_script("05_retry_failed.py", "--attempt", str(retry_attempt))
        if code != 0:
            print(f"Pipeline stopped at retry attempt {retry_attempt}")
            return code

        code = run_script("03_qc_opencv.py")
        if code != 0:
            return code

        code = run_script("04_qc_gpt.py")
        if code != 0:
            return code

    code = run_script("05_retry_failed.py", "--move-to-review")
    if code != 0:
        return code

    print("\nPipeline finished.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
