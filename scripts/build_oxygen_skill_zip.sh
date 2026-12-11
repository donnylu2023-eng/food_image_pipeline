#!/usr/bin/env bash
# 构建 Oxygen-Product-Pro 专属技能包（只含 Oxygen 新流程，不含 image2/Gemini 旧链路）。
# 用法：
#   bash scripts/build_oxygen_skill_zip.sh                 # -> dist/food-image-batch-pipeline-skill.zip
#   bash scripts/build_oxygen_skill_zip.sh /tmp/skill.zip  # 指定产物路径
#
# 包内容 = Oxygen 技能文档（skills/food_image_oxygen_pipeline）+ Oxygen 脚本 + config.oxygen_test.yaml
#          + 容器图 + 示例数据（references/、data/dishes.xlsx）
# 默认不打包 .env：Key 由「专家环境变量」OXYGEN_API_KEY / OXYGEN_BASE_URL 注入。
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

SKILL_DIR="skills/food_image_oxygen_pipeline"
SAMPLE_EXCEL="data/示例菜品+参考图/示例菜品Excel.xlsx"
OUT_ZIP="${1:-dist/food-image-batch-pipeline-skill.zip}"

for f in "$SKILL_DIR/SKILL.md" config.oxygen_test.yaml requirements.txt LICENSE .env.example "$SAMPLE_EXCEL" assets/fixed_plate.png assets/fixed_bowl.png; do
  [[ -f "$f" ]] || { echo "缺少文件: $f" >&2; exit 1; }
done

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT

mkdir -p "$STAGE/commands" "$STAGE/assets" \
         "$STAGE/scripts/providers" "$STAGE/references" "$STAGE/data"

# Oxygen 技能文档
cp "$SKILL_DIR/SKILL.md" "$SKILL_DIR/workflow.md" "$SKILL_DIR/task_brief.yaml" "$SKILL_DIR/input_format.md" "$STAGE/"
cp "$SKILL_DIR/commands/"*.md "$STAGE/commands/"

# Oxygen 配置与依赖
cp config.oxygen_test.yaml requirements.txt LICENSE .env.example "$STAGE/"

# Oxygen 脚本（只含生图 + 抠菜/微调/叠加 及其依赖）
cp scripts/02_generate_images.py \
   scripts/06b_unify_plate.py \
   scripts/image_provider.py \
   scripts/utils.py \
   "$STAGE/scripts/"
cp scripts/providers/__init__.py \
   scripts/providers/base.py \
   scripts/providers/company_gemini_provider.py \
   scripts/providers/company_gpt_image_edit_provider.py \
   scripts/providers/jd_lingjing_provider.py \
   scripts/providers/openai_provider.py \
   scripts/providers/runware_provider.py \
   "$STAGE/scripts/providers/"

# 容器图（参考容器）
cp assets/fixed_plate.png assets/fixed_bowl.png "$STAGE/assets/"

# 示例数据：参考图按 references/{dish_id}.jpg 放置；Excel 作为 data/dishes.xlsx
if compgen -G "references/*.jpg" > /dev/null; then
  cp references/*.jpg "$STAGE/references/"
else
  echo "警告: references/*.jpg 不存在，示例参考图缺失（①生图会失败）" >&2
fi
cp "$SAMPLE_EXCEL" "$STAGE/data/dishes.xlsx"

# 简要 README
cat > "$STAGE/README.md" << 'README_EOF'
# Food Image Oxygen Pipeline（Oxygen-Product-Pro 专属）

菜品商品图生产链路：① 生图 → ② 只抠菜品本身 → ③ 微调 → ④ 叠加参考容器居中（占比 58%）。

入口文档：`SKILL.md`。命令见 `commands/generate.md`、`commands/unify.md`。

## 环境变量

- `OXYGEN_API_KEY`：Oxygen 网关 Key
- `OXYGEN_BASE_URL`：Oxygen 网关地址（默认 `http://llm-gw.jd.local/v1`）

## 依赖

```bash
pip install -r requirements.txt
```

## 快速开始（单菜 0001）

```bash
FOOD_PIPELINE_CONFIG=config.oxygen_test.yaml \
  python3 scripts/02_generate_images.py \
  --excel-path data/dishes.xlsx --dish-id 0001 --force

U2NET_HOME=$PWD/cache/rembg \
  python3 scripts/06b_unify_plate.py \
  --input-dir output/oxygen_test_candidates \
  --output-dir output/oxygen_test_unified_plate \
  --dish-id 0001 --container-type plate --overwrite
```
README_EOF

mkdir -p "$(dirname "$OUT_ZIP")"
OUT_ABS="$(cd "$(dirname "$OUT_ZIP")" && pwd)/$(basename "$OUT_ZIP")"

[[ -f "$OUT_ABS" ]] && rm -f "$OUT_ABS"

( cd "$STAGE" && zip -qr -X "$OUT_ABS" . -x '*.DS_Store' -x '__pycache__/*' )

echo "已生成: $OUT_ABS"
echo "文件数: $(unzip -l "$OUT_ABS" | tail -1 | awk '{print $2}')"
echo "大小:   $(du -h "$OUT_ABS" | cut -f1)"
