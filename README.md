# 环录匣 reelring

车载环录（前挡/后挡双机位）的录片段、环槽（圆盘）、片段册、索引与掉电留痕演示系统。
后端 FastAPI + SQLite（`backend/`，端口 12600），前端 React + Vite（`frontend/`，
生产由 nginx 托管并把 `/api/` 代理到 `api:12600`，宿主端口 7600），
`docker compose up --build` 即可拉起整套（数据卷 `./data` → `/data/reelring.db`）。

## 本次改动：卡面改槽入口（reelring-16）

入口在**卡面页**（`/card`，`frontend/src/pages/CardFace.jsx`）：每张卡一行
槽数输入框 +「改槽」按钮（testid：`slot-count-input-{camera_id}`、
`slot-count-button-{camera_id}`），后端落点 `POST /api/卡面/槽数`
（`backend/app/routers/card.py` → 唯一裁决 `backend/app/services/card_slots.py`）。

本卡只贯彻**一种**结果（工单两次“必须和所听的结果相反”）：

- 前卡初始 6 槽，槽 0–4 有已封口、槽 5 空；把槽数改成 3（所听指令值=3）
  → 结果相反：**拒绝改小，槽数守住 6**，返回 409；槽上段、索引逐行不动，
  圆盘仍只画且完整画 0–5；不产生作废索引。
- 高槽上若是**写入中**，同样拒绝；该段不会被偷偷封口，索引不会变已提交。
- 改大（6→8）只改卡面数字，已有段槽号/状态不变；改成相同数是 no-op。
- 仅当新槽数以上没有任何在册段时，改小才提交，且不触碰任何段行。

拒绝在事务内“先写新数 → 清点高槽段 → 抛 409 → 整笔回滚”，杜绝“皮改了、
圆盘仍画范围外槽”。故障接缝 `REELRING_FAULT=after_count`（抛错）/
`after_count-kill`（`os._exit(1)`）用于改中失败回退验证。

## 四条自动化（可单独复跑）

见 [`automation/README.md`](automation/README.md)：

```bash
bash automation/run_all.sh
# 或单独：/tmp/reelvenv/bin/python automation/01_shrink_crosscheck.py … 04_…
```

红证据 `automation/evidence/red-01-shrink-crosscheck.log`（无入口时 404 先失败）；
绿证据 `automation/evidence/green-0{1..4}_*.log`，合计 228 条断言全过。

## 本地开发

```bash
# 后端
python3 -m venv /tmp/reelvenv && /tmp/reelvenv/bin/pip install -r backend/requirements.txt
REELRING_DB=/tmp/reelring.db /tmp/reelvenv/bin/python -m uvicorn \
  app.main:app --app-dir backend --host 127.0.0.1 --port 12600

# 前端（另一个终端；vite dev 已配 /api → 127.0.0.1:12600 代理）
cd frontend && npm install --cache /tmp/npm-cache && npm run dev
# 生产构建 + 预览（preview 也配了 /api 代理到 12600，端口 7600）
npm run build && npm run preview
```

健康检查：`GET http://127.0.0.1:12600/api/健康`。
