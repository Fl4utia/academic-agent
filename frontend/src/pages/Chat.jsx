import { useEffect, useRef, useState } from "react";
import { ask, figureUrl, sendFeedback } from "../api.js";

const SUGGESTIONS = [
  "¿Cuál es el objetivo principal del survey?",
  "¿Qué taxonomía proponen los autores?",
  "¿Qué retos abiertos mencionan?",
  "Resume la Figura 1",
];

// Render mínimo de Markdown: **negritas**, listas, encabezados y citas [p. N]
function inline(text, keyBase) {
  const parts = text.split(/(\*\*[^*]+\*\*|\[p\.\s*\d+(?:[-–,]\s*\d+)*\])/g);
  return parts.map((p, i) => {
    if (/^\*\*.+\*\*$/.test(p)) return <strong key={keyBase + i}>{p.slice(2, -2)}</strong>;
    if (/^\[p\./.test(p)) return <span key={keyBase + i} className="cite">{p}</span>;
    return p;
  });
}

function Markdown({ text }) {
  const lines = text.split("\n");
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
                <span>p. {s.page ?? "?"}</span>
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

export default function Chat() {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState("");
  const [loading, setLoading] = useState(false);
  const [sessionId, setSessionId] = useState(null);
  const endRef = useRef(null);

  useEffect(() => endRef.current?.scrollIntoView({ behavior: "smooth" }), [messages, loading]);

  async function submit(question) {
    const q = (question ?? input).trim();
    if (!q || loading) return;
    setInput("");
    setMessages((m) => [...m, { role: "user", content: q }]);
    setLoading(true);
    try {
      const r = await ask(q, sessionId);
      setSessionId(r.session_id);
      setMessages((m) => [...m, { role: "assistant", content: r.answer, data: r }]);
    } catch (e) {
      setMessages((m) => [...m, { role: "error", content: `Error: ${e.message}` }]);
    } finally {
      setLoading(false);
    }
  }

  function newChat() {
    setMessages([]);
    setSessionId(null);
  }

  return (
    <main className="chat">
      {messages.length === 0 && (
        <section className="hero">
          <h1>Pregúntale al paper</h1>
          <p>Respuestas basadas únicamente en el artículo indexado, con citas de página.</p>
          <div className="chips">
            {SUGGESTIONS.map((s) => (
              <button key={s} className="chip" onClick={() => submit(s)}>{s}</button>
            ))}
          </div>
        </section>
      )}

      <section className="messages">
        {messages.map((m, i) => (
          <div key={i} className={`msg msg-${m.role}`}>
            {m.role === "assistant" ? <Markdown text={m.content} /> : <p>{m.content}</p>}
            {m.data && (
              <>
                <Sources sources={m.data.sources} />
                <div className="meta">
                  {m.data.cached && <span className="tag tag-cache">caché Redis</span>}
                  <span>⏱ {(m.data.latency_ms / 1000).toFixed(2)} s</span>
                  <span>↓ {m.data.usage.input_tokens} in</span>
                  <span>↑ {m.data.usage.output_tokens} out</span>
                  <span>🔎 {m.data.usage.tool_calls} búsquedas</span>
                  <Feedback id={m.data.id} />
                </div>
              </>
            )}
          </div>
        ))}
        {loading && <div className="msg msg-assistant typing"><span /><span /><span /></div>}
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
        <button type="submit" disabled={loading || !input.trim()}>Enviar</button>
      </form>
    </main>
  );
}
