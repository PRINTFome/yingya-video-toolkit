#!/usr/bin/env bash
# 影芽（YingYa AIGC）视频生成 API cURL 快速调用示例
# 文档：https://yingyaaigc.com/api-docs | 实时模型目录：https://api.yingyaaigc.com/v1/pricing

set -euo pipefail

API_BASE="${YINGYA_API_BASE:-https://api.yingyaaigc.com/v1}"
API_KEY="${YINGYA_API_KEY:-}"
MODEL="${YINGYA_VIDEO_MODEL:-}"
PROMPT="${1:-海边日落，镜头缓慢推近，自然电影光线}"

# 1. 免鉴权查询公开在售模型、分辨率/时长规格与实时积分价格
echo "==> 查询公开模型目录..."
curl -sS "${API_BASE}/pricing" | head -c 500
echo -e "\n"

if [[ -z "${API_KEY}" ]]; then
  echo "提示：请先设置环境变量 YINGYA_API_KEY（可在 https://yingyaaigc.com/keys 获取）"
  exit 0
fi

# 2. 验证密钥与当前账户积分
echo "==> 检查账户状态..."
curl -sS "${API_BASE}/account" \
  -H "Authorization: Bearer ${API_KEY}"
echo -e "\n"

if [[ -z "${MODEL}" ]]; then
  echo "提示：请设置 YINGYA_VIDEO_MODEL（从 ${API_BASE}/pricing 或模型广场复制 modelName）"
  exit 0
fi

# 3. 创建异步视频任务（带 Idempotency-Key 防止网络超时重试重复扣费）
IDEMPOTENCY_KEY="req-$(date +%s)-$$"
echo "==> 创建视频任务（model=${MODEL}, Idempotency-Key=${IDEMPOTENCY_KEY}）..."
CREATE_RESP="$(curl -sS -X POST "${API_BASE}/videos" \
  -H "Authorization: Bearer ${API_KEY}" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: ${IDEMPOTENCY_KEY}" \
  -d "{
    \"model\": \"${MODEL}\",
    \"prompt\": \"${PROMPT}\",
    \"ratio\": \"16:9\"
  }")"
echo "${CREATE_RESP}"

# 如已安装 jq，可进一步轮询并下载成片：
# TASK_ID=$(echo "${CREATE_RESP}" | jq -r '.id')
# curl -sS "${API_BASE}/videos/${TASK_ID}" -H "Authorization: Bearer ${API_KEY}"
# curl -L "${API_BASE}/videos/${TASK_ID}/content" -H "Authorization: Bearer ${API_KEY}" -o output.mp4
