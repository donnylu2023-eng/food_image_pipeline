
import os

import json

import uuid

import requests

from dotenv import load_dotenv



load_dotenv()



api_key = os.getenv("JD_LINGJING_API_KEY")

if not api_key:

    raise RuntimeError("JD_LINGJING_API_KEY is missing. Please add it to .env")



url = "https://model.jdcloud.com/joycreator/openApi/submitTask"



headers = {

    "Content-Type": "application/json",

    "Authorization": f"Bearer {api_key}",

    "x-jdcloud-request-id": str(uuid.uuid4()),

}



payload = {

    "apiId": "707",

    "params": {

        "prompt": "A realistic product photo of scrambled eggs on a white plate, pure white background, 45 degree overhead angle.",

        "model": "Doubao-Seedream-5.0-lite",

        "size": "2048x2048",

        "taskNum": 1,

        "image": [],

        "type": False

    }

}



print("request_url:", url)

print("payload_without_key:")

print(json.dumps(payload, ensure_ascii=False, indent=2))



response = requests.post(url, headers=headers, json=payload, timeout=180)



print("status:", response.status_code)

print("response_text:")

print(response.text)

