import { Fragment, useCallback, useEffect, useState } from "react";
import { adminGet, adminPost, health, storage } from "../api.js";

const fmt = (n) => (n == null ? "—" : Number(n).toLocaleString("es-MX"));
const sec = (ms) => `${((Number(ms) || 0) / 1000).toFixed(2)} s`;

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
function BarChart({ data, field, label, xKey = "day", xFmt = (v) => String(v).slice(5), valueFmt = fmt }) {
  if (!data?.length) return <figure className="chart"><figcaption>{label}</figcaption><div className="empty">Sin datos todavía</div></figure>;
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
            <g key={d[xKey]}>
              <rect x={pad + i * bw + 3} y={h - bh} width={Math.max(bw - 6, 2)} height={bh} rx="3" className="bar">
                <title>{`${d[xKey]}: ${valueFmt(v)}`}</title>
              </rect>
              {data.length <= 31 && (
                <text x={pad + i * bw + bw / 2} y={h + 14} textAnchor="middle" className="axis">{xFmt(d[xKey])}</text>
              )}
            </g>
          );
        })}
      </svg>
    </figure>
  );
}

// Barra apilada: en qué se va el tiempo de una respuesta
function StageBar({ s }) {
  const stages = [
    ["Embedding (vLLM)", s.avg_embed_ms, "st-embed"],
    ["OpenSearch", s.avg_search_ms, "st-search"],
    ["Rerank (vLLM)", s.avg_rerank_ms, "st-rerank"],
    ["LLM (Ollama)", s.avg_llm_ms, "st-llm"],
  ];
  const total = stages.reduce((a, [, v]) => a + (Number(v) || 0), 0);
  if (!total) return <div className="empty">Sin datos todavía</div>;
  return (
    <figure className="chart">
      <figcaption>Latencia promedio por etapa (respuestas sin caché) · total {sec(total)}</figcaption>
      <div className="stagebar">
        {stages.map(([name, v, cls]) => (
          <div key={name} className={cls} style={{ flexGrow: Number(v) || 0 }} title={`${name}: ${fmt(v)} ms`} />
        ))}
      </div>
      <div className="legend">
        {stages.map(([name, v, cls]) => (
          <span key={name}><i className={cls} /> {name} <b>{fmt(v)} ms</b> ({total ? Math.round((100 * v) / total) : 0}%)</span>
        ))}
      </div>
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
  const [days, setDays] = useState(0);
  const [model, setModel] = useState("");
  const [kind, setKind] = useState("");
  const [page, setPage] = useState(0);
  const [expanded, setExpanded] = useState(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);
  const LIMIT = 20;

  const load = useCallback(async () => {
    if (!token) return;
    setLoading(true);
    try {
      const f = new URLSearchParams({ days: String(days) });
      if (model) f.set("model", model);
      const qi = new URLSearchParams(f);
      qi.set("limit", LIMIT); qi.set("offset", page * LIMIT);
      if (q) qi.set("q", q);
      if (kind === "cache") qi.set("cache_hit", "true");
      if (kind === "errors") qi.set("errors", "true");
      if (kind === "unanswerable") qi.set("answerable", "false");
      const [s, r, d] = await Promise.all([
        adminGet(`/stats?${f}`, token), adminGet(`/interactions?${qi}`, token), adminGet("/documents", token),
      ]);
      setStats(s); setRows(r); setDocs(d); setError("");
    } catch (e) {
      setError(e.status === 401 ? "Token inválido" : e.message);
      if (e.status === 401) { setToken(""); storage.set("adminToken", ""); }
    } finally {
      setLoading(false);
    }
    health().then(setHc).catch(() => setHc(null));
  }, [token, page, q, days, model, kind]);

  useEffect(() => { load(); const t = setInterval(load, 15000); return () => clearInterval(t); }, [load]);

  if (!token) {
    return (
      <main className="admin login">
        <form onSubmit={(e) => { e.preventDefault(); storage.set("adminToken", draft); setToken(draft); }}>
          <h2>Panel de administración</h2>
          <p className="muted">Acceso protegido: escribe el <code>ADMIN_TOKEN</code> del archivo .env</p>
          <input type="password" placeholder="ADMIN_TOKEN" value={draft} onChange={(e) => setDraft(e.target.value)} />
          <button type="submit">Entrar</button>
          {error && <p className="error">{error}</p>}
        </form>
      </main>
    );
  }

  const s = stats?.summary || {};
  const rd = stats?.redis || {};
  const ansRate = rd.answer_hit + rd.answer_miss ? Math.round((100 * rd.answer_hit) / (rd.answer_hit + rd.answer_miss)) : 0;
  const embRate = rd.emb_hit + rd.emb_miss ? Math.round((100 * rd.emb_hit) / (rd.emb_hit + rd.emb_miss)) : 0;
  const reset = (fn) => (e) => { fn(e.target.value); setPage(0); };

  return (
    <main className="admin">
      <div className="admin-head">
        <h2>Estadísticas de conversaciones {loading && <span className="spinner" />}</h2>
        <div className="muted">
          LLM: <b>{stats?.model}</b> · Embeddings: <b>{stats?.embed_model}</b> · Recuperación: <b>{stats?.retrieval_mode}</b>
          {" "}· Rerank: {stats?.rerank_enabled ? "sí" : "no"} · Índice: {fmt(stats?.index?.chunks)} chunks
        </div>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="filters">
        <label>Periodo
          <select value={days} onChange={reset((v) => setDays(Number(v)))}>
            <option value={0}>Todo</option><option value={1}>Últimas 24 h</option>
            <option value={7}>7 días</option><option value={30}>30 días</option>
          </select>
        </label>
        <label>Modelo
          <select value={model} onChange={reset(setModel)}>
            <option value="">Todos</option>
            {(stats?.models || []).map((m) => <option key={m} value={m}>{m}</option>)}
          </select>
        </label>
        {hc && (
          <div className="health">
            {Object.entries(hc.checks).map(([k, v]) => (
              <span key={k} className={`pill ${v === "ok" ? "ok" : "bad"}`} title={v}>{k}</span>
            ))}
          </div>
        )}
      </div>

      <section className="kpis">
        <Kpi label="Preguntas" value={fmt(s.total_interactions)} sub={`${fmt(s.sessions)} conversaciones`} />
        <Kpi label="Tiempo promedio" value={sec(s.avg_latency_ms)}
             sub={`sin caché ${sec(s.avg_latency_llm_ms)} · p95 ${sec(s.p95_latency_ms)}`} />
        <Kpi label="Primer token (streaming)" value={sec(s.avg_ttft_ms)} sub="tiempo hasta ver texto" />
        <Kpi label="Tokens de entrada" value={fmt(s.input_tokens)} sub={`prom. ${fmt(s.avg_input_tokens)} / pregunta`} />
        <Kpi label="Tokens de salida" value={fmt(s.output_tokens)} sub={`prom. ${fmt(s.avg_output_tokens)} / pregunta`} />
        <Kpi label="Respuestas desde Redis" value={`${s.cache_hit_rate ?? 0}%`}
             sub={`con caché ${sec(s.avg_latency_cache_ms)} vs ${sec(s.avg_latency_llm_ms)}`} />
        <Kpi label="Caché de embeddings" value={`${embRate}%`} sub={`${fmt(rd.emb_hit)} hits · ${fmt(rd.keys)} claves · ${rd.used_memory_human ?? ""}`} />
        <Kpi label="Búsquedas / pregunta" value={s.avg_tool_calls ?? 0} sub={`recuperación ${fmt(s.avg_retrieval_ms)} ms`} />
        <Kpi label="Fuera del artículo" value={fmt(s.unanswerable)} sub="el agente se negó a inventar" />
        <Kpi label="Feedback" value={`👍 ${fmt(s.thumbs_up)}  👎 ${fmt(s.thumbs_down)}`} sub={`${fmt(s.errors)} errores · caché resp. ${ansRate}%`} />
      </section>

      <section className="charts">
        <StageBar s={s} />
        <BarChart data={stats?.pages} field="n" xKey="page" xFmt={(p) => p} label="Páginas del paper más usadas como fuente" />
        <BarChart data={stats?.daily} field="interactions" label="Preguntas por día (30 días)" />
        <BarChart data={stats?.daily} field="avg_latency_ms" label="Latencia promedio por día" valueFmt={sec} />
        <BarChart data={stats?.daily} field="input_tokens" label="Tokens de entrada por día" />
        <BarChart data={stats?.daily} field="output_tokens" label="Tokens de salida por día" />
      </section>

      <section className="panel">
        <h3>Uso por modelo</h3>
        <table>
          <thead><tr><th>Modelo</th><th>Preguntas</th><th>Latencia media (sin caché)</th><th>Tokens in</th><th>Tokens out</th><th>Errores</th></tr></thead>
          <tbody>
            {(stats?.by_model || []).map((m) => (
              <tr key={m.model}><td>{m.model}</td><td>{fmt(m.interactions)}</td><td>{sec(m.avg_latency_ms)}</td>
                <td>{fmt(m.input_tokens)}</td><td>{fmt(m.output_tokens)}</td><td>{fmt(m.errors)}</td></tr>
            ))}
          </tbody>
        </table>
      </section>

      <section className="panel">
        <div className="panel-head">
          <h3>Interacciones ({fmt(rows.total)})</h3>
          <div className="filters">
            <select value={kind} onChange={reset(setKind)}>
              <option value="">Todas</option><option value="cache">Solo caché</option>
              <option value="unanswerable">Fuera del artículo</option><option value="errors">Con error</option>
            </select>
            <input placeholder="Buscar en preguntas/respuestas…" value={q} onChange={reset(setQ)} />
            <button className="ghost" onClick={() => adminPost("/cache/clear", token).then(load)}>Vaciar caché</button>
          </div>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Fecha</th><th>Pregunta</th><th>Respuesta</th><th>In</th><th>Out</th>
                <th>Tiempo</th><th>1.er token</th><th>Búsq.</th><th>Caché</th><th>FB</th>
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
                    <td>{sec(r.latency_ms)}</td>
                    <td>{r.ttft_ms != null ? sec(r.ttft_ms) : "—"}</td>
                    <td>{r.tool_calls}</td>
                    <td>{r.cache_hit ? "✓" : ""}</td>
                    <td>{r.feedback === 1 ? "👍" : r.feedback === -1 ? "👎" : ""}</td>
                  </tr>
                  {expanded === r.id && (
                    <tr className="detail">
                      <td colSpan={10}>
                        <p><b>Pregunta:</b> {r.question}</p>
                        <p className="pre"><b>Respuesta:</b> {r.answer || r.error}</p>
                        <p className="muted">
                          Conversación {r.session_id} · modelo {r.model} · {r.llm_requests} llamadas al LLM ·
                          embedding {r.embed_ms} ms · OpenSearch {r.search_ms} ms · rerank {r.rerank_ms} ms · LLM {r.llm_ms} ms
                          {r.answerable === false && " · fuera del artículo"}
                        </p>
                        <p><b>Búsquedas del agente:</b> {(r.searches || []).map((x) => `“${x}”`).join(", ") || "—"}</p>
                        <p><b>Fuentes:</b> {(r.sources || []).map((x) => `p.${x.page} (${x.type})`).join(", ") || "—"}
                          {r.cited_pages?.length > 0 && <> · <b>citadas:</b> p. {r.cited_pages.join(", ")}</>}</p>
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
