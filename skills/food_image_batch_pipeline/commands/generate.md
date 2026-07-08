# Command: ① AI 菜品图生成

Script: `scripts/02_generate_images.py`

## 目的

根据表格中的 **菜品参考图** + **固定容器图（plate/bowl）** + **提示词**，批量生成统一风格候选商品图。

## 三路输入

| 输入 | 来源 | 说明 |
|------|------|------|
| 表格 | `data/dishes.xlsx` | `dish_id`、`dish_name`、`container_type` |
| 菜品参考图 | `reference_url` 列 或 `references/{dish_id}.jpg` | 菜品外观参考 |
| 容器图 | `assets/fixed_plate.png` / `assets/fixed_bowl.png` | 固定盘/碗样式（随请求上传给模型） |
| 提示词 | `config.yaml` → `prompts.plate` / `prompts.bowl` | 白底、无阴影、容器一致性等 |

`container_type` 决定使用哪套容器图 + 哪段 prompt。

## 前置

```bash
python3 scripts/01_validate_inputs.py   # 新批次建议先跑
```

- API Key 写在 `.env`（见 `.env.example`）
- Provider：`config.yaml` → `image.provider`（默认 `company_gemini`）

## CLI

```bash
python3 scripts/02_generate_images.py [options]
```

| Flag | 说明 |
|------|------|
| `--attempt N` | 文件名中的 attempt（默认 `0`） |
| `--dish-id ID` | 可重复，只跑指定菜 |
| `--start-id` / `--end-id` | 区间（若脚本支持 via dish-id 列表） |
| `--force` | 已有候选图也重新生成 |
| `--limit N` | 只处理前 N 行 |
| `--no-auto-retry` | 关闭首轮后自动重试 |
| `--retry-failed` | 重跑 `logs/failed_dish_ids.txt` |

## 示例

```bash
# 全量首轮
python3 scripts/02_generate_images.py --attempt 0 --no-auto-retry

# 单菜测试
python3 scripts/02_generate_images.py --attempt 0 --dish-id 0044 --force

# 失败重试
python3 scripts/02_generate_images.py --retry-failed --limit 20
```

## 输出

| 路径 | 内容 |
|------|------|
| `output/candidates/{dish_id}_attempt0_cand1.png` | 候选商品图 |
| `logs/generation_log.csv` | 每菜状态、provider、错误 |

耗时：`company_gemini` 约 **20–30 s/道**。

## 下一步

- 可选质检 → [qc.md](qc.md)  
- 主链路 → [cutout.md](cutout.md) 步骤 ②
