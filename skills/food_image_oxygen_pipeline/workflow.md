# 端到端流程（Oxygen-Product-Pro 专属）

本 Skill 只描述 Oxygen-Product-Pro 菜品商品图链路。优先使用已有 CLI，**不要擅自改业务脚本**。

## 总览

```mermaid
flowchart LR
  A["① 生图<br/>Oxygen-Product-Pro"] --> B["② 抠菜品本身"]
  B --> C["③ 微调<br/>羽化/调色阴影/碗透视"]
  C --> D["④ 叠加参考容器居中<br/>占比 58%"]
```

| 步骤 | 做什么 | 脚本 | 产出 |
|------|--------|------|------|
| **① 生图** | 参考图 + 容器图 + 提示词 → Oxygen 菜品图 | `02_generate_images.py` | `output/oxygen_test_candidates/` |
| **② 抠菜品** | rembg 前景分离，只保留菜品 | `06b_unify_plate.py` | — |
| **③ 微调** | 羽化 + 调色软阴影 + 碗透视遮挡 | `06b_unify_plate.py` | — |
| **④ 叠加** | 菜品贴到固定容器正中间，占比 58% | `06b_unify_plate.py` | `output/oxygen_test_unified_plate/` |

②③④ 由 `06b_unify_plate.py` 一次完成。

## 步骤 ① 生图

```bash
FOOD_PIPELINE_CONFIG=config.oxygen_test.yaml \
  python3 scripts/02_generate_images.py \
  --excel-path data/dishes.xlsx --dish-id 0001 --force
```

细则 → [commands/generate.md](commands/generate.md)

## 步骤 ②③④ 抠菜品 + 微调 + 叠加

```bash
U2NET_HOME=$PWD/cache/rembg \
  python3 scripts/06b_unify_plate.py \
  --input-dir output/oxygen_test_candidates \
  --output-dir output/oxygen_test_unified_plate \
  --dish-id 0001 --container-type plate --overwrite
```

细则与微调参数 → [commands/unify.md](commands/unify.md)

## plate vs bowl 容器

| | plate | bowl |
|---|-------|------|
| Excel `container_type` | `plate` | `bowl` |
| 容器参考图 | `assets/fixed_plate.png` | `assets/fixed_bowl.png` |
| `--container-type` | `plate` | `bowl` |
| 特殊处理 | 无 | 前沿遮挡 + 纵向透视压缩 |

## 运行前自检

```bash
ls data/dishes.xlsx references assets/fixed_plate.png assets/fixed_bowl.png
echo "OXYGEN_API_KEY 是否已配置（不打印明文）"
```
