import React, { useCallback, useEffect, useState } from "react";
import { api } from "../api";

const NOTICE_KIND = {
  ok: "slot-notice-ok",
  reject: "slot-notice-reject",
  err: "slot-notice-err",
  info: "slot-notice-info",
};

export default function CardFace() {
  const [rows, setRows] = useState([]);
  const [drafts, setDrafts] = useState({});
  const [notices, setNotices] = useState({});
  const [busyId, setBusyId] = useState(null);
  const [loadErr, setLoadErr] = useState("");

  const load = useCallback(async () => {
    try {
      const data = await api("/卡面");
      setRows(data);
      setDrafts((prev) => {
        const next = { ...prev };
        for (const r of data) {
          if (next[r.camera_id] === undefined) next[r.camera_id] = String(r.slot_count);
        }
        return next;
      });
      setLoadErr("");
    } catch (e) {
      setLoadErr(e.message);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  const saveSlotCount = async (row) => {
    const cameraId = row.camera_id;
    const parsed = Number(drafts[cameraId]);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 256) {
      setNotices((m) => ({
        ...m,
        [cameraId]: { kind: "err", text: "槽数必须是 1 到 256 之间的整数。" },
      }));
      return;
    }
    setBusyId(cameraId);
    setNotices((m) => ({ ...m, [cameraId]: null }));
    try {
      const res = await api("/卡面/槽数", {
        method: "POST",
        body: JSON.stringify({ camera_id: cameraId, slot_count: parsed }),
      });
      const kind = res.action === "unchanged" ? "info" : "ok";
      setNotices((m) => ({
        ...m,
        [cameraId]: { kind, text: res.message || `槽数已更新为 ${res.slot_count}` },
      }));
      await load();
      setDrafts((d) => ({ ...d, [cameraId]: String(res.slot_count) }));
    } catch (e) {
      // 409 = 本卡唯一结果“拒绝改小”：卡面数字与段都没变，按裁决提示展示，不当作系统故障。
      const kind = e.status === 409 ? "reject" : "err";
      setNotices((m) => ({ ...m, [cameraId]: { kind, text: e.message } }));
      await load();
      setDrafts((d) => ({ ...d, [cameraId]: String(row.slot_count) }));
    } finally {
      setBusyId(null);
    }
  };

  return (
    <section className="sheet">
      <h2>卡面</h2>
      <p className="slot-policy-note" data-testid="slot-policy-note">
        卡面改槽入口就在每行：把槽数改到低于高槽号上的在册段时，本卡只贯彻一种结果——
        <b>拒绝改小</b>，槽数不动、高槽段继续封口、索引不作废（与“改成更小的数”这一听令相反）；
        改大不影响已有段；改成相同数无变化。
      </p>
      {loadErr && <p className="err" data-testid="card-load-error">{loadErr}</p>}
      <table>
        <thead>
          <tr>
            <th>卡</th><th>机位</th><th>槽数</th><th>已封口</th><th>在写</th>
            <th>空洞</th><th>录制</th><th>改槽（卡面入口）</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => {
            const notice = notices[r.camera_id];
            return (
              <tr key={r.id} data-testid={`card-row-${r.camera_id}`}>
                <td>{r.label}</td>
                <td>{r.camera_name}</td>
                <td className="mono" data-testid={`slot-count-value-${r.camera_id}`}>{r.slot_count}</td>
                <td>{r.sealed}</td>
                <td>{r.writing}</td>
                <td>{r.holes}</td>
                <td><span className={`tag tag-${r.rec_state}`}>{r.rec_state}</span></td>
                <td>
                  <div className="slot-edit">
                    <input
                      type="number"
                      min={1}
                      max={256}
                      aria-label={`${r.label}槽数`}
                      data-testid={`slot-count-input-${r.camera_id}`}
                      value={drafts[r.camera_id] ?? String(r.slot_count)}
                      disabled={busyId === r.camera_id}
                      onChange={(e) => setDrafts((d) => ({ ...d, [r.camera_id]: e.target.value }))}
                      onKeyDown={(e) => { if (e.key === "Enter" && busyId !== r.camera_id) saveSlotCount(r); }}
                    />
                    <button
                      type="button"
                      data-testid={`slot-count-button-${r.camera_id}`}
                      disabled={busyId === r.camera_id}
                      onClick={() => saveSlotCount(r)}
                    >
                      {busyId === r.camera_id ? "处理中…" : "改槽"}
                    </button>
                  </div>
                  {notice && (
                    <p
                      className={`slot-notice ${NOTICE_KIND[notice.kind] || "slot-notice-err"}`}
                      data-testid={`slot-notice-${r.camera_id}`}
                      role={notice.kind === "err" ? "alert" : "status"}
                    >
                      {notice.text}
                    </p>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </section>
  );
}
