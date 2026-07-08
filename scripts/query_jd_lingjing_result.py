import os
import sys
import json
import uuid
import time
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("JD_LINGJING_API_KEY")
if not api_key:
    raise RuntimeError("JD_LINGJING_API_KEY is missing. Please add it to .env")

if len(sys.argv) < 2:
    raise RuntimeError("Usage: python3 scripts/query_jd_lingjing_result.py <genTaskId>")

gen_task_id = sys.argv[1]

url = "https://model.jdcloud.com/joycreator/openApi/queryTasKResult"

headers = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {api_key}",
    "x-jdcloud-request-id": str(uuid.uuid4()),
}

payload = {
    "genTaskId": gen_task_id
}

print("query_url:", url)
print("payload_without_key:")
print(json.dumps(payload, ensure_ascii=False, indent=2))

response = requests.post(url, headers=headers, json=payload, timeout=180)

print("status:", response.status_code)
print("response_text:")
print(response.text)
