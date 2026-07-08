---
name: food-image-batch-pipeline
description: >-
  food_image_pipeline 四步生产链路：① Excel 参考图+容器图+Prompt 生图 → ② 盘子/碗+菜品抠图
  → ③ Zero 设计稿按模板排版 → ④ PNG URL 回写 Excel。适用于批量菜品商品图、Zero/Relay MCP
  自动放图与 URL 导出。引用 scripts/02_generate_images.py、05_cutout_plate_and_food.py、
  zero_batch_place_food.py、zero_export_png_urls_to_excel.py、run_zero_cutout_and_export.py。
---

# Food Image Batch Pipeline

**food_image_pipeline** 项目 Skill。描述已验证的生产流程；**除非用户明确要求，不要修改业务脚本**，只调用现有 CLI。

## 四步主流程（必读）

```
① 生图    Excel 参考图 + 容器图 + 提示词  →  output/candidates/
② 抠图    保留盘/碗+食物，去外侧白底      →  output/cutout_plate/
③ Zero    写入设计稿，按模板切图对齐      →  Zero frame {dish_id}
④ 导出    PNG CDN URL 回写表格           →  dishes.xlsx / URL 列
```

详细步骤、命令、mermaid 图 → **[workflow.md](workflow.md)**

| 步骤 | 命令文档 |
|------|----------|
| ① 生图 | [commands/generate.md](commands/generate.md) |
| ② 抠图 | [commands/cutout.md](commands/cutout.md) |
| ③ Zero 排版 | [commands/zero_place.md](commands/zero_place.md) |
| ④ URL 导出 | [commands/zero_export_url.md](commands/zero_export_url.md) |

可选质检（①→② 之间）→ [commands/qc.md](commands/qc.md)

---

## 文档索引

| 文件 | 用途 |
|------|------|
| [task_brief.yaml](task_brief.yaml) | 路径、设计稿 URL、字段规则等锁定默认值 |
| [workflow.md](workflow.md) | **四步主链路**（推荐新人从这里读） |
| [GITHUB.md](GITHUB.md) | 上传 GitHub / 给他人安装 Skill |
| [examples/dry_run_example.md](examples/dry_run_example.md) | Zero dry_run → apply 示例 |
| [examples/troubleshooting.md](examples/troubleshooting.md) | MCP、代理、失败续跑 |

---

## 硬性规则

1. **Zero 批量操作**：必须先 `dry_run`，`CONCLUSION: dry_run PASSED` 后再 `apply`。
2. **`dish_id`**：四位编号（`0001`…）；Excel、文件名、Zero frame 名称一致。
3. **`container_type`**：仅 `plate` 或 `bowl`；决定容器图、抠图模板、Zero 排版算法。
4. **Zero frame 名称**：仅处理匹配 `^\d{4}$` 的 frame。
5. **URL 回写**：apply 前脚本自动备份 `data/dishes_backup_before_zero_urls.xlsx`。
6. **MCP 环境**：`NO_PROXY=127.0.0.1,localhost`；Zero 桌面端打开目标设计稿 + 页面。
7. **URL 导出只读 Zero**：仅 list + `export_image`，不改动 frame 内容。

---

## 快速命令（仓库根目录）

```bash
# 0. 自检
python3 scripts/check_skill_ready.py --check-zero

# ① 生图
python3 scripts/01_validate_inputs.py
python3 scripts/02_generate_images.py --attempt 0 --no-auto-retry

# ② 抠图（盘/碗+食物）
python3 scripts/05_cutout_plate_and_food.py \
  --input-dir output/candidates \
  --output-dir output/cutout_plate \
  --method clean_white_bg \
  --overwrite

# ③④ 抠图 + Zero 排版 + URL 导出（推荐一条龙）
export NO_PROXY=127.0.0.1,localhost
python3 scripts/run_zero_cutout_and_export.py \
  --mode dry_run --strategy zero_plate_cutout --start-id 0001 --end-id 0100
python3 scripts/run_zero_cutout_and_export.py \
  --mode apply --strategy zero_plate_cutout --start-id 0001 --end-id 0100 --overwrite
```

单跑 Zero 排版 / 单跑 URL 导出见 [workflow.md](workflow.md)。

---

## 输入输出一览

| 步骤 | 主要输入 | 主要输出 |
|------|----------|----------|
| ① | `dishes.xlsx`、`references/`、`assets/fixed_*.png`、`config.yaml` prompts | `output/candidates/*.png` |
| ② | candidates + Excel `container_type` | `output/cutout_plate/*_cutout.png` |
| ③ | cutout_plate + Zero 模板页 | Zero 上 `{dish_id}` frame |
| ④ | Zero frames + Excel | `URL` 列 + `logs/zero_export_png_urls.csv` |

---

## Zero 设计稿前置

页面须含模板节点（`config.yaml` → `zero:`）：

| container_type | 模板 frame | rule | shadow |
|----------------|------------|------|--------|
| plate | `plate` | `plate_rule` | `yingplate` |
| bowl | `bowl` | `bowl_rule` | `yingbowl` |

---

## Agent 检查清单

执行 Zero 批量任务前：

- [ ] 读取 [task_brief.yaml](task_brief.yaml) 确认 `design_url` / `page_id`
- [ ] MCP `127.0.0.1:27618` 可达
- [ ] ② 抠图目录存在目标 `dish_id` 文件
- [ ] **dry_run** 报告 ready 数量符合预期
- [ ] 再 **apply**；URL 导出确认备份路径

---

## 在 Cursor 中使用

```
@skills/food_image_batch_pipeline/SKILL.md
```

示例指令：「按 food-image-batch-pipeline skill，对 0801–0850 执行 ②③④，先 dry_run。」

---

## 给他人 / 上传 GitHub

见 **[GITHUB.md](GITHUB.md)**：仓库结构、`.env` 规范、Skill 安装方式、勿提交清单。

仓库根目录还有 [README.md](../../README.md)、[QUICK_START.md](../../QUICK_START.md)。

**勿分享**：`.env`、真实 API Key、含敏感业务的完整 `dishes.xlsx`（按团队规范单独传递）。
