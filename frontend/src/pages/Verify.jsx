import React, { useEffect, useState } from "react";
import { api } from "../api";

const MODES = ["听档位", "听探温"];

export default function Verify() {
  const [data, setData] = useState(null);
  const [err, setErr] = useState("");
  const load = () => api("/烫核").then(setData).catch((e) => setErr(String(e.message || e)));
  useEffect(() => { load(); }, []);

  const switchMode = async (mode) => {
    setErr("");
    try {
      await api("/烫核/听法", { method: "POST", body: JSON.stringify({ mode }) });
      await load();
    } catch (e) {
      setErr(String(e.message || e));
    }
  };

  const cur = data?.当前真源;
  const writable = cur?.可写;

  return (
    <div>
      <h1>烫核</h1>
      <p className="lead">
        主芯当前“可否按全速口径写”的投影。一次只听一种：听档位只跟档名限写态，听探温只看最高温与全速阈，两边不互相翻案。
      </p>
      {err && <div className="err">{err}</div>}

      <div className="card">
        <h2>听法（真源二选一）</h2>
        <div className="row">
          {MODES.map((m) => (
            <button
              key={m}
              className={data?.听法 === m ? "primary" : ""}
              onClick={() => switchMode(m)}
            >
              {m}
            </button>
          ))}
          <button onClick={load}>刷新烫核</button>
        </div>
      </div>

      <div className="card" style={{ marginTop: 12 }}>
        <h2>当前真源结论 · {cur?.听法 ?? "-"}</h2>
        <div className={writable === undefined ? "metric" : writable ? "metric ok" : "metric bad"}>
          {cur?.结论 ?? "-"}
        </div>
        <div className="muted" style={{ marginTop: 8 }}>投影原文：{cur?.投影原文 ?? "-"}</div>
      </div>

      <div className="grid" style={{ marginTop: 12 }}>
        <div className="card">
          <h2>档位（对读）</h2>
          <div className="metric">{data?.档位 ?? "-"}</div>
        </div>
        <div className="card">
          <h2>最高℃（对读）</h2>
          <div className="metric">{data?.最高?.toFixed?.(1) ?? "-"}</div>
        </div>
        <div className="card">
          <h2>全速阈旁读℃</h2>
          <div className="metric">{data?.全速阈旁读?.toFixed?.(1) ?? "-"}</div>
        </div>
        <div className="card">
          <h2>升档阈旁读℃</h2>
          <div className="metric">{data?.升档阈旁读?.toFixed?.(1) ?? "-"}</div>
        </div>
      </div>

      <div className="card" style={{ marginTop: 12 }}>
        <h2>两听法投影对照（一次只听当前所选）</h2>
        <table>
          <thead>
            <tr><th>听法</th><th>结论</th><th>投影原文</th><th>当前听</th></tr>
          </thead>
          <tbody>
            {(data?.两听 || []).map((r) => (
              <tr key={r.kind}>
                <td>{r.kind}</td>
                <td className={r.writable ? "ok" : "bad"}>{r.conclusion}</td>
                <td>{r.projection}</td>
                <td>{r.active ? "✔" : ""}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <div className="muted" style={{ marginTop: 8 }}>
          真源格只含真源依据与结论；预算余量、冷却剩余秒、风扇强风不进真源格。
        </div>
      </div>
    </div>
  );
}
