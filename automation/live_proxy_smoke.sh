#!/usr/bin/env bash
# 补充冒烟（不属于四条编号自动化）：按 docker-compose/nginx 的部署形态验证——
# vite preview 在 :7600 托管 frontend/dist，并把 /api 代理到真实 uvicorn :12600；
# 经 :7600 走工单主序列（Block C 摆场 → 6→3 拒绝 → 6→8 → 8→8 → 后挡），
# 然后干净重启后端、同库再读，验证卡面数字持久。
set -u

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG="$HERE/evidence/live-proxy-smoke.log"
mkdir -p "$HERE/evidence"
exec > >(tee "$LOG") 2>&1

LIVE=/tmp/reelring-live-smoke
mkdir -p "$LIVE"
rm -f "$LIVE"/reelring.db "$LIVE"/reelring.db-wal "$LIVE"/reelring.db-shm
PY="${REELRING_PYTHON:-/tmp/reelvenv/bin/python}"
[ -x "$PY" ] || PY="$(command -v python3)"
VITE_JS=/workspace/frontend/node_modules/vite/bin/vite.js

BPID=""; WPID=""
cleanup() {
  kill "$BPID" "$WPID" 2>/dev/null
  sleep 1
  kill -9 "$BPID" "$WPID" 2>/dev/null
}
trap cleanup EXIT

echo "[smoke] python=$PY"
cd /workspace/backend
REELRING_DB=$LIVE/reelring.db "$PY" -m uvicorn app.main:app --app-dir /workspace/backend \
  --host 127.0.0.1 --port 12600 --log-level warning >"$LIVE/backend.log" 2>&1 &
BPID=$!
for _ in $(seq 1 60); do
  curl -s -m 2 http://127.0.0.1:12600/api/健康 >/dev/null 2>&1 && break
  if ! kill -0 "$BPID" 2>/dev/null; then
    echo "[smoke] uvicorn 提前退出，日志："; cat "$LIVE/backend.log"; exit 1
  fi
  sleep 0.5
done

# 必须在 frontend 目录启动，vite 才能找到 dist/ 与 vite.config.js；
# 子 shell 里 exec node，使 $! 直接是 vite node 进程，trap 能精确清理。
( cd /workspace/frontend && exec node "$VITE_JS" preview --host 127.0.0.1 --port 7600 ) \
  >"$LIVE/preview.log" 2>&1 &
WPID=$!
for _ in $(seq 1 60); do
  curl -s -m 2 http://127.0.0.1:7600/ >/dev/null 2>&1 && break
  if ! kill -0 "$WPID" 2>/dev/null; then
    echo "[smoke] vite preview 提前退出，日志："; cat "$LIVE/preview.log"; exit 1
  fi
  sleep 0.5
done

echo "=== SPA bundle served on :7600 ==="
curl -s http://127.0.0.1:7600/ | grep -o 'assets/index-[^"]*\.js' | head -1
echo "=== /api/健康 through proxy :7600 -> :12600 ==="
curl -s "http://127.0.0.1:7600/api/健康"; echo

"$PY" - <<'PYEOF'
import sys
sys.path.insert(0, "/workspace/automation")
import harness as H

B = "http://127.0.0.1:7600"

def call(path, method="GET", payload=None):
    return H.http_raw(B, path, method, payload, timeout=15)

fails = []
def ck(cond, msg):
    print(("PASS  " if cond else "FAIL  ") + msg)
    if not cond:
        fails.append(msg)

st, cards = call("/api/卡面")
ck(st == 200 and cards[0]["slot_count"] == 6, f"proxy GET /卡面 baseline front=6 (st={st})")
st, _ = call("/api/机位/1/开录", "POST")
ck(st == 200, "前挡开录 200")
bad = None
for i in range(12):
    st, b = call("/api/采集/送帧", "POST", {"camera_id": 1})
    if st != 200:
        bad = (i + 1, st, b)
        break
ck(bad is None, f"真实链路 12 送帧全部 200（bad={bad}）")
st, _ = call("/api/机位/1/停录", "POST")
ck(st == 200, "前挡停录 200")

st, body = call("/api/卡面/槽数", "POST", {"camera_id": 1, "slot_count": 3})
ck(st == 409, f"经代理 6→3 唯一结果=拒绝 409（实际 {st}）")
card = next(r for r in call("/api/卡面")[1] if r["camera_id"] == 1)
ck(card["slot_count"] == 6 and card["sealed"] == 5,
   f"卡面守住 6 且已封口=5（count={card['slot_count']}, sealed={card['sealed']}）")
face = call("/api/环面?camera_id=1")[1]
ck([s["slot_no"] for s in face["slots"]] == list(range(6)), "环面恰画槽 0..5")
ck([s["state"] for s in face["slots"]] == ["已封口"] * 5 + ["空"], "环面槽0-4封口/槽5空")

st, body = call("/api/卡面/槽数", "POST", {"camera_id": 1, "slot_count": 8})
ck(st == 200 and isinstance(body, dict) and body.get("action") == "expanded",
   f"6→8 expanded（st={st}）")
st, body = call("/api/卡面/槽数", "POST", {"camera_id": 1, "slot_count": 8})
ck(st == 200 and isinstance(body, dict) and body.get("action") == "unchanged", "8→8 unchanged")
rear = next(r for r in call("/api/卡面")[1] if r["camera_id"] == 2)
ck(rear["slot_count"] == 4, "后挡旁读仍 4")

print("DRIVER_FAILS =", len(fails))
sys.exit(1 if fails else 0)
PYEOF
DRC=$?
echo "DRIVER_EXIT=$DRC"

echo "=== clean restart backend on same DB（停干净再拉起来）==="
kill "$BPID" 2>/dev/null
wait "$BPID" 2>/dev/null
BPID=""
sleep 1
cd /workspace/backend
REELRING_DB=$LIVE/reelring.db "$PY" -m uvicorn app.main:app --app-dir /workspace/backend \
  --host 127.0.0.1 --port 12600 --log-level warning >>"$LIVE/backend.log" 2>&1 &
BPID=$!
for _ in $(seq 1 60); do
  curl -s -m 2 http://127.0.0.1:12600/api/健康 >/dev/null 2>&1 && break
  if ! kill -0 "$BPID" 2>/dev/null; then
    echo "[smoke] uvicorn 提前退出，日志："; cat "$LIVE/backend.log"; exit 1
  fi
  sleep 0.5
done
echo -n "after restart via :7600 proxy -> "
curl -s "http://127.0.0.1:7600/api/卡面" | "$PY" -c \
  "import sys,json; rows=json.load(sys.stdin); print('front =', next(r['slot_count'] for r in rows if r['camera_id']==1), '| rear =', next(r['slot_count'] for r in rows if r['camera_id']==2))"

echo "=== backend log errors ==="
grep -iE "error|traceback|exception" "$LIVE/backend.log" || echo "none"
echo "LIVE_PROXY_SMOKE_DONE driver_rc=$DRC"
exit "$DRC"
