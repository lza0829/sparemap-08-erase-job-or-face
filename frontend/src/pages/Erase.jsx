import React, { useEffect, useState } from "react";
import { api } from "../api";

export default function Erase() {
  const [rows, setRows] = useState([]);
  const [cancels, setCancels] = useState([]);
  const [pin, setPin] = useState(null);
  const [side, setSide] = useState({ face: [], spare: [], trail: [], verify: [] });
  const [err, setErr] = useState("");
  const [last, setLast] = useState(null);

  // 同屏：擦除页 + 盘面 + 备块 + 迁迹 + 核读 一次拉齐
  const loadAll = async (jobId) => {
    try {
      const [q, c, p, face, spare, trail, verify] = await Promise.all([
        api("/擦除"),
        api("/擦除/取消记"),
        api(jobId == null ? "/擦除/取消对拍" : `/擦除/取消对拍?job_id=${jobId}`),
        api("/盘面"),
        api("/备块"),
        api("/迁迹"),
        api("/核读"),
      ]);
      setRows(q);
      setCancels(c);
      setPin(p);
      setSide({ face, spare, trail, verify });
    } catch (e) {
      setErr(e.message);
    }
  };

  useEffect(() => { loadAll(); }, []);

  const run = async (jobId) => {
    setErr("");
    try {
      await api("/擦除/执行", { method: "POST", body: JSON.stringify({ job_id: jobId }) });
      setLast(null);
    } catch (e) {
      setErr(e.message);
    } finally {
      await loadAll(jobId);
    }
  };

  const cancel = async (jobId) => {
    setErr("");
    try {
      const body = await api("/擦除/取消", { method: "POST", body: JSON.stringify({ job_id: jobId }) });
      setLast(body);
    } catch (e) {
      setErr(e.message);
    } finally {
      await loadAll(jobId);
    }
  };

  const cancelable = rows.some((r) => r.state === "待擦");
  const latest = cancels[0];
  const pinFace = pin && pin.target_phys != null ? side.face.find((f) => f.phys_no === pin.target_phys) : null;
  const pinSpare = side.spare.filter((s) => s.kind === "备用");
  const pinTrail = side.trail.filter((t) => t.kind === "取消").slice(0, 3);
  const pinVerify = pin
    ? side.verify
        .filter((v) => String(v.projection).includes(`物${pin.target_phys}`) || v.ref_id === pin.target_phys)
        .slice(0, 3)
    : [];

  return (
    <section className="sheet">
      <h2>擦除 · 取消待擦（听删队）</h2>
      {err && <p className="err">取消回执：{err}</p>}
      {!cancelable && <p className="err">对拍：当前没有待擦行，取消应失败且盘面不动</p>}

      <div className="pair-grid">
        <div className="pair-cell">
          <h3>擦除队</h3>
          <table>
            <thead><tr><th>编号</th><th>物理号</th><th>状态</th><th>动作</th></tr></thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id}>
                  <td>{r.id}</td><td>{r.phys_no}</td><td>{r.state}</td>
                  <td>
                    {r.state === "待擦" && (
                      <>
                        <button onClick={() => run(r.id)}>执行</button>{" "}
                        <button className="ghost" onClick={() => cancel(r.id)}>取消</button>
                      </>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <div className="pair-cell">
          <h3>同号对拍（同一请求）</h3>
          {pin && pin.target_phys != null ? (
            <table>
              <tbody>
                <tr><th>目标物理号</th><td>物{pin.target_phys}</td></tr>
                <tr><th>队列表有无</th><td>{pin.queue_has_target ? "有（待擦）" : "无（已出队）"}</td></tr>
                <tr><th>盘面态</th><td>{pin.face_target ? `${pin.face_target.kind} · ${pin.face_target.payload || "空"}` : "块不在"}</td></tr>
                <tr><th>备块空闲</th><td>{pin.spare_free}（{pin.spare_free_marks || "无"}）</td></tr>
                <tr><th>听法裁决</th><td>{pin.face_ok ? "盘面残留可核" : "盘面已备用，禁止假取消"}</td></tr>
              </tbody>
            </table>
          ) : <p>暂无同号目标。</p>}
        </div>
      </div>

      {last && (
        <div className="card">
          <p>取消回执：{last.result} · 听{last.authority} · 物{last.phys_no}</p>
          <p>队列表：{last.queue_has ? "有" : "无"} · 盘面：{last.face_kind} · 备块空闲 {last.spare_free_pre}→{last.spare_free_post}（差{last.spare_free_delta}）</p>
        </div>
      )}

      <div className="pair-grid">
        <div className="pair-cell">
          <h3>盘面（同号）</h3>
          {pinFace ? <p>物{pinFace.phys_no} · {pinFace.kind} · {pinFace.payload || "空"} · 磨{pinFace.wear} · 软{pinFace.soft_hits} · {pinFace.lba == null ? "无映射" : `逻${pinFace.lba}`}</p> : <p>无。</p>}
        </div>
        <div className="pair-cell">
          <h3>备块空闲拓印</h3>
          <p>{pinSpare.length ? pinSpare.map((s) => `物${s.phys_no}`).join(" · ") : "无"}</p>
        </div>
        <div className="pair-cell">
          <h3>迁迹·取消事件（时间序）</h3>
          {pinTrail.length ? pinTrail.map((t) => <p key={t.id}>#{t.id} 物{t.from_phys} · {t.detail} · {t.at}</p>) : <p>无。</p>}
        </div>
        <div className="pair-cell">
          <h3>核读（同号）</h3>
          {pinVerify.length ? pinVerify.map((v) => <p key={v.id}>{v.kind}：{v.projection} · {v.at}</p>) : <p>尚无同号投影（点核读刷新）。</p>}
        </div>
      </div>

      <h3>取消记（对拍三格：取消前行态 / 取消后队列表 / 取消后盘面态）</h3>
      <table>
        <thead>
          <tr>
            <th>编号</th><th>种类</th><th>物号</th><th>听法</th>
            <th>取消前行态</th><th>取消后队列表</th><th>取消后盘面</th>
            <th>备块空闲差</th><th>同号对拍</th><th>回执</th>
          </tr>
        </thead>
        <tbody>
          {cancels.map((r) => (
            <tr key={r.id}>
              <td>{r.id}</td><td>{r.kind}</td><td>{r.phys_no}</td><td>{r.authority}</td>
              <td>{r.row_state_pre}</td>
              <td>{r.queue_post_has ? "有" : "无"}</td>
              <td>{r.block_kind_post}</td>
              <td>{r.spare_free_delta}</td>
              <td>{r.same_side}</td>
              <td>{r.receipt}</td>
            </tr>
          ))}
        </tbody>
      </table>

      {latest && (
        <p className="hint">
          最近一笔：取消前 {latest.block_kind_pre}·{latest.block_payload_pre || "空"}（磨{latest.block_wear_pre}）→
          取消后 {latest.block_kind_post}·{latest.block_payload_post || "空"}（磨{latest.block_wear_post}）·
          {latest.mis_target_check} · {latest.note}
        </p>
      )}
    </section>
  );
}
