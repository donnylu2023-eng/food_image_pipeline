# Command: Oxygen-Product-Pro 链路（生图 → 抠菜品本身 → 微调 → 叠加参考容器）

Oxygen-Product-Pro 专属生产链路：只抠菜品本身，微调后叠加到固定参考容器。

## 目标

用 **Oxygen-Product-Pro** 生成带场景的菜品图，然后**只抠出菜品本身**，经过微调（羽化、按菜品主色调色的软阴影、碗透视遮挡）后，**叠加到固定参考容器（盘/碗）的正中间**，输出透明 PNG。菜品占容器面积 **58%**。

## 四段流程（②③④ 由 `06b_unify_plate.py` 一次完成）

```
① 生图      Oxygen-Product-Pro 生成带场景菜品图      → output/oxygen_test_candidates/
② 抠菜品    rembg 前景分离，只保留菜品（去掉白盘/白碗/阴影）
③ 微调      羽化 + 差分软阴影（按菜品主色调色，顶部无阴影）+ 碗前后沿透视遮挡
④ 叠加      菜品贴到 assets/fixed_plate.png / fixed_bowl.png 正中间，占比 58%
```

## ① 生图

```bash
FOOD_PIPELINE_CONFIG=config.oxygen_test.yaml \
  python3 scripts/02_generate_images.py \
  --excel-path data/测试菜品Excel_local6.xlsx \
  --dish-id 0001 \
  --force
```

- 模型：`config.oxygen_test.yaml` → `providers.company_gpt_image_edit.model` = **Oxygen-Product-Pro**
- 端点：`/images/edits`；Key 从 `OXYGEN_API_KEY` / `OXYGEN_BASE_URL` 读取
- 输出：`output/oxygen_test_candidates/{dish_id}_attempt{attempt}_cand{candidate_idx}.png`
- 单菜用 `--dish-id`，全量去掉该参数；`--force` 覆盖已有候选图

## ②③④ 抠菜品 + 微调 + 叠加

```bash
U2NET_HOME=$PWD/cache/rembg \
  python3 scripts/06b_unify_plate.py \
  --input-dir output/oxygen_test_candidates \
  --output-dir output/oxygen_test_unified_plate \
  --dish-id 0001 \
  --container-type plate \
  --overwrite
```

| Flag | 说明 |
|------|------|
| `--input-dir` | 生图目录（`output/oxygen_test_candidates`） |
| `--output-dir` | 最终透明 PNG 目录（`output/oxygen_test_unified_plate`） |
| `--dish-id` | 可重复，只跑指定菜 |
| `--container-type` | `plate` 或 `bowl`，决定用哪个参考容器模板 |
| `--overwrite` | 覆盖已有输出 |

输出：`output/oxygen_test_unified_plate/{dish_id}_attempt{attempt}_cand{candidate_idx}_final.png`

## 微调参数（`config.oxygen_test.yaml` → `unify_plate`）

`06b_unify_plate.py` 启动时读取 `unify_plate` 段覆盖脚本默认值；脚本默认指向 `config.oxygen_test.yaml`，同时尊重 `FOOD_PIPELINE_CONFIG`。

| 配置项 | 当前值 | 含义 |
|--------|--------|------|
| `food_area_target` | **0.58** | 菜品占容器面积 **58%** |
| `food_clip_shrink` | 0.90 | 菜品裁剪到容器内椭圆的收缩系数 |
| `food_scale_max` | 2.5 | 菜品放大上限 |
| `alpha_feather_sigma` | 6.0 | 菜品边缘羽化强度 |
| `shadow_sigma` | 12.0 | 软阴影高斯模糊半径 |
| `shadow_opacity` | 0.45 | 阴影不透明度 |
| `shadow_dx` / `shadow_dy` | 6 / 10 | 阴影偏移（右下） |
| `shadow_tint_ratio` | 0.5 | 阴影按菜品主色调色（`food_color × 0.5`，非黑色） |
| `bowl_opening_ratio` | 0.77 | 碗开口占碗高比例（决定前沿遮挡高度） |
| `bowl_foreshorten` | 0.90 | 碗内菜品纵向透视压缩 |

## 关键规则

1. **只用 Oxygen-Product-Pro**，禁止 gpt-image-2 等其他模型。
2. **只抠菜品本身**，不要用「把菜抠出来」之外的旧 food-only 方法；盘/碗由 `assets/fixed_*.png` 模板统一，保证跨菜容器一致。
3. 输出必须是**透明 PNG**，保留完整容器边缘，菜品居中。
4. 阴影**顶部无阴影**，颜色按菜品主色调色，不要黑色。
5. 碗类容器：前沿必须盖在菜品下缘之上（透视遮挡），碗沿不能被菜品吃掉。
6. 盘/碗容器由 `assets/fixed_plate.png` / `assets/fixed_bowl.png` 模板统一，跨菜保持一致。

## 预览验证

最终 PNG 是透明底，白碗/白盘在白底上看不清边缘。可在浅灰底（如 #F0F0F0）上合成预览图检查：

```python
import numpy as np
from PIL import Image
img = np.array(Image.open("output/oxygen_test_unified_plate/0001_attempt0_cand1_final.png").convert("RGBA"))
a = img[:, :, 3]
bg = np.full((*a.shape, 3), 240, np.uint8)
fa = (a / 255.0)[:, :, None]
comp = (img[:, :, :3].astype(np.float32) * fa + bg.astype(np.float32) * (1 - fa)).astype(np.uint8)
Image.fromarray(comp).save("output/oxygen_test_unified_plate_preview/0001_attempt0_cand1_preview.png")
```

## 下一步

Oxygen 链路直接产出最终透明 PNG，即最终交付物，无需后续排版步骤。
