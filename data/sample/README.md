# 示例菜品（开箱即可跑通 ①生图）

| 内容 | 位置 |
|------|------|
| 示例 Excel（dish_id 0001–0006 / dish_name / container_type） | 本目录 `dishes_sample.xlsx`，脚本默认读取 `data/dishes.xlsx` |
| 示例参考图 0001–0006 | `references/0001.jpg … 0006.jpg`（脚本按 `references/{dish_id}.jpg` 读取，原始文件在 `data/示例菜品+参考图/`） |
| 固定容器图 | `assets/fixed_plate.png`、`assets/fixed_bowl.png` |

一键补齐（新环境 / SE 技能库里 xlsx 与图片不会随包下发）：

```bash
python3 scripts/bootstrap_sample_data.py
python3 scripts/01_validate_inputs.py
python3 scripts/02_generate_images.py --attempt 0 --no-auto-retry
```

换成正式数据：替换 `data/dishes.xlsx` 与 `references/*.jpg`（dish_id 必须四位补零，与文件名一致）。
