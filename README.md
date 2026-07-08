# food_image_pipeline

批量生产菜品商品图的本地流水线：AI 生图 → 质检 → 抠图 → Zero 设计稿自动排版 → PNG URL 回写 Excel。

适用于需要把大量菜品（按 `dish_id` 四位编号）生成统一风格商品图，并同步到 Zero/Relay 设计稿与 `dishes.xlsx` 的场景。

## 核心流程（四步）

```
① 生图     Excel 参考图 + 容器图 + Prompt  →  output/candidates/
② 抠图     盘/碗 + 菜品，去外侧白底        →  output/cutout_plate/
③ Zero     写入设计稿，按模板切图对齐      →  Zero frame {dish_id}
④ 导出     PNG CDN URL 回写表格           →  dishes.xlsx / URL 列
```

可选：① 与 ② 之间可跑 OpenCV / GPT 质检（`03_qc_opencv.py`、`04_qc_gpt.py`）。

**Zero 步骤（③④）必须先 `dry_run`，通过后再 `apply`。**

详细说明 → `skills/food_image_batch_pipeline/workflow.md`

## 目录结构

```
food_image_pipeline/
├── README.md                 # 本文件
├── QUICK_START.md            # 新人上手步骤
├── .env.example              # 环境变量模板（复制为 .env）
├── config.yaml               # 生图 provider、Zero 设计稿、路径、prompt
├── requirements.txt          # Python 依赖
├── data/
│   └── dishes.xlsx           # 菜品主数据（dish_id, container_type, URL…）
├── assets/                   # 固定 plate/bowl 容器模板图
├── references/               # 菜品参考图（可选，也可用 reference_url）
├── output/
│   ├── candidates/           # AI 生成候选图
│   ├── passed/ / failed/     # QC 分流（可选）
│   └── cutout_plate/         # 盘/碗+菜品抠图（Zero 放图输入，生产默认）
├── logs/                     # 各阶段 CSV 日志
├── scripts/                  # 流水线脚本
│   ├── check_skill_ready.py  # 运行前环境检查
│   ├── zero_batch_place_food.py
│   └── zero_export_png_urls_to_excel.py
└── skills/
    └── food_image_batch_pipeline/   # Cursor Agent Skill 包（流程文档）
        ├── SKILL.md
        ├── workflow.md
        ├── GITHUB.md           # 上传 GitHub / Skill 交付
        └── commands/
```

## 关键规则

| 规则 | 说明 |
|------|------|
| `dish_id` | 统一四位编号（`0001`…`0969`），Excel、文件名、Zero frame 名称一致 |
| `container_type` | 仅 `plate` 或 `bowl`，决定模板与排版算法 |
| Zero 模板节点 | `plate`/`bowl` + `plate_rule`/`bowl_rule` + `yingplate`/`yingbowl` |
| Excel URL | apply 前自动备份到 `data/dishes_backup_before_zero_urls.xlsx` |
| MCP 代理 | 本地执行加 `NO_PROXY=127.0.0.1,localhost` |

## 快速开始

1. 阅读 [QUICK_START.md](QUICK_START.md)
2. 安装依赖：`pip install -r requirements.txt`
3. 复制 `.env.example` → `.env` 并填写 Key
4. 运行检查：`python3 scripts/check_skill_ready.py`
5. 按 Skill 文档执行各阶段（见下方）

## Skill 文档（推荐给 Agent / 同事）

完整操作说明位于：

```
skills/food_image_batch_pipeline/
```

在 Cursor 中可 `@skills/food_image_batch_pipeline/SKILL.md` 加载流程。

## 配置说明

- **生图模型**：`config.yaml` → `image.provider`（默认 `company_gemini`）
- **Zero 设计稿**：`config.yaml` → `zero.design_url` / `page_id`
- **敏感信息**：仅放在 `.env`，勿提交仓库

## 可选：Web 面板

```bash
streamlit run app.py
```

## 许可证与数据

交付包不含真实 API Key、`.env` 或业务 Excel 全量数据。请自行准备 `data/dishes.xlsx` 与参考图。
