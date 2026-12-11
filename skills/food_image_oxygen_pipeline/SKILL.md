---
name: food-image-oxygen-pipeline
description: >-
  Oxygen-Product-Pro 菜品商品图链路：① 生图 → ② 只抠菜品本身 → ③ 微调（羽化/按菜品调色阴影/碗透视遮挡）
  → ④ 叠加到固定参考容器（盘/碗）正中间，菜品占比 58%，输出透明 PNG。
  引用 scripts/02_generate_images.py、06b_unify_plate.py、config.oxygen_test.yaml。
---

# Food Image Oxygen Pipeline

**Oxygen-Product-Pro** 专属菜品商品图生产链路。**只包含这一套流程**，不含 image2 / Gemini 旧链路。

## 流程（必读）

```
① 生图      Oxygen-Product-Pro 生成带场景菜品图      → output/oxygen_test_candidates/
② 抠菜品    rembg 前景分离，只保留菜品（去掉白盘/白碗/阴影）
③ 微调      羽化 + 差分软阴影（按菜品主色调色，顶部无阴影）+ 碗前后沿透视遮挡
④ 叠加      菜品贴到 assets/fixed_plate.png / fixed_bowl.png 正中间，占比 58%
```

②③④ 由 `scripts/06b_unify_plate.py` 一次完成。

| 步骤 | 命令文档 |
|------|----------|
| ① 生图 | [commands/generate.md](commands/generate.md) |
| ②③④ 抠菜+微调+叠加 | [commands/unify.md](commands/unify.md) |

## 快速命令（仓库根目录）

```bash
# ① 生图（单菜）
FOOD_PIPELINE_CONFIG=config.oxygen_test.yaml \
  python3 scripts/02_generate_images.py \
  --excel-path data/dishes.xlsx --dish-id 0001 --force

# ②③④ 抠菜品 + 微调 + 叠加（单菜）
U2NET_HOME=$PWD/cache/rembg \
  python3 scripts/06b_unify_plate.py \
  --input-dir output/oxygen_test_candidates \
  --output-dir output/oxygen_test_unified_plate \
  --dish-id 0001 --container-type plate --overwrite
```

## 微调参数（`config.oxygen_test.yaml` → `unify_plate`）

| 配置项 | 值 | 含义 |
|--------|----|------|
| `food_area_target` | 0.58 | 菜品占容器面积 58% |
| `alpha_feather_sigma` | 6.0 | 菜品边缘羽化 |
| `shadow_sigma` | 12.0 | 软阴影模糊半径 |
| `shadow_opacity` | 0.45 | 阴影不透明度 |
| `shadow_dx` / `shadow_dy` | 6 / 10 | 阴影偏移（右下） |
| `shadow_tint_ratio` | 0.5 | 阴影按菜品主色调色（非黑色） |
| `bowl_opening_ratio` | 0.77 | 碗开口比例（前沿遮挡高度） |
| `bowl_foreshorten` | 0.90 | 碗内菜品纵向透视压缩 |

## 硬性规则

1. **只用 Oxygen-Product-Pro**，禁止 gpt-image-2 等其他模型。
2. **只抠菜品本身**；盘/碗由 `assets/fixed_*.png` 模板统一，保证跨菜容器一致。
3. 输出必须是**透明 PNG**，保留完整容器边缘，菜品居中。
4. 阴影**顶部无阴影**，颜色按菜品主色调色，不要黑色。
5. 碗类容器：前沿必须盖在菜品下缘之上（透视遮挡），碗沿不能被菜品吃掉。

## 输入输出

| 步骤 | 输入 | 输出 |
|------|------|------|
| ① | `data/dishes.xlsx`、`references/{dish_id}.jpg`、`assets/fixed_*.png`、`config.oxygen_test.yaml` prompts | `output/oxygen_test_candidates/{dish_id}_attempt0_cand1.png` |
| ②③④ | candidates + `assets/fixed_*.png` | `output/oxygen_test_unified_plate/{dish_id}_attempt0_cand1_final.png` |

> 三类输入素材（菜品信息表格、菜品参考图、容器参考图）的**格式与样式要求**见 [input_format.md](input_format.md)。
> 容器参考图（盘/碗）**可自行替换**，替换方法也在其中。

## 运行位置

Key 从环境变量读取：`OXYGEN_API_KEY`、`OXYGEN_BASE_URL`。变量为空时提示用户补齐，不要索要明文 Key，也不要写入任何文件。

rembg 模型缓存：`U2NET_HOME=$PWD/cache/rembg`（首次运行自动下载 u2net 模型）。

## 预览验证

最终 PNG 是透明底，白盘/白碗在白底上看不清边缘，可在浅灰底（#F0F0F0）合成预览检查，见 [commands/unify.md](commands/unify.md)。
