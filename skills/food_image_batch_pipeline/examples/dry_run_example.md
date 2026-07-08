# dry_run → apply Examples

All Zero operations **must** dry_run first. Generation/cutout/QC do not use dry_run.

## Example A: Zero Place Range 0101–0200

### dry_run

```bash
cd /path/to/food_image_pipeline:
export NO_PROXY=127.0.0.1,localhost

python3 scripts/zero_batch_place_food.py \
  --mode dry_run \
  --start-id 0101 \
  --end-id 0200 \
  --verbose
```

Expected output snippets:

```
Target design: https://relay.jd.com/file/design?id=...&page_id=...
=== Placement plan ===
  ready jobs (PNG + Excel matched): 100
  pre-check errors: 0
  CONCLUSION: dry_run PASSED — Zero template nodes ready, can apply
=== Summary ===
  dry_run: PASSED — ready for apply
```

### apply (only after PASSED)

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode apply \
  --start-id 0101 \
  --end-id 0200 \
  --overwrite \
  --verbose
```

Expected:

```
Apply finished: success=100, failed=0, skipped=0, total=100
Results log: logs/zero_place_food_images.csv
```

---

## Example B: Zero Place Single Dish

### dry_run

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode dry_run \
  --dish-id 0044 \
  --verbose
```

If cutout missing → `ready jobs: 0` or pre-check errors.

### apply

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode apply \
  --dish-id 0044 \
  --overwrite \
  --verbose
```

---

## Example C: URL Export Full Page

### dry_run

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode dry_run \
  --excel-path data/dishes.xlsx \
  --verbose
```

Expected:

```
=== Zero design page ===
  page read: OK
  dish frames (^[0-9]{4}$): 50
=== Planned writes ===
  expected URL writes on apply: 50
=== Summary ===
  dry_run: PASSED — ready for apply
```

### apply

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply \
  --overwrite \
  --verbose
```

Expected:

```
Export: success=50, failed=0, excel_writes=50
Backup saved: data/dishes_backup_before_zero_urls.xlsx
Excel updated: data/dishes.xlsx
Log saved: logs/zero_export_png_urls.csv
```

---

## Example D: URL Export Range 0801–0850

```bash
# dry_run
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode dry_run \
  --start-id 0801 \
  --end-id 0850 \
  --verbose

# apply
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply \
  --start-id 0801 \
  --end-id 0850 \
  --overwrite \
  --verbose
```

---

## Example E: Resume After MCP Crash (Place)

If apply stopped at `0782` with MCP disconnect:

1. Restart Zero; open target design
2. dry_run from resume point:

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode dry_run \
  --start-id 0782 \
  --end-id 0800
```

3. apply same range with `--overwrite`

---

## Example F: End-to-End Mini Batch (No Zero dry_run for generate)

```bash
# 1. Generate 3 dishes
python3 scripts/02_generate_images.py --attempt 0 --no-auto-retry \
  --dish-id 0901 --dish-id 0902 --dish-id 0903 --force

# 2. QC
python3 scripts/03_qc_opencv.py
python3 scripts/04_qc_gpt.py

# 3. Cutout
python3 scripts/05_cutout_food_only.py \
  --input-dir output/candidates \
  --output-dir output/cutout \
  --start-id 0901 --end-id 0903 \
  --overwrite

# 4. Zero place (dry_run → apply)
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode dry_run --start-id 0901 --end-id 0903

NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode apply --start-id 0901 --end-id 0903 --overwrite

# 5. URL export (dry_run → apply)
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode dry_run --start-id 0901 --end-id 0903 --verbose

NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply --start-id 0901 --end-id 0903 --overwrite --verbose
```

---

## dry_run Failure Checklist

| Symptom | Likely cause |
|---------|----------------|
| `Zero MCP could not read` | App closed / wrong port / need `NO_PROXY` |
| `missing nodes: plate, bowl...` | Wrong page or templates not on page |
| `ready jobs: 0` | No cutout PNGs or Excel mismatch |
| `expected URL writes: 0` | No 4-digit frames on page |
| dry_run PASSED but apply fails mid-batch | MCP crash — reduce batch size, resume |
