# 环录匣 · 改槽数（reelring-16）四条自动化

四条脚本**互相独立、可单独复跑**；每条都自己起真实 uvicorn 子进程、用独立临时
SQLite 库（`REELRING_DB` 指向临时文件），摆场走真实 HTTP 采集链路
（开录 → 送帧 → 自动开段/封口），期望由 `harness.oracle_shrink` 从**原始表行**
独立重算，再与卡面 / 环面 / 片段册 / 索引 / 后挡五个 HTTP 面对拍。

## 唯一裁决（只贯彻一种结果）

工单在通用规格里列出了“拒绝”和“成功覆盖”两条路，但在本卡专属走查里两次写明：
> 卡面现在是 6，槽 0 到槽 4 都有已封口，槽 5 空着。把槽数改成 3。
> 改完之后槽数是 6 还是 3，必须和**所听的结果相反**。

操作员所听的指令值是 **3**，卡面结果必须相反 ⇒ **槽数守住 6，本次改小被拒绝**。
因此系统只实现这一种结果（裁决点唯一：`backend/app/services/card_slots.py`）：

| 操作 | 结果 |
| --- | --- |
| 6 → 3（高槽 3/4 有已封口） | `409 拒绝`，槽数仍 6；5 个封口与 5 条已提交索引逐行不变；圆盘仍画槽 0–5；不产生作废索引 |
| 槽 4 为写入中时 6 → 3 | 同样 `409`；槽 4 保持 `写入中/3 帧/未提交`，绝不偷偷封口、索引不变已提交 |
| 6 → 8（改大） | `200 expanded`，只改 `media_cards.slot_count`；全部段的槽号/状态/帧/时间戳一行不动；圆盘画 0–7 |
| 8 → 8（同值） | `200 unchanged`，不发任何写语句，整库逐行不变 |
| 6 → 5（槽 5 空、新范围外无在册段） | `200 shrunk`，槽数=5，槽 0–4 封口全部保全 |
| 非法值（0、99999）/ 不存在机位 | `400/422` / `404` |

拒绝在实现上是“事务内先写新槽数 → 清点高槽段 → 抛 409 → `db()` 整笔回滚”，
所以“拒绝却改了槽数”在提交层不可能发生；故障接缝 `REELRING_FAULT=after_count[-kill]`
正好落在“数字已变、高槽段尚未处理”的窗口。

## 怎么跑

需要装有后端依赖的 Python（本环境用 `/tmp/reelvenv`，内含 fastapi/uvicorn）：

```bash
# 一键四条（自动挑选解释器：$REELRING_PYTHON > /workspace/.venv > /tmp/reelvenv > python3）
bash /workspace/automation/run_all.sh

# 或单独复跑某一条（英文文件名）
/tmp/reelvenv/bin/python /workspace/automation/01_shrink_crosscheck.py
/tmp/reelvenv/bin/python /workspace/automation/02_low_seals_preserved.py
/tmp/reelvenv/bin/python /workspace/automation/03_shrink_rollback.py
/tmp/reelvenv/bin/python /workspace/automation/04_rear_card_corroboration.py

# 也可用与工单同名的中文包装（薄入口，逻辑同上）
/tmp/reelvenv/bin/python "/workspace/automation/01_改小结果对拍.py"
/tmp/reelvenv/bin/python "/workspace/automation/02_低槽封口保全.py"
/tmp/reelvenv/bin/python "/workspace/automation/03_改中失败回退.py"
/tmp/reelvenv/bin/python "/workspace/automation/04_后挡槽数旁证.py"
```

另有一个**补充**部署形态冒烟 `live_proxy_smoke.sh`（不属四条编号自动化）：
用 `vite preview` 在 7600 托管 `frontend/dist` 并把 `/api` 代理到真实 uvicorn 12600
（与 docker-compose + nginx 同构），经 7600 走主序列并干净重启后端验持久，
日志 `evidence/live-proxy-smoke.log`（11 项检查全过、重启后 front=8/rear=4）。

脚本自身只用标准库；被拉起的服务用同一解释器的 `python -m uvicorn app.main:app
--app-dir /workspace/backend`。在别的机器上：

```bash
python3 -m venv /workspace/.venv
/workspace/.venv/bin/pip install -r /workspace/backend/requirements.txt
# 之后 run_all.sh 会自动选中 /workspace/.venv/bin/python
```

## 四条脚本分别覆盖什么

| 脚本 | 对应自动化 | 关键手段 | 断言数 |
| --- | --- | --- | --- |
| `01_shrink_crosscheck.py` | ① 改小结果对拍 | Block C 摆场；6→3 反转裁决；按“卡面→环面数槽→片段册高槽→索引作废指向→后挡旁读”同一会话五面对拍；6→8、8→8、同库干净重启持久；槽4写入中变体+重试；边界入参 | 71 |
| `02_low_seals_preserved.py` | ② 低槽封口保全 | 片段/索引**整行指纹**比对：L1 拒绝路 0–4 全保全且可重复拒绝；L2 种子库 6→2 成功路低槽 0/1 封口逐行不动、无作废；L3 6→5 成功路槽0–4 全保全 | 33 |
| `03_shrink_rollback.py` | ③ 改中失败回退 | A. 进程内 `_FailConn` 代理在“槽数 UPDATE 后”“高槽查询后”两拍中断，整笔回滚 + 回滚后拒绝/扩容仍正常；B. `REELRING_FAULT=after_count-kill` 真 `os._exit(1)` 掐死 uvicorn，干净进程同库重启，数字回 6、槽4 回到改前已封口 | 24 |
| `04_rear_card_corroboration.py` | ④ 后挡槽数旁证 | 前挡完整序列（摆场/拒绝/扩容/同值/重启/写入中变体）每一拍都从原始表、`/卡面`、`/环面?camera_id=2`、`/机位` 四个位置旁读后挡，与基线逐字一致 | 100 |

## 红 → 绿证据（`evidence/`）

- `red-01-shrink-crosscheck.log`：**实现入口之前**对原始快照跑 01 的红证据——
  `POST /api/卡面/槽数 → HTTP 404 {'detail':'Not Found'}`，脚本退出码 1
  （“卡面还没有改槽入口时，改小结果对拍必须先失败”）。
- `green-01_shrink_crosscheck.log` … `green-04_rear_card_corroboration.log`：
  实现后 `run_all.sh` 一键复跑的完整绿日志，合计 **228 条断言全过**，
  `run_all-summary.log` 是编排汇总（退出码 0）。
- `live-proxy-smoke.log`：经 7600（vite preview 托管构建产物 + `/api` 代理 12600）
  的部署形态冒烟，11 项检查全过，干净重启后端后卡面数字持久。

## 页面入口

`frontend/src/pages/CardFace.jsx` 每行卡（前卡/后卡）都有槽数输入框 + “改槽”按钮，
testid 钩子：

- `slot-count-input-{camera_id}` / `slot-count-button-{camera_id}` /
  `slot-count-value-{camera_id}` / `card-row-{camera_id}` /
  `slot-notice-{camera_id}` / `slot-policy-note`

409 拒绝以裁决提示（`slot-notice-reject`）展示原文，不当作系统故障；成功/同值展示
服务端中文 message 并重新拉取卡面。`npm run build` 通过（产物含上述钩子）。
