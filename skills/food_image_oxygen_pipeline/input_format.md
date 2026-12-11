# 输入素材格式与样式规范

使用本专家前，请按本文件准备三类素材。SE 技能库只保存文本，**Excel 与图片需通过 issue 附件上传或放入本机仓库**，专家运行时会读取。

## 1. 菜品信息表格（Excel `.xlsx`）

必填 3 列 + 可选 2 列，**列名必须完全一致**（小写、下划线）：

| 列名 | 必填 | 说明 | 示例 |
|------|------|------|------|
| `dish_id` | 是 | 菜品编号，数字或数字字符串，脚本自动补零为 4 位 | `1` 或 `0001` |
| `dish_name` | 是 | 菜品名称 | `百合桃仁蜜豆` |
| `container_type` | 是 | 容器类型，只能填 `plate` 或 `bowl` | `plate` |
| `reference_url` | 否 | 菜品参考图 URL（http/https）或本地路径；不填则用 `references/{dish_id}.jpg` | `https://…/0001.jpg` |
| `dish_visual_desc` | 否 | 菜品视觉补充描述（会追加进生图提示词） | `蜜豆点缀、桃仁酥脆` |

示例行：

| dish_id | dish_name | container_type | reference_url | dish_visual_desc |
|---------|-----------|----------------|---------------|------------------|
| 0001 | 百合桃仁蜜豆 | plate | https://…/0001.jpg | |
| 0004 | 百香果虾 | bowl | https://…/0004.jpg | |

## 2. 菜品参考图（每个 dish 一张）

提供方式二选一：

- **方式 A（推荐）**：Excel 的 `reference_url` 列填 http/https 图片 URL，脚本自动下载。
- **方式 B**：把图片放到 `references/{dish_id}.jpg`（按 dish_id 命名，如 `references/0001.jpg`）。

样式要求：

- 单一菜品，主体清晰、居中、无遮挡。
- 菜品占画面主体，避免过小或被裁切。
- 背景、容器、角度会被忽略，但菜品主体本身要干净，不要带文字/水印。

## 3. 容器参考图（盘/碗模板，**可自行替换**）

位置与替换方式：

- 本地文件：`assets/fixed_plate.png`（盘）、`assets/fixed_bowl.png`（碗），直接覆盖同名 PNG 即可替换。
- 远程 URL：改 `config.oxygen_test.yaml` 的 `assets.fixed_plate_url` / `assets.fixed_bowl_url`。

样式要求（保证跨菜容器一致）：

- **透明 PNG**，只含容器本身（当前参考图 460×460 RGBA）。
- 浅色暖米白哑光陶瓷质感，无花纹，简洁。
- 盘：浅盘、低沿、宽口、圆润厚边。
- 碗：中等深度、侧壁较高、圆润厚边。
- 统一约 45° 俯视角度。
