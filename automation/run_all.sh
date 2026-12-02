#!/usr/bin/env bash
# 环录匣 reelring-16 改槽数 —— 四条自动化一键复跑。
# 每条脚本都独立起真实 uvicorn + 独立临时库，可单独运行：
#   REELRING_PYTHON=/path/to/python bash automation/run_all.sh
#   /tmp/reelvenv/bin/python automation/01_shrink_crosscheck.py
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
EVID="$HERE/evidence"
mkdir -p "$EVID"

if [ -n "${REELRING_PYTHON:-}" ] && [ -x "$REELRING_PYTHON" ]; then
  PY="$REELRING_PYTHON"
elif [ -x /workspace/.venv/bin/python ]; then
  PY=/workspace/.venv/bin/python
elif [ -x /tmp/reelvenv/bin/python ]; then
  PY=/tmp/reelvenv/bin/python
else
  PY="$(command -v python3)"
fi
echo "[run_all] 使用解释器：$PY"
"$PY" -c "import fastapi, uvicorn" 2>/dev/null || {
  echo "[run_all] 该解释器缺少 fastapi/uvicorn，请先：$PY -m pip install -r /workspace/backend/requirements.txt"
  exit 3
}

SCRIPTS=(
  "01_shrink_crosscheck.py:01-改小结果对拍"
  "02_low_seals_preserved.py:02-低槽封口保全"
  "03_shrink_rollback.py:03-改中失败回退"
  "04_rear_card_corroboration.py:04-后挡槽数旁证"
)

rc_total=0
for item in "${SCRIPTS[@]}"; do
  file="${item%%:*}"
  title="${item##*:}"
  log="$EVID/green-${file%.py}.log"
  echo ""
  echo "========================================================================"
  echo "=== 运行 $title ($file)"
  echo "========================================================================"
  "$PY" "$HERE/$file" 2>&1 | tee "$log"
  rc=${PIPESTATUS[0]}
  if [ "$rc" -ne 0 ]; then
    echo "[run_all] $title 失败（exit=$rc），日志：$log"
    rc_total=1
  else
    echo "[run_all] $title 通过，日志：$log"
  fi
done

echo ""
if [ "$rc_total" -eq 0 ]; then
  echo "[run_all] 四条自动化全部通过。证据日志：$EVID/green-*.log"
else
  echo "[run_all] 存在失败项，见上方日志。"
fi
exit "$rc_total"
