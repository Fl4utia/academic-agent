import { useEffect, useRef, useState } from "react";
import { askStream, conversation, figureUrl, sendFeedback, storage } from "../api.js";

const SUGGESTIONS = [
  "¿Qué dispositivos multimodales se utilizaron?",
  "¿Cuántos participantes hubo y cuál fue su edad promedio?",
  "¿Cómo se sincronizaron los datos de los dispositivos?",
  "¿Qué muestra la Figura 2?",
];

const NOT_FOUND = "[NO_ENCONTRADO]";

// Render mínimo de Markdown: **negritas**, listas, encabezados y citas [p. N]
function inline(text, keyBase) {
  const parts = text.split(/(\*\*[^*]+\*\*|\[p\.\s*\d+[^\]]*\])/g);
  return parts.map((p, i) => {
    if (/^\*\*.+\*\*$/.test(p)) return <strong key={keyBase + i}>{p.slice(2, -2)}</strong>;
    if (/^\[p\./.test(p)) return <span key={keyBase + i} className="cite">{p}</span>;
    return p;
  });
}

function Markdown({ text }) {
  const lines = text.replace(NOT_FOUND, "").split("\n");
  const out = [];
  let list = [];
  const flush = () => {
    if (list.length) out.push(<ul key={"ul" + out.length}>{list}</ul>);
    list = [];
  };
  lines.forEach((line, i) => {
    const t = line.trim();
    if (/^[-*•]\s+/.test(t) || /^\d+[.)]\s+/.test(t)) {
      list.push(<li key={i}>{inline(t.replace(/^([-*•]|\d+[.)])\s+/, ""), i + "-")}</li>);
    } else {
      flush();
      if (!t) return;
      if (/^#{1,4}\s/.test(t)) out.push(<h4 key={i}>{inline(t.replace(/^#+\s/, ""), i + "-")}</h4>);
      else out.push(<p key={i}>{inline(t, i + "-")}</p>);
    }
  });
  flush();
  return <div className="md">{out}</div>;
}

function Sources({ sources }) {
  const [open, setOpen] = useState(false);
  if (!sources?.length) return null;
  return (
    <div className="sources">
      <button className="link" onClick={() => setOpen(!open)}>
        {open ? "▾" : "▸"} {sources.length} fragmentos del paper
      </button>
      {open && (
        <div className="source-list">
          {sources.map((s) => (
            <div key={s.chunk_id} className="source">
              <div className="source-head">
                <span className={`tag tag-${s.type}`}>{s.type}</span>
                <span>{s.pages?.length > 1 ? `pp. ${s.pages[0]}–${s.pages[s.pages.length - 1]}` : `p. ${s.page ?? "?"}`}</span>
                {s.headings && <span className="muted">· {s.headings}</span>}
                {s.score != null && <span className="muted right">score {s.score}</span>}
              </div>
              {s.image_path && <img src={figureUrl(s.image_path)} alt={s.caption || "figura"} />}
              <div className="source-text">{s.text}</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function Feedback({ id }) {
  const [value, setValue] = useState(null);
  const send = (v) => sendFeedback(id, v).then(() => setValue(v)).catch(() => {});
  return (
    <span className="feedback">
      <button className={value === 1 ? "on" : ""} onClick={() => send(1)} title="Buena respuesta">👍</button>
      <button className={value === -1 ? "on" : ""} onClick={() => send(-1)} title="Mala respuesta">👎</button>
    </span>
  );
}

function Status({ msg }) {
  if (msg.content) return null;
  const last = msg.searches?.[msg.searches.length - 1];
  return (
    <div className="status">
      <span className="spinner" />
      {last ? <>Buscando en el paper: <i>“{last}”</i></> : msg.sources?.length ? "Redactando respuesta…" : "Pensando…"}
    </div>
  );
}

export default function Chat() {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [sessionId, setSessionId] = useState(() => storage.get("sessionId"));
  const endRef = useRef(null);
  const abortRef = useRef(null);

  // Al recargar la página se recupera la conversación desde PostgreSQL
  useEffect(() => {
    if (!sessionId) return;
    conversation(sessionId)
      .then((rows) => setMessages(rows.map((r) => ({
        role: r.role, content: r.content,
        data: r.role === "assistant" ? {
          id: r.run_id, cached: r.cache_hit, answerable: r.answerable, cited_pages: r.cited_pages,
          latency_ms: r.latency_ms, usage: { input_tokens: r.input_tokens, output_tokens: r.output_tokens },
        } : undefined,
      }))))
      .catch(() => {});
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  useEffect(() => endRef.current?.scrollIntoView({ behavior: "smooth" }), [messages, loading]);

  // Actualiza el último mensaje (el del asistente que se está generando)
  const patchLast = (fn) => setMessages((m) => [...m.slice(0, -1), fn(m[m.length - 1])]);

  async function submit(question) {
    const q = (question ?? input).trim();
    if (!q || loading) return;
    setInput("");
    setMessages((m) => [...m, { role: "user", content: q },
                        { role: "assistant", content: "", streaming: true, searches: [], sources: [] }]);
    setLoading(true);
    const ctrl = new AbortController();
    abortRef.current = ctrl;
    try {
      await askStream(q, sessionId, {
        meta: (d) => { setSessionId(d.session_id); storage.set("sessionId", d.session_id); },
        search: (d) => patchLast((m) => ({ ...m, searches: [...(m.searches || []), d.query] })),
        sources: (d) => patchLast((m) => ({ ...m, sources: d.sources })),
        token: (d) => patchLast((m) => ({ ...m, content: m.content + d.text })),
        reset: () => patchLast((m) => ({ ...m, content: "" })),
        done: (d) => patchLast((m) => ({ ...m, content: d.answer, streaming: false, data: d, sources: d.sources })),
        error: (d) => patchLast(() => ({ role: "error", content: `Error: ${d.detail}` })),
      }, ctrl.signal);
    } catch (e) {
      if (e.name !== "AbortError") patchLast(() => ({ role: "error", content: `Error: ${e.message}` }));
      else patchLast((m) => ({ ...m, streaming: false, content: m.content || "(cancelado)" }));
    } finally {
      setLoading(false);
      abortRef.current = null;
    }
  }

  function newChat() {
    abortRef.current?.abort();
    setMessages([]);
    setSessionId(null);
    storage.set("sessionId", "");
  }

  return (
    <main className="chat">
      {messages.length === 0 && (
        <section className="hero">
          <h1>Pregúntale al paper</h1>
          <p>
            <b>NPFC-Test</b>: un dataset multimodal (EEG, señales fisiológicas y codificación facial)
            de una evaluación digital interactiva. Las respuestas salen solo del artículo y citan la página.
          </p>
          <div className="chips">
            {SUGGESTIONS.map((s) => (
              <button key={s} className="chip" onClick={() => submit(s)}>{s}</button>
            ))}
          </div>
        </section>
      )}

      <section className="messages">
        {messages.map((m, i) => (
          <div key={i} className={`msg msg-${m.role}${m.streaming ? " is-streaming" : ""}`}>
            {m.role === "assistant" ? (
              <>
                {m.streaming && <Status msg={m} />}
                {m.content && <Markdown text={m.content} />}
                {m.streaming && m.content && <span className="caret" />}
              </>
            ) : <p>{m.content}</p>}
            {m.role === "assistant" && !m.data && m.sources?.length > 0 && <Sources sources={m.sources} />}
            {m.data && (
              <>
                <Sources sources={m.data.sources} />
                <div className="meta">
                  {m.data.answerable === false && <span className="tag tag-warn">fuera del artículo</span>}
                  {m.data.cached && <span className="tag tag-cache">caché Redis</span>}
                  {m.data.cited_pages?.length > 0 && <span>📄 p. {m.data.cited_pages.join(", ")}</span>}
                  {m.data.latency_ms != null && <span>⏱ {(m.data.latency_ms / 1000).toFixed(1)} s</span>}
                  {m.data.timings?.ttft_ms != null && <span title="tiempo al primer token">⚡ {(m.data.timings.ttft_ms / 1000).toFixed(1)} s</span>}
                  {m.data.usage && <span>↓ {m.data.usage.input_tokens} in · ↑ {m.data.usage.output_tokens} out</span>}
                  {m.data.searches?.length > 0 && <span title={m.data.searches.join(" · ")}>🔎 {m.data.searches.length}</span>}
                  {m.data.id && <Feedback id={m.data.id} />}
                </div>
              </>
            )}
          </div>
        ))}
        <div ref={endRef} />
      </section>

      <form className="composer" onSubmit={(e) => { e.preventDefault(); submit(); }}>
        {messages.length > 0 && (
          <button type="button" className="ghost" onClick={newChat} title="Nueva conversación">＋</button>
        )}
        <textarea
          value={input}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => { if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); submit(); } }}
          placeholder="Escribe tu pregunta sobre el artículo…"
          rows={1}
        />
        {loading
          ? <button type="button" className="stop" onClick={() => abortRef.current?.abort()}>Detener</button>
          : <button type="submit" disabled={!input.trim()}>Enviar</button>}
      </form>
    </main>
  );
}
