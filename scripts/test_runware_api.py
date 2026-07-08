import os
import uuid
import requests
from dotenv import load_dotenv

load_dotenv()

api_key = os.getenv("RUNWARE_API_KEY")
if not api_key:
    raise RuntimeError("RUNWARE_API_KEY is missing. Please add it to .env")

url = "https://api.runware.ai/v1"

payload = [
    {
        "taskType": "imageInference",
        "taskUUID": str(uuid.uuid4()),
        "positivePrompt": "A realistic product photo of scrambled eggs on a white plate, pure white background, 45 degree overhead angle",
        "width": 1024,
        "height": 1024,
        "model": "runware:100@1",
        "numberResults": 1
    }
]

headers = {
    "Content-Type": "application/json",
    "Authorization": f"Bearer {api_key}",
}

response = requests.post(url, json=payload, headers=headers, timeout=180)
print("status:", response.status_code)

data = response.json()
print(data)

if "errors" in data:
    raise RuntimeError(data["errors"])

image_url = data["data"][0].get("imageURL")
print("imageURL:", image_url)

