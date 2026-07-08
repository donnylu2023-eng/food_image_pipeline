# Troubleshooting

## Zero MCP Connection

### Symptom

```
Connection refused: 127.0.0.1:27618
HTTPConnectionPool ... Failed to establish a new connection
```

### Fix

1. Launch Zero / Relay desktop app
2. Open **exact** design file from `config.yaml` → `zero.design_url`
3. Confirm listener: `lsof -nP -iTCP:27618 -sTCP:LISTEN`
4. Run commands with:

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/...
```

### Symptom (proxy)

MCP works in browser but scripts fail with proxy errors.

### Fix

Always set `NO_PROXY=127.0.0.1,localhost` for Zero scripts.

---

## MCP Drops Mid-Batch

### Symptom

- First N dishes succeed, then `Response ended prematurely` or `Connection refused`
- Script exit code 1 during batch end session

### Fix

1. Restart Zero; reopen design page
2. Note last successful `dish_id` from log (`[OK]` lines)
3. Resume:

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode apply --start-id <NEXT_ID> --end-id <END> --overwrite
```

4. Prefer batches of **50–100** instead of 200+

---

## Wrong Design / Page

### Symptom

- dry_run PASSED but frames appear on wrong file
- Template nodes missing

### Fix

Update `config.yaml`:

```yaml
zero:
  design_id: '...'
  page_id: '166:3'   # or 2342:2 etc.
  design_url: https://relay.jd.com/file/design?id=...&page_id=...
```

Also update `scripts/zero_mcp_client.py` defaults if scripts run without config override.

User must **open that URL in Zero** before MCP calls.

---

## Missing Template Nodes

### Symptom

```
dry_run FAILED — missing nodes: plate, bowl, plate_rule, ...
```

### Fix

On target page ensure frames/layers named exactly:

- `plate`, `plate_rule`, `yingplate`
- `bowl`, `bowl_rule`, `yingbowl`

Names are case-sensitive.

---

## Cutout Missing

### Symptom

```
ready jobs: 99  # expected 100
```

Historical example: `0428` had no cutout file.

### Fix

1. Confirm PNG exists: `output/cutout/0428*.png`
2. Regenerate + cutout:

```bash
python3 scripts/02_generate_images.py --dish-id 0428 --force --attempt 0
python3 scripts/05_cutout_food_only.py \
  --input-dir output/candidates \
  --output-dir output/cutout \
  --dish-id 0428 --overwrite
```

---

## dish_id Mismatch

### Symptom

- Zero frame exists but Excel URL not written (`missing_frame`)
- Frame placed but wrong row updated

### Rules

- Excel `701` → normalized `0701`
- Zero frame name must be **`0701`** not `701`
- Filename must start with `0701`

---

## URL Export Issues

### Symptom

```
export_image returned non-JSON
```

Fixed in `zero_mcp_client.extract_tool_json` — parses first JSON text block in MCP response.

### Symptom

```
Invalid value 'https://...' for dtype 'float64'
```

URL column was numeric-empty; script coerces column to `object` before write.

### Symptom

Excel save failed

Original `data/dishes.xlsx` preserved; check backup at `data/dishes_backup_before_zero_urls.xlsx`.

### `--no-overwrite`

Skips rows with existing URL; use `--overwrite` (default) to refresh CDN links.

---

## AI Generation

### Symptom

```
RATE_LIMIT / HTTP 429
```

Gemini cooldown 30–60 s; wait and retry with `--retry-failed` or `--dish-id`.

### Symptom

```
reference_url_download_failed
```

Network/DNS; fix reference URL or use local `references/{dish_id}.jpg`.

### Timing

Normal: **~20–30 s/dish** for `company_gemini`. Not a hang.

---

## plate vs bowl Wrong Template

### Symptom

Food placed incorrectly in Zero

### Fix

Verify Excel `container_type` for that `dish_id`. bowl uses contour align; plate uses canvas fill. Wrong type → wrong clone template.

---

## QC Failures

### OpenCV: 背景不够白

Regenerate with stricter prompt or adjust candidate; check white background in source.

### GPT: container_correct false

Excel `container_type` may not match generated image — fix metadata or regenerate.

---

## Logs Reference

| Log | Stage |
|-----|-------|
| `logs/generation_log.csv` | Generate |
| `logs/qc_opencv_report.csv` | OpenCV QC |
| `logs/qc_gpt_report.csv` | GPT QC |
| `logs/zero_place_food_images.csv` | Zero place |
| `logs/zero_export_png_urls.csv` | URL export |
| `logs/zero_place_*_apply.log` | Place stdout captures |

---

## Kill Runaway Batch

User request to stop:

```bash
pkill -f zero_batch_place_food.py
pkill -f zero_export_png_urls_to_excel.py
```

Do not kill Zero app unless intentional — only pipeline scripts.

---

## Verify Excel After URL Export

```bash
python3 -c "
import pandas as pd
df = pd.read_excel('data/dishes.xlsx')
filled = df['URL'].notna() & (df['URL'].astype(str).str.strip() != '')
print('URL filled:', filled.sum())
"
```
