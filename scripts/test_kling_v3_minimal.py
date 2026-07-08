"""Temporary script to test JD Cloud Kling-V3 minimal submitTask payloads."""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

import requests
from dotenv import load_dotenv

SUBMIT_URL = "https://model.jdcloud.com/joycreator/openApi/submitTask"

SHORT_PROMPT = (
    "A realistic photo of braised pork belly in a white bowl, pure white background."
)

VARIANTS: dict[str, dict] = {
    "A": {
        "apiId": "567",
        "params": {
            "text": SHORT_PROMPT,
        },
    },
    "B": {
        "apiId": "567",
        "params": {
            "text": SHORT_PROMPT,
            "model": "Kling-V3",
        },
    },
    "C": {
        "apiId": "567",
        "params": {
            "text": SHORT_PROMPT,
            "model": "Kling-V3",
            "resolution": "2k",
        },
    },
    "D": {
        "apiId": 567,
        "params": {
            "text": SHORT_PROMPT,
            "model": "Kling-V3",
            "resolution": "2k",
        },
    },
}


def load_api_key() -> str:
    project_root = Path(__file__).resolve().parents[1]
    load_dotenv(project_root / ".env")
    api_key = os.getenv("JD_LINGJING_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("JD_LINGJING_API_KEY is missing. Please add it to .env")
    return api_key


def build_headers(api_key: str) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "x-jdcloud-request-id": str(uuid.uuid4()),
    }


def run_variant(name: str, payload: dict, api_key: str) -> None:
    print(f"variant name: {name}")
    print("payload_without_key:")
    print(json.dumps(payload, ensure_ascii=False, indent=2))

    response = requests.post(
        SUBMIT_URL,
        headers=build_headers(api_key),
        json=payload,
        timeout=180,
    )

    print(f"status_code: {response.status_code}")
    print("response_text:")
    print(response.text)
    print("-" * 60)


def main() -> int:
    api_key = load_api_key()

    for name, payload in VARIANTS.items():
        run_variant(name, payload, api_key)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
