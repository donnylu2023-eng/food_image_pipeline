#!/bin/bash

set -e

START_TS=$(date +%s)
START_TIME=$(date "+%Y-%m-%d %H:%M:%S")
echo "=== 开始执行时间：${START_TIME} ==="

cd ~/Desktop/food_image_pipeline

source .venv/bin/activate

FAILED_FILE="logs/failed_dish_ids.txt"
MAX_RETRY_ROUNDS=5

echo "=== 第一轮：生成 Excel 里所有菜 ==="
python3 scripts/02_generate_images.py

FIRST_PASS_END_TIME=$(date "+%Y-%m-%d %H:%M:%S")
echo "=== 第一轮完成时间：${FIRST_PASS_END_TIME} ==="

if [ -s "$FAILED_FILE" ]; then
  echo "=== 第一轮剩余失败编号 ==="
  cat "$FAILED_FILE"
else
  echo "=== 第一轮剩余失败编号：none ==="
fi

round=1
while [ "$round" -le "$MAX_RETRY_ROUNDS" ]; do
  if [ ! -s "$FAILED_FILE" ]; then
    echo "=== 无剩余失败编号，全部完成 ==="
    break
  fi

  RETRY_START_TIME=$(date "+%Y-%m-%d %H:%M:%S")
  echo "=== 第 ${round} 轮补跑开始时间：${RETRY_START_TIME} ==="

  python3 scripts/02_generate_images.py --retry-failed

  echo "=== 第 ${round} 轮剩余失败编号 ==="
  if [ -s "$FAILED_FILE" ]; then
    cat "$FAILED_FILE"
  else
    echo "none"
  fi

  if [ ! -s "$FAILED_FILE" ]; then
    echo "=== 无剩余失败编号，全部完成 ==="
    break
  fi

  if [ "$round" -lt "$MAX_RETRY_ROUNDS" ]; then
    echo "=== 等待 5 秒后开始下一轮补跑 ==="
    sleep 5
  fi

  round=$((round + 1))
done

if [ -s "$FAILED_FILE" ]; then
  echo "Still failed after max retry rounds:"
  cat "$FAILED_FILE"
fi

END_TS=$(date +%s)
END_TIME=$(date "+%Y-%m-%d %H:%M:%S")
ELAPSED=$((END_TS - START_TS))
MINUTES=$((ELAPSED / 60))
SECONDS=$((ELAPSED % 60))

echo "=== 全部执行完成：${END_TIME} ==="
echo "=== 总耗时：${MINUTES}分${SECONDS}秒 ==="
