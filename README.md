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

## 产品工作台（第一版 MVP）

面向产品同事的本地网页入口支持：

- 简单密码登录
- Excel、菜品参考图与 plate / bowl 容器图上传
- 每批任务独立保存，避免输入、输出和日志互相覆盖
- 提交任务后自动开始批量生图与透明 PNG 抠图
- 可切换到「任务与结果」查看自动刷新的实时进度、错误与未完成项
- 透明 PNG ZIP 和结果 Excel 下载

首次使用时在 `.env` 中设置 `APP_PASSWORD`，然后运行：

```bash
streamlit run product_app.py
```

浏览器打开终端显示的本地地址。运行数据保存在 `jobs/`，该目录已被 Git 忽略，不会提交业务 Excel、参考图或生成结果。

Excel 至少包含 `dish_id`、`dish_name`、`container_type`，其中 `container_type` 只能是 `plate` 或 `bowl`。如果某行没有 `reference_url`，需上传文件名中包含对应 `dish_id` 的参考图，例如 `0001.jpg`。工作台不限制单批菜品数量，但大批量任务会增加处理时间和 API 费用。

## Render 自助部署

仓库包含 `Dockerfile`、`.dockerignore` 与 `render.yaml`，可直接创建 Render Blueprint：

1. 将代码推送到 GitHub。
2. 在 Render Dashboard 选择 **New → Blueprint** 并连接本仓库。
3. 为 `APP_PASSWORD`、`COMPANY_AI_BASE_URL`、`COMPANY_AI_API_KEY` 设置真实值。
4. 确认服务带有挂载到 `/app/jobs` 的持久化磁盘。
5. 部署完成后访问 Render 提供的 HTTPS 地址。

`jobs/` 仅用于运行期任务数据，不进入 Docker 镜像或 Git。API Key 和密码必须通过 Render Environment 配置，不能写入仓库。

## macOS 本地工作台 Release

不使用服务器时，可以生成供产品同学下载的本地工作台包：

```bash
python3 scripts/build_local_workbench_release.py
```

输出文件：

```text
dist/food_image_workbench_macos_v1.zip
```

产品同学解压后：

1. 管理员双击 `首次安装.command`，输入公司 API Base URL、公司统一 API Key 和工作台密码。
2. 日常使用双击 `启动工作台.command`。
3. 浏览器自动打开 <http://localhost:8501>。
4. 使用完毕可双击 `停止工作台.command`。

公司统一 Key 不会写入 Release ZIP，而是在每台授权电脑首次安装时保存到本机 `.env`。本地电脑所有者理论上可以读取该文件；如果必须隐藏统一 Key，应改用公司 API 网关或服务器代理。

仅限内部授权人员使用的预配置包可运行：

```bash
python3 scripts/build_local_workbench_release.py --internal-preconfigured
```

它会从构建电脑的本地 `.env` 读取公司 Base URL 和统一 Key，生成：

```text
dist/food_image_workbench_macos_v1_internal_preconfigured.zip
```

产品同学首次安装时只需设置工作台密码。该 ZIP 包含可被提取的公司统一 Key，禁止提交 Git、上传公开网盘或转发给非授权人员。

## 工程操作面板（可选）

```bash
streamlit run app.py
```

## 在线 Demo

GitHub Pages 静态 Demo 展示 `food_image_batch_pipeline` 的四步流程与 GitHub 使用入口：

- 在线访问：<https://donnylu2023-eng.github.io/food_image_pipeline/>
- 页面源码：[`docs/index.html`](docs/index.html)
- 本地预览：`python3 -m http.server 8000 --directory docs`，然后访问 <http://localhost:8000>

Demo 仅使用示例文字和 CSS 图形，不包含真实 API Key、业务 Excel 或公司内部图片。

## GitHub Pages 部署

1. 将 `docs/` 与本 README 的更新提交并推送到 GitHub 默认分支。
2. 打开仓库的 **Settings → Pages**。
3. 在 **Build and deployment** 中选择 **Deploy from a branch**。
4. Branch 选择默认分支（通常为 `main`），目录选择 `/docs`，点击 **Save**。
5. 等待 GitHub Pages 发布完成后，通过上方「在线 Demo」地址访问。

页面中的 CSS 与 JavaScript 均使用相对路径，适配仓库子路径下的 GitHub Pages 部署。

## 许可证与数据

交付包不含真实 API Key、`.env` 或业务 Excel 全量数据。请自行准备 `data/dishes.xlsx` 与参考图。
