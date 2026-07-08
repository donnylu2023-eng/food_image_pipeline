# 端到端流程（4 步主链路）

本 Skill 描述 **food_image_pipeline** 的标准生产链路。Agent 与同事按此顺序操作，优先使用已有 CLI，**不要擅自改业务脚本**。

## 总览

```mermaid
flowchart LR
  A["① 生图<br/>Excel 参考图 + 容器图 + Prompt"] --> B["② 抠图<br/>盘子/碗 + 菜品"]
  B --> C["③ Zero 排版<br/>按模板写入设计稿"]
  C --> D["④ 导出 URL<br/>回写 Excel"]
```

| 步骤 | 做什么 | 脚本 | 产出 |
|------|--------|------|------|
| **① 生图** | 表格参考图 + 固定 plate/bowl 容器图 + 提示词 → AI 菜品图 | `02_generate_images.py` | `output/candidates/` |
| **② 抠图** | 保留盘子/碗 + 食物，去掉外侧白底 | `05_cutout_plate_and_food.py` | `output/cutout_plate/` |
| **③ Zero 排版** | 抠图写入 Zero 设计稿，按 plate/bowl 模板自动切图对齐 | `zero_batch_place_food.py` | Zero 页面 frame `{dish_id}` |
| **④ 导出 URL** | 从 Zero 导出 PNG CDN 链接 | `zero_export_png_urls_to_excel.py` | `data/dishes.xlsx` → `URL` 列 |

**Zero 步骤（③④）必须先 `dry_run`，通过后再 `apply`。**

---

## 步骤 ① 生图

### 输入

| 来源 | 说明 |
|------|------|
| `data/dishes.xlsx` | `dish_id`、`dish_name`、`container_type`（`plate` / `bowl`） |
| 菜品参考图 | Excel 的 `reference_url` 或本地 `references/{dish_id}.jpg` |
| 容器模板图 | `assets/fixed_plate.png`、`assets/fixed_bowl.png`（上传/固定的容器图） |
| 提示词 | `config.yaml` → `prompts.plate` / `prompts.bowl` |

### 命令

```bash
python3 scripts/01_validate_inputs.py          # 新批次建议先跑
python3 scripts/02_generate_images.py --attempt 0 --no-auto-retry
```

### 输出

- `output/candidates/{dish_id}_attempt0_cand1.png`
- `logs/generation_log.csv`

细则 → [commands/generate.md](commands/generate.md)

---

## 步骤 ② 抠图

当前生产默认：**保留盘子/碗 + 食物**，仅去除外侧 `#FFFFFF` 背景（不是 food-only）。

### 命令

```bash
python3 scripts/05_cutout_plate_and_food.py \
  --input-dir output/candidates \
  --output-dir output/cutout_plate \
  --method clean_white_bg \
  --start-id 0001 --end-id 0100 \
  --overwrite
```

### 输出

- `output/cutout_plate/{dish_id}_attempt0_cand1_cutout.png`
- `logs/cutout_plate_and_food_results.csv`

抠图参数（去白边、边缘平滑）见 `config.yaml` → `zero.cutout_plate_*`。

细则 → [commands/cutout.md](commands/cutout.md)

---

## 步骤 ③ Zero 排版

将抠图导入 Zero 设计稿：克隆 `plate` / `bowl` 模板 frame，重命名为四位 `dish_id`，按 rule 层自动对齐切图。

### 前置

- Zero / Relay 桌面端已打开目标设计稿
- MCP：`127.0.0.1:27618`
- 页面含模板节点：`plate`/`bowl`、`plate_rule`/`bowl_rule`、`yingplate`/`yingbowl`

### 命令（dry_run → apply）

```bash
export NO_PROXY=127.0.0.1,localhost

NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode dry_run \
  --cutout-dir output/cutout_plate \
  --image-preference plate_cutout \
  --start-id 0001 --end-id 0100 \
  --verbose

NO_PROXY=127.0.0.1,localhost python3 scripts/zero_batch_place_food.py \
  --mode apply \
  --cutout-dir output/cutout_plate \
  --image-preference plate_cutout \
  --start-id 0001 --end-id 0100 \
  --overwrite \
  --verbose
```

### 一键串联（②③④）

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/run_zero_cutout_and_export.py \
  --mode dry_run \
  --strategy zero_plate_cutout \
  --start-id 0001 --end-id 0100

NO_PROXY=127.0.0.1,localhost python3 scripts/run_zero_cutout_and_export.py \
  --mode apply \
  --strategy zero_plate_cutout \
  --start-id 0001 --end-id 0100 \
  --overwrite
```

细则 → [commands/zero_place.md](commands/zero_place.md)

---

## 步骤 ④ 导出 URL 到表格

只读 Zero frame，调用 MCP `export_image` 得到 PNG CDN 链接，写入 Excel `URL` 列。

### 命令（dry_run → apply）

```bash
NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode dry_run --verbose

NO_PROXY=127.0.0.1,localhost python3 scripts/zero_export_png_urls_to_excel.py \
  --mode apply --overwrite --verbose
```

apply 前自动备份：`data/dishes_backup_before_zero_urls.xlsx`

细则 → [commands/zero_export_url.md](commands/zero_export_url.md)

---

## 可选：质检（在 ① 与 ② 之间）

非主链路必需，大批量生图后可用于筛图：

| 阶段 | 脚本 | 产出 |
|------|------|------|
| OpenCV 质检 | `03_qc_opencv.py` | `logs/qc_opencv_report.csv` |
| GPT 质检 | `04_qc_gpt.py` | `output/passed/`、`output/failed/` |
| 失败重试 | `05_retry_failed.py` | 新 candidates |

`scripts/run_all.py` 仅跑 校验 + 生图 + QC，**不含抠图与 Zero**。

细则 → [commands/qc.md](commands/qc.md)

---

## dish_id 对齐规则

1. Excel `dish_id` → 四位字符串（`format_dish_id`：`0001`…`0969`）
2. 候选图 / 抠图文件名以四位 id 开头
3. Zero frame **名称** = `dish_id`，且匹配 `^\d{4}$`
4. URL 导出按 Excel 行 ↔ Zero frame 名称匹配写入

| 情况 | Zero 排版 | URL 导出 |
|------|-----------|----------|
| 有抠图、表格无行 | 预检报错 | — |
| 表格有行、无抠图 | 跳过 | — |
| Zero 有 frame、表格无行 | — | 跳过并记录 |
| 表格有行、Zero 无 frame | — | `missing_frame` |

---

## plate vs bowl 模板

| | plate | bowl |
|---|-------|------|
| Excel `container_type` | `plate` | `bowl` |
| 容器参考图 | `assets/fixed_plate.png` | `assets/fixed_bowl.png` |
| Zero 模板 frame | `plate` | `bowl` |
| 对齐 rule | `plate_rule` | `bowl_rule` |
| 阴影层 | `yingplate` | `yingbowl` |
| 排版算法 | `canvas_fill`（铺满 rule 区域） | `bowl_container_contour_align`（碗轮廓对齐） |

---

## 推荐批量大小

- 生图：受 API 限速，默认每菜间隔 2s（`config.yaml`）
- Zero 排版：每批 **50–100** 道；MCP 不稳定时从失败 `dish_id` 续跑
- URL 导出：整页可一次导出（~0.4s/frame）

---

## 运行前自检

```bash
python3 scripts/check_skill_ready.py
python3 scripts/check_skill_ready.py --check-zero
```

故障排查 → [examples/troubleshooting.md](examples/troubleshooting.md)
