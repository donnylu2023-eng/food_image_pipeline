# Command: ① Oxygen-Product-Pro 生图

Script: `scripts/02_generate_images.py` + `config.oxygen_test.yaml`

## 目的

根据表格中的 **菜品参考图** + **固定容器图（plate/bowl）** + **提示词**，用 Oxygen-Product-Pro 生成带场景的菜品候选图。

## 输入

| 输入 | 来源 |
|------|------|
| 表格 | `data/dishes.xlsx`（`dish_id`、`dish_name`、`container_type`） |
| 菜品参考图 | `references/{dish_id}.jpg` |
| 容器图 | `assets/fixed_plate.png` / `assets/fixed_bowl.png` |
| 提示词 | `config.oxygen_test.yaml` → `prompts.plate` / `prompts.bowl` |

## CLI

```bash
FOOD_PIPELINE_CONFIG=config.oxygen_test.yaml \
  python3 scripts/02_generate_images.py \
  --excel-path data/dishes.xlsx \
  --dish-id 0001 \
  --force
```

| Flag | 说明 |
|------|------|
| `--excel-path` | Excel 路径（默认 `config.oxygen_test.yaml` → `paths.excel`） |
| `--dish-id` | 可重复，只跑指定菜；省略则全量 |
| `--force` | 已有候选图也重新生成 |
| `--attempt N` | 文件名中的 attempt（默认 0） |
| `--limit N` | 只处理前 N 行 |
| `--retry-failed` | 只重跑 `logs/oxygen_test/failed_dish_ids.txt` 里记录的失败菜（幂等，可重复执行） |

## 输出

- `output/oxygen_test_candidates/{dish_id}_attempt{attempt}_cand{candidate_idx}.png`
- `logs/oxygen_test/generation_log.csv`

## 失败固定修复流程（网关侧临时故障）

生图跑完后检查 `logs/oxygen_test/failed_dish_ids.txt`：

- 为空 → 全部成功，进入下一步。
- 非空 → 按下面固定步骤重跑，不要单菜重跑：

```bash
sleep 30
FOOD_PIPELINE_CONFIG=config.oxygen_test.yaml \
  python3 scripts/02_generate_images.py \
  --excel-path data/dishes.xlsx --retry-failed
```

重跑后再查 `failed_dish_ids.txt`：仍非空则 `sleep 60` 再执行一次（累计最多 3 轮）；3 轮后仍失败就停止，记录失败 dish_id 与报错原文，不要无限重试。

常见失败类型（均属网关侧临时故障，重试即可恢复）：

| generation_log.csv 中 status | 含义 |
|------------------------------|------|
| `temporary_api_error` | 网关读超时（read timeout） |
| `rate_limited` | HTTP 429 限流 |
| `failed`（HTTP 500 `ALG_CAPACITY_NOT_ACQUIRED`） | 模型资源排队超时 |

## 下一步

→ [unify.md](unify.md) 步骤 ②③④
