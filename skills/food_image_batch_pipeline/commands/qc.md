# Command: Quality Check (OpenCV + GPT)

Scripts:

- `scripts/03_qc_opencv.py` — automated image metrics
- `scripts/04_qc_gpt.py` — LLM visual QC + routing

Part of `scripts/run_all.py` before retry/cutout stages.

## Purpose

Filter `output/candidates/` before cutout/Zero. Passed images can be routed to `output/passed/`; failures to `output/failed/`.

## Prerequisites

- Candidates in `output/candidates/` matching `{dish_id}_attempt{N}_cand{M}.png`
- OpenCV QC run **before** GPT QC (GPT loads opencv report)
- GPT QC requires `OPENAI_API_KEY` in `.env`

## OpenCV QC

```bash
python3 scripts/03_qc_opencv.py
```

No CLI filters — scans all candidates.

Checks (config-driven thresholds):

- Background whiteness on image edges
- Blur score (Laplacian variance)
- Subject area ratio
- Horizontal / vertical centering of subject bbox

### Output

`logs/qc_opencv_report.csv`

| Field | Notes |
|-------|-------|
| `dish_id` | From filename |
| `passed` | `true` / `false` |
| `issues` | e.g. 背景不够白, 主体明显偏左 |

## GPT QC

```bash
python3 scripts/04_qc_gpt.py
```

| Flag | Description |
|------|-------------|
| `--no-route` | Write report only; do not move files to passed/failed |

Evaluates:

- Dish correctness vs `dish_name`
- Container type correctness
- Product photography standard

### Output

`logs/qc_gpt_report.csv` — fields include `score`, `dish_correct`, `container_correct`, `feedback`

### Routing (default)

- Pass → `output/passed/`
- Fail → `output/failed/`

## plate / bowl in QC

GPT prompt uses Excel `container_type` to judge whether plate vs bowl matches image. Ensure Excel metadata is correct **before** QC.

## Retry Loop

`05_retry_failed.py` regenerates failed dishes; re-run QC after each retry attempt (`run_all.py` orchestrates).

## Relation to Cutout / Zero

- Cutout can read from `output/candidates/` or `output/passed/`
- Prefer **`output/passed/`** when GPT routing is used
- QC does **not** use dry_run/apply — reports and moves files directly

## Typical Flow

```bash
python3 scripts/01_validate_inputs.py
python3 scripts/02_generate_images.py --attempt 0
python3 scripts/03_qc_opencv.py
python3 scripts/04_qc_gpt.py
# then cutout on passed or candidates
python3 scripts/05_cutout_food_only.py \
  --input-dir output/passed \
  --output-dir output/cutout \
  --overwrite
```

## Next Steps

[cutout.md](cutout.md) → [zero_place.md](zero_place.md) → [zero_export_url.md](zero_export_url.md)
