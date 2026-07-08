# Command: ② 抠图（盘子/碗 + 菜品）

**生产默认脚本**：`scripts/05_cutout_plate_and_food.py`

保留 **盘子/碗 + 食物**，去掉外侧纯白背景，输出透明 PNG，供 Zero 排版使用。

备选（仅食物、无盘碗）：`scripts/05_cutout_food_only.py` → `output/cutout/`（旧 food-only 链路，一般不用）。

## 输入 / 输出

| | 路径 |
|---|------|
| 输入 | `output/candidates/{dish_id}_attempt0_cand1.png` |
| 表格 | `data/dishes.xlsx`（`dish_id`、`container_type`） |
| 容器模板 | `assets/fixed_plate.png` / `assets/fixed_bowl.png` |
| 输出 | `output/cutout_plate/{dish_id}_attempt0_cand1_cutout.png` |
| 日志 | `logs/cutout_plate_and_food_results.csv` |

## CLI

```bash
python3 scripts/05_cutout_plate_and_food.py \
  --input-dir output/candidates \
  --output-dir output/cutout_plate \
  --method clean_white_bg \
  [filters] [options]
```

| Flag | 说明 |
|------|------|
| `--input-dir` | **必填** 生图目录 |
| `--output-dir` | **必填** 抠图输出（默认 `output/cutout_plate`） |
| `--method` | `clean_white_bg`（默认）、`hybrid`、`ai_matting` 等 |
| `--excel-path` | 默认 `data/dishes.xlsx` |
| `--dish-id` / `--start-id` + `--end-id` | 按 dish 过滤 |
| `--overwrite` | 覆盖已有抠图 |
| `--defringe-strength` | 去白边强度（默认 0.90，见 config） |
| `--debug` | 保存中间 mask 到 `debug/cutout_plate_and_food/` |

## 与 config.yaml 联动

`zero.cutout_plate_*` 会在未传 CLI 时作为默认：

| 配置项 | 含义 |
|--------|------|
| `cutout_plate_method` | 抠图算法 |
| `cutout_plate_defringe_strength` | 去白边 0.90 |
| `cutout_plate_alpha_radius` | 边缘过渡 |
| `cutout_plate_alpha_feather_sigma` | 边缘羽化 |

## 示例

```bash
# 全量
python3 scripts/05_cutout_plate_and_food.py \
  --input-dir output/candidates \
  --output-dir output/cutout_plate \
  --method clean_white_bg \
  --overwrite

# 区间
python3 scripts/05_cutout_plate_and_food.py \
  --input-dir output/candidates \
  --output-dir output/cutout_plate \
  --method clean_white_bg \
  --start-id 0001 --end-id 0100 \
  --overwrite

# 单菜
python3 scripts/05_cutout_plate_and_food.py \
  --input-dir output/candidates \
  --output-dir output/cutout_plate \
  --dish-id 0044 \
  --overwrite
```

## 与 Zero 衔接

Zero 放图时使用：

- `--cutout-dir output/cutout_plate`
- `--image-preference plate_cutout`（匹配 `*_cutout.png`）

或使用一条龙：

```bash
python3 scripts/run_zero_cutout_and_export.py \
  --mode apply --strategy zero_plate_cutout --overwrite
```

## 下一步

→ [zero_place.md](zero_place.md) 步骤 ③
