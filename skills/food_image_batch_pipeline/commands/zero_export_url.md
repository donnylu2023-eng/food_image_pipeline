# Command: ④ Zero PNG URL 导出 → Excel

Script: `scripts/zero_export_png_urls_to_excel.py`

## Purpose

Read dish frames from Zero (read-only), export PNG CDN URLs via MCP `export_image`, write to **`data/dishes.xlsx`** column **`URL`** matched by **`dish_id`**.

## Prerequisites

1. Zero MCP up (`127.0.0.1:27618`)
2. Target design + page open (`config.yaml` → `zero.design_url`)
3. Frames named with 4-digit `dish_id` (`^\d{4}$`)
4. Excel contains matching `dish_id` rows

## Environment

```bash
export NO_PROXY=127.0.0.1,localhost
```

## CLI

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode dry_run|apply \
  [options]
```

| Flag | Description |
|------|-------------|
| `--mode` | **`dry_run`** (required first) or **`apply`** |
| `--excel-path` | Default `data/dishes.xlsx` |
| `--design-url` | Override design URL |
| `--design-id` / `--page-id` | Override ids |
| `--mcp-url` | Default from config |
| `--dish-id` | Repeatable filter |
| `--start-id` / `--end-id` | Inclusive range |
| `--overwrite` | Overwrite existing URL (default on) |
| `--no-overwrite` | Skip rows that already have URL |
| `--verbose` | List frames / export URLs |

## Mandatory Workflow

### 1. dry_run

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode dry_run \
  --excel-path data/dishes.xlsx \
  --verbose
```

Reports:

- Zero page readable
- Dish frame count (`^\d{4}$`)
- Excel `dish_id` count
- `URL` column exists (creates on apply if missing)
- Frames without Excel row / Excel rows without frame
- MCP `export_image` capability
- **Expected URL writes**

### 2. apply

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply \
  --overwrite \
  --verbose
```

## Backup Rule (mandatory)

Before Excel save, script copies:

```
data/dishes.xlsx → data/dishes_backup_before_zero_urls.xlsx
```

If save fails, original file is **not** overwritten.

## Matching Rules

| Zero frame name | Excel `dish_id` | Action |
|-----------------|-------------------|--------|
| `0701` | `701` or `0701` | Match after `format_dish_id` → write URL |
| `0701` | missing | Skip, log `dish_id_not_in_excel` |
| missing | `0701` | Log `missing_frame` |
| `plate` | any | **Skip** (not `^\d{4}$`) |

## MCP Export

Tool: **`export_image`**

```json
{"nodeId": "173:236", "format": "png"}
```

Response: `image_url` — same as Zero UI “复制 PNG 链接” CDN URL.

**Read-only on Zero**: no frame edits, no re-import, no layout changes.

## Log: `logs/zero_export_png_urls.csv`

| Field | Meaning |
|-------|---------|
| `dish_id` | Normalized 4-digit |
| `frame_name` | Zero frame name |
| `frame_id` | Zero node id |
| `export_status` | `success` / `failed` / `skipped` |
| `png_url` | CDN URL |
| `excel_row` | 1-based sheet row (header = row 1) |
| `write_status` | `written` / `skipped` |
| `reason` | `new_url`, `overwrite`, `missing_frame`, `export_failed`, … |

## Exception Handling

| Case | Behavior |
|------|----------|
| Non 4-digit frame name | Skip |
| Frame in Zero, no Excel row | Skip + log |
| Excel row, no frame | `missing_frame` |
| `export_image` fails | `export_failed`, no URL write |
| URL column missing | Auto-create `URL` on apply |
| Existing URL + `--no-overwrite` | Skip row |
| Existing URL + `--overwrite` | Replace |
| Excel save error | Abort; keep original xlsx |

## Examples

```bash
# Full page export
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply --overwrite --verbose

# Single dish test
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply --dish-id 0044 --overwrite --verbose

# Range
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply --start-id 0801 --end-id 0850 --overwrite
```

## Timing

~**0.4 s** per frame export.

## Multi-Page Designs

One `page_id` per run. If frames span pages, change `config.yaml` `zero.page_id` (or `--page-id`) and re-run export per page.
