# Quick Start — food_image_pipeline

面向第一次使用的同事。按顺序完成即可跑通 **生图 → 抠图 → Zero 排版 → URL 导出**。

## 0. 环境要求

- macOS（Zero 桌面版 + MCP 已在本地验证）
- Python **3.10+**（推荐 3.11/3.12）
- Zero / Relay 桌面应用（用于 MCP 排版与 URL 导出）
- 网络可访问公司 AI 网关（生图）与 OpenAI（GPT QC，若启用）

## 1. 获取代码

```bash
cd /path/to/food_image_pipeline:
```

## 2. 安装依赖

```bash
python3 -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

## 3. 配置环境变量

```bash
cp .env.example .env
```

编辑 `.env`（**不要提交、不要分享给他人**）：

| 变量 | 何时需要 |
|------|----------|
| `COMPANY_AI_API_KEY` | 默认生图（`company_gemini`） |
| `COMPANY_AI_BASE_URL` | 同上 |
| `OPENAI_API_KEY` | 运行 `04_qc_gpt.py` 时 |

其他 Key 仅在使用对应 provider 时需要，见 `.env.example` 注释。

## 4. 准备 data/dishes.xlsx

表格至少包含：

| 列 | 说明 |
|----|------|
| `dish_id` | 菜品编号（会格式化为四位，如 `1` → `0001`） |
| `dish_name` | 菜名（写入生图 prompt） |
| `container_type` | `plate` 或 `bowl` |
| `URL` | 可选；由 Zero 导出脚本写入 |

可选：`reference_url` / `photo*` 等参考图字段（见 `config.yaml`）。

校验：

```bash
cd scripts
python3 01_validate_inputs.py
```

## 5. 确认 config.yaml

检查并修改（如目标设计稿变更）：

```yaml
zero:
  design_url: https://relay.jd.com/file/design?id=...&page_id=...
  page_id: '2342:2'
image:
  provider: company_gemini
```

设计稿页面须包含 Zero 模板节点：`plate`、`bowl`、`plate_rule`、`bowl_rule`、`yingplate`、`yingbowl`。

## 6. 运行前检查

```bash
python3 scripts/check_skill_ready.py
python3 scripts/check_skill_ready.py --check-zero   # 额外检测 MCP 端口
```

全部 `[OK]` 或仅 Zero 为 `[WARN]` 时即可继续（Zero 步骤前再开应用）。

---

## 7. 阶段 A — AI 生图（示例：单菜）

```bash
cd scripts
python3 02_generate_images.py --attempt 0 --dish-id 0044 --force --no-auto-retry
```

输出：`../output/candidates/0044_attempt0_cand1.png`

批量时可去掉 `--dish-id` 或多次指定；详见 Skill `commands/generate.md`。

## 8. 阶段 B — 质检（可选但推荐）

```bash
python3 03_qc_opencv.py
python3 04_qc_gpt.py
```

## 9. 阶段 C — 抠图

```bash
python3 05_cutout_food_only.py \
  --input-dir ../output/candidates \
  --output-dir ../output/cutout \
  --dish-id 0044 \
  --overwrite
```

输出：`../output/cutout/0044_attempt0_cand1.png`（透明背景食物）

---

## 10. 连接 Zero MCP

1. 打开 **Zero / Relay** 桌面应用  
2. 在浏览器/应用中打开 `config.yaml` 里的 `zero.design_url`  
3. 确认 MCP 监听：

```bash
lsof -nP -iTCP:27618 -sTCP:LISTEN
```

4. 所有 Zero 脚本使用：

```bash
export NO_PROXY=127.0.0.1,localhost
```

---

## 11. 阶段 D — Zero 自动排版

### 11.1 dry_run（必须）

```bash
cd scripts
NO_PROXY=127.0.0.1,localhost python3 zero_batch_place_food.py \
  --mode dry_run \
  --dish-id 0044 \
  --verbose
```

确认输出包含：`dry_run: PASSED — ready for apply`

### 11.2 apply

```bash
NO_PROXY=127.0.0.1,localhost python3 zero_batch_place_food.py \
  --mode apply \
  --dish-id 0044 \
  --overwrite \
  --verbose
```

批量范围示例：

```bash
--start-id 0801 --end-id 0850
```

日志：`logs/zero_place_food_images.csv`

---

## 12. 阶段 E — 导出 PNG URL 到 Excel

### 12.1 dry_run（必须）

```bash
NO_PROXY=127.0.0.1,localhost python3 zero_export_png_urls_to_excel.py \
  --mode dry_run \
  --verbose
```

确认：`expected URL writes` 数量合理，`dry_run: PASSED`

### 12.2 apply

```bash
NO_PROXY=127.0.0.1,localhost python3 zero_export_png_urls_to_excel.py \
  --mode apply \
  --overwrite \
  --verbose
```

- 自动备份：`data/dishes_backup_before_zero_urls.xlsx`  
- 日志：`logs/zero_export_png_urls.csv`  
- 匹配规则：Zero frame 名称 = Excel `dish_id`（四位）

---

## 13. 常见问题

| 现象 | 处理 |
|------|------|
| MCP Connection refused | 打开 Zero + 目标设计稿；设置 `NO_PROXY` |
| dry_run FAILED missing nodes | 换到含模板的 page_id |
| 无 cutout | 先跑阶段 C |
| 429 限流 | 等待后重试；减小批量 |

更多见 `skills/food_image_batch_pipeline/examples/troubleshooting.md`。

---

## 14. 下一步

- 详细命令参数：`skills/food_image_batch_pipeline/commands/`
- Agent 自动化：`@skills/food_image_batch_pipeline/SKILL.md`
- 全流水线（不含 Zero）：`python3 scripts/run_all.py`
