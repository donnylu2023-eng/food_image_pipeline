# Command: ③ Zero 排版（写入设计稿 + 按模板切图）

Script: `scripts/zero_batch_place_food.py`

## 目的

将步骤 ② 的抠图导入 Zero / Relay 设计稿：

1. 克隆 `plate` 或 `bowl` 模板 frame  
2. 重命名为四位 `dish_id`  
3. 导入 `*_cutout.png`  
4. 按 `plate_rule` / `bowl_rule` 自动对齐切图，食物图层在阴影之上  

## 前置条件

1. Zero 桌面端运行，目标设计稿已打开（`config.yaml` → `zero.design_url`）
2. MCP：`127.0.0.1:27618`
3. 页面含模板节点：`plate`/`bowl`、`plate_rule`/`bowl_rule`、`yingplate`/`yingbowl`
4. 抠图在 `output/cutout_plate/`（生产默认）
5. Excel 中 `dish_id` + `container_type` 与抠图一致

## 环境

```bash
export NO_PROXY=127.0.0.1,localhost
```

## CLI

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode dry_run|apply \
  [options]
```

| Flag | 说明 |
|------|------|
| `--mode` | **`dry_run`**（必须先跑）或 **`apply`** |
| `--cutout-dir` | 默认 `output/cutout_plate` |
| `--image-preference` | **`plate_cutout`**（匹配 `*_cutout.png`） |
| `--excel-path` | 默认 `data/dishes.xlsx` |
| `--design-url` | 覆盖 config 中的设计稿 URL |
| `--start-id` / `--end-id` | 区间（须同时指定） |
| `--overwrite` | apply 时覆盖已有 frame |
| `--hide-template-ceramic` | plate+food 抠图模式建议开启（隐藏模板陶瓷层） |
| `--verbose` | 逐菜详情 |

## 标准流程

### 1. dry_run

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode dry_run \
  --cutout-dir output/cutout_plate \
  --image-preference plate_cutout \
  --start-id 0001 --end-id 0100 \
  --verbose
```

通过标准：`CONCLUSION: dry_run PASSED`，ready 数量符合预期。

### 2. apply

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode apply \
  --cutout-dir output/cutout_plate \
  --image-preference plate_cutout \
  --start-id 0001 --end-id 0100 \
  --overwrite \
  --hide-template-ceramic \
  --verbose
```

## 排版逻辑

### plate

- 克隆 `plate` → `{dish_id}`
- **`canvas_fill`**：PNG 画布拉伸至 `plate_rule`（含 config 中 expand 边距）
- 图层：食物在 `yingplate` 之上

### bowl

- 克隆 `bowl` → `{dish_id}`
- **`bowl_container_contour_align`**：抠图中碗轮廓对齐 `bowl_rule`
- 图层：食物在 `yingbowl` 之上

## 输出

| 路径 | 内容 |
|------|------|
| Zero 设计稿 | 每道菜一个 frame，名称为 `dish_id` |
| `logs/zero_place_food_images.csv` | 每菜放置结果 |

耗时：约 **11–16 s/道**（MCP 稳定时）。

## 下一步

→ [zero_export_url.md](zero_export_url.md) 步骤 ④
