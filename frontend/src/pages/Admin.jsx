import { Fragment, useCallback, useEffect, useState } from "react";
import { adminGet, health, storage } from "../api.js";

const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("es-MX"));

function Kpi({ label, value, sub }) {
  return (
    <div className="kpi">
      <div className="kpi-label">{label}</div>
      <div className="kpi-value">{value}</div>
      {sub && <div className="kpi-sub">{sub}</div>}
    </div>
  );
}

// Barras SVG simples (sin librerías)
function BarChart({ data, field, label }) {
  if (!data?.length) return <div className="empty">Sin datos todavía</div>;
  const max = Math.max(...data.map((d) => Number(d[field]) || 0), 1);
  const w = 640, h = 160, pad = 24, bw = (w - pad * 2) / data.length;
  return (
    <figure className="chart">
      <figcaption>{label}</figcaption>
      <svg viewBox={`0 0 ${w} ${h + 20}`} role="img" aria-label={label}>
        {data.map((d, i) => {
          const v = Number(d[field]) || 0;
          const bh = (v / max) * (h - pad);
          return (
            <g key={d.day}>
              <rect x={pad + i * bw + 3} y={h - bh} width={Math.max(bw - 6, 2)} height={bh} rx="3" className="bar">
                <title>{`${d.day}: ${fmt(v)}`}</title>
              </rect>
              {data.length <= 14 && (
                <text x={pad + i * bw + bw / 2} y={h + 14} textAnchor="middle" className="axis">
                  {d.day.slice(5)}
                </text>
              )}
            </g>
          );
        })}
      </svg>
    </figure>
  );
}

export default function Admin() {
  const [token, setToken] = useState(storage.get("adminToken") || "");
  const [draft, setDraft] = useState("");
  const [stats, setStats] = useState(null);
  const [rows, setRows] = useState({ total: 0, items: [] });
  const [docs, setDocs] = useState([]);
  const [hc, setHc] = useState(null);
  const [q, setQ] = useState("");
  const [page, setPage] = useState(0);
  const [expanded, setExpanded] = useState(null);
  const [error, setError] = useState("");
  const LIMIT = 20;

  const load = useCallback(async () => {
    if (!token) return;
    try {
      const qs = `?limit=${LIMIT}&offset=${page * LIMIT}${q ? `&q=${encodeURIComponent(q)}` : ""}`;
      const [s, r, d] = await Promise.all([
        adminGet("/stats", token), adminGet(`/interactions${qs}`, token), adminGet("/documents", token),
      ]);
      setStats(s); setRows(r); setDocs(d); setError("");
    } catch (e) {
      setError(e.status === 401 ? "Token inválido" : e.message);
      if (e.status === 401) { setToken(""); storage.set("adminToken", ""); }
    }
    health().then(setHc).catch(() => setHc(null));
  }, [token, page, q]);

  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);

  if (!token) {
    return (
      <main className="admin login">
        <form onSubmit={(e) => { e.preventDefault(); storage.set("adminToken", draft); setToken(draft); }}>
          <h2>Panel de administración</h2>
          <input type="password" placeholder="ADMIN_TOKEN" value={draft} onChange={(e) => setDraft(e.target.value)} />
          <button type="submit">Entrar</button>
          {error && <p className="error">{error}</p>}
        </form>
      </main>
    );
  }

  const s = stats?.summary || {};
  return (
    <main className="admin">
      <div className="admin-head">
        <h2>Estadísticas de conversaciones</h2>
        <div className="muted">
          LLM: <b>{stats?.model}</b> · Embeddings: <b>{stats?.embed_model}</b> · Rerank: {stats?.rerank_enabled ? "sí" : "no"}
          · Índice: {fmt(stats?.index?.chunks)} chunks
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      {hc && (
        <div className="health">
          {Object.entries(hc.checks).map(([k, v]) => (
            <span key={k} className={`pill ${v === "ok" ? "ok" : "bad"}`}>{k}</span>
          ))}
        </div>
      )}

      <section className="kpis">
        <Kpi label="Preguntas" value={fmt(s.total_interactions)} sub={`${fmt(s.sessions)} sesiones`} />
        <Kpi label="Tiempo promedio" value={`${(s.avg_latency_ms / 1000 || 0).toFixed(2)} s`}
             sub={`LLM ${(s.avg_latency_llm_ms / 1000 || 0).toFixed(2)} s · p95 ${(s.p95_latency_ms / 1000 || 0).toFixed(2)} s`} />
        <Kpi label="Tokens de entrada" value={fmt(s.input_tokens)} sub={`prom. ${fmt(s.avg_input_tokens)} / pregunta`} />
        <Kpi label="Tokens de salida" value={fmt(s.output_tokens)} sub={`prom. ${fmt(s.avg_output_tokens)} / pregunta`} />
        <Kpi label="Cache hit (Redis)" value={`${s.cache_hit_rate ?? 0}%`} sub={`${stats?.redis?.keys ?? 0} claves · ${stats?.redis?.used_memory_human ?? ""}`} />
        <Kpi label="Recuperación" value={`${fmt(s.avg_retrieval_ms)} ms`} sub={`${s.avg_tool_calls ?? 0} búsquedas / pregunta`} />
        <Kpi label="Feedback" value={`👍 ${fmt(s.thumbs_up)}  👎 ${fmt(s.thumbs_down)}`} sub={`${fmt(s.errors)} errores`} />
      </section>

      <section className="charts">
        <BarChart data={stats?.daily} field="interactions" label="Preguntas por día (14 días)" />
        <BarChart data={stats?.daily} field="avg_latency_ms" label="Latencia promedio por día (ms)" />
      </section>

      <section className="panel">
        <div className="panel-head">
          <h3>Interacciones ({fmt(rows.total)})</h3>
          <input placeholder="Buscar en preguntas/respuestas…" value={q}
                 onChange={(e) => { setQ(e.target.value); setPage(0); }} />
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Fecha</th><th>Pregunta</th><th>Respuesta</th><th>In</th><th>Out</th>
                <th>Tiempo</th><th>Búsq.</th><th>Caché</th><th>FB</th>
              </tr>
            </thead>
            <tbody>
              {rows.items.map((r) => (
                <Fragment key={r.id}>
                  <tr className={r.error ? "row-error" : ""} onClick={() => setExpanded(expanded === r.id ? null : r.id)}>
                    <td className="nowrap">{new Date(r.created_at).toLocaleString("es-MX")}</td>
                    <td className="clip">{r.question}</td>
                    <td className="clip">{r.error ? `⚠ ${r.error}` : r.answer}</td>
                    <td>{fmt(r.input_tokens)}</td>
                    <td>{fmt(r.output_tokens)}</td>
                    <td>{(r.latency_ms / 1000).toFixed(2)}s</td>
                    <td>{r.tool_calls}</td>
                    <td>{r.cache_hit ? "✓" : ""}</td>
                    <td>{r.feedback === 1 ? "👍" : r.feedback === -1 ? "👎" : ""}</td>
                  </tr>
                  {expanded === r.id && (
                    <tr className="detail">
                      <td colSpan={9}>
                        <p><b>Pregunta:</b> {r.question}</p>
                        <p className="pre"><b>Respuesta:</b> {r.answer}</p>
                        <p className="muted">Sesión {r.session_id} · {r.llm_requests} llamadas al LLM · recuperación {r.retrieval_ms} ms</p>
                        <p><b>Fuentes:</b> {(r.sources || []).map((x) => `p.${x.page} (${x.type})`).join(", ") || "—"}</p>
                      </td>
                    </tr>
                  )}
                </Fragment>
              ))}
            </tbody>
          </table>
        </div>
        <div className="pager">
          <button disabled={page === 0} onClick={() => setPage(page - 1)}>← Anterior</button>
          <span>Página {page + 1} de {Math.max(1, Math.ceil(rows.total / LIMIT))}</span>
          <button disabled={(page + 1) * LIMIT >= rows.total} onClick={() => setPage(page + 1)}>Siguiente →</button>
        </div>
      </section>

      <section className="panel">
        <h3>Documentos indexados</h3>
        <table>
          <thead><tr><th>Archivo</th><th>Páginas</th><th>Chunks</th><th>Figuras</th><th>Tablas</th><th>Ingestado</th></tr></thead>
          <tbody>
            {docs.map((d) => (
              <tr key={d.id}>
                <td>{d.filename}</td><td>{d.pages}</td><td>{d.chunks}</td><td>{d.figures}</td><td>{d.tables}</td>
                <td>{new Date(d.ingested_at).toLocaleString("es-MX")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>

      <button className="ghost logout" onClick={() => { storage.set("adminToken", ""); setToken(""); }}>Cerrar sesión</button>
    </main>
  );
}
