# 上传 GitHub 与 Skill 交付说明

本文说明如何将 **food_image_pipeline** 仓库（含本 Skill）上传到 GitHub，并供同事 / Cursor Agent 使用。

## 仓库应包含什么

```
food_image_pipeline/
├── README.md
├── QUICK_START.md
├── config.yaml              # 路径、prompt、Zero 设计稿 ID（可公开的部分）
├── .env.example             # 环境变量模板（无真实 Key）
├── requirements.txt
├── .gitignore
├── assets/                  # fixed_plate.png / fixed_bowl.png
├── data/
│   └── dishes.xlsx          # 可用脱敏样例；全量业务表按规范单独传
├── scripts/                 # 全部流水线脚本
└── skills/
    └── food_image_batch_pipeline/
        ├── SKILL.md         # Agent 入口
        ├── workflow.md      # 四步主流程
        ├── task_brief.yaml
        ├── GITHUB.md        # 本文件
        └── commands/
```

## 勿提交（已在 .gitignore 或应手动排除）

| 路径 | 原因 |
|------|------|
| `.env` | API Key、内网网关 |
| `output/` | 生成产物体积大 |
| `references/` 全量 | 可能含版权/业务图片 |
| `cache/`、`vendor/` | 本地缓存（若体积大可忽略提交） |
| `logs/*.csv` | 运行日志（可选忽略） |
| 含真实 Key 的 `config.yaml` 片段 | 仅保留占位或 example |

上传前建议：

```bash
git status
# 确认无 .env、无敏感 xlsx
```

## 首次推送到 GitHub

```bash
cd food_image_pipeline
git init                    # 若尚未 init
git add README.md QUICK_START.md config.yaml .env.example requirements.txt .gitignore
git add assets/ scripts/ skills/ data/   # 按实际需要调整
git commit -m "Add food image batch pipeline and Cursor skill"
git branch -M main
git remote add origin https://github.com/<org>/food_image_pipeline.git
git push -u origin main
```

私有仓库推荐：公司菜品数据与 Key 仍通过内网权限控制。

## 同事克隆后上手

```bash
git clone https://github.com/<org>/food_image_pipeline.git
cd food_image_pipeline
pip install -r requirements.txt
cp .env.example .env          # 填写 Key
# 编辑 config.yaml 中 zero.design_url 为团队设计稿
python3 scripts/check_skill_ready.py --check-zero
```

按 [workflow.md](workflow.md) 四步执行。

## 在 Cursor 中安装 Skill

### 方式 A：克隆整个仓库（推荐）

1. 用 Cursor 打开克隆后的 `food_image_pipeline` 工作区。
2. 对话引用：`@skills/food_image_batch_pipeline/SKILL.md`

Skill 随仓库一起在项目内，无需额外安装。

### 方式 B：仅复制 Skill 到其他项目

将 `skills/food_image_batch_pipeline/` 复制到目标项目的 `skills/` 下，并确保目标项目也有对应的 `scripts/` 与 `config.yaml`，否则 Agent 只能读文档、无法执行命令。

### 方式 C：用户级 Skill（Cursor 全局）

若希望所有项目可用，可将本目录复制到用户 Skill 目录（以 Cursor 文档为准，通常为 `~/.cursor/skills/` 或团队规定的 skills 路径），并**在 description 中注明依赖 food_image_pipeline 仓库脚本**。

---

## Skill 与脚本对应关系（上传后不变）

| Skill 步骤 | 脚本 |
|------------|------|
| ① 生图 | `scripts/02_generate_images.py` |
| ② 抠图 | `scripts/05_cutout_plate_and_food.py` |
| ③ Zero 排版 | `scripts/zero_batch_place_food.py` |
| ③ 串联 | `scripts/run_zero_cutout_and_export.py` |
| ④ URL 导出 | `scripts/zero_export_png_urls_to_excel.py` |

---

## README 建议写法（GitHub 首页）

在仓库 `README.md` 首段写清四步 + Skill 链接，例如：

> ① 参考图+容器图+Prompt 生图 → ② 抠图 → ③ Zero 排版 → ④ URL 回写 Excel  
> Cursor Agent：@skills/food_image_batch_pipeline/SKILL.md

本仓库 README 已按此结构维护，推送即可。

---

## 版本与变更

- 修改 `config.yaml` 中 Zero `design_url` / `page_id` 时，同步更新 [task_brief.yaml](task_brief.yaml)。
- 修改抠图默认参数时，同步更新 `config.yaml` 的 `zero.cutout_plate_*` 与 [commands/cutout.md](commands/cutout.md)。
- 重大流程变更时更新 [workflow.md](workflow.md) 与 [SKILL.md](SKILL.md) 的 frontmatter `description`（便于 Agent 检索）。
