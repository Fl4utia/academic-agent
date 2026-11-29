const BASE = import.meta.env.VITE_API_URL || "";
const COMMON = { "Content-Type": "application/json", "ngrok-skip-browser-warning": "1" };

async function handle(res) {
  if (!res.ok) {
    let detail = res.statusText;
    try { detail = (await res.json()).detail || detail; } catch { /* sin cuerpo JSON */ }
    const err = new Error(detail);
    err.status = res.status;
    throw err;
  }
  return res.json();
}

export function ask(question, sessionId) {
  return fetch(`${BASE}/api/chat`, {
    method: "POST",
    headers: COMMON,
    body: JSON.stringify({ question, session_id: sessionId }),
  }).then(handle);
}

/**
 * Pregunta con streaming (SSE sobre fetch). `on` recibe callbacks por evento:
 * meta, search, sources, token, reset, done, error.
 */
export async function askStream(question, sessionId, on, signal) {
  const res = await fetch(`${BASE}/api/chat/stream`, {
    method: "POST",
    headers: COMMON,
    body: JSON.stringify({ question, session_id: sessionId }),
    signal,
  });
  if (!res.ok || !res.body) await handle(res);
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buf += decoder.decode(value, { stream: true });
    let idx;
    while ((idx = buf.indexOf("\n\n")) >= 0) {
      const raw = buf.slice(0, idx);
      buf = buf.slice(idx + 2);
      const ev = /^event: (.*)$/m.exec(raw)?.[1];
      const data = /^data: (.*)$/m.exec(raw)?.[1];
      if (ev && data && on[ev]) on[ev](JSON.parse(data));
    }
  }
}

export function conversation(sessionId) {
  return fetch(`${BASE}/api/conversations/${sessionId}/messages`, { headers: COMMON }).then(handle);
}

export function sendFeedback(id, value) {
  return fetch(`${BASE}/api/interactions/${id}/feedback`, {
    method: "POST",
    headers: COMMON,
    body: JSON.stringify({ value }),
  }).then(handle);
}

export function health() {
  return fetch(`${BASE}/api/health`, { headers: COMMON }).then(handle);
}

export function adminGet(path, token) {
  return fetch(`${BASE}/api/admin${path}`, {
    headers: { ...COMMON, "X-Admin-Token": token },
  }).then(handle);
}

export function adminPost(path, token, body) {
  return fetch(`${BASE}/api/admin${path}`, {
    method: "POST",
    headers: { ...COMMON, "X-Admin-Token": token },
    body: body ? JSON.stringify(body) : undefined,
  }).then(handle);
}

export const figureUrl = (name) => `${BASE}/api/figures/${name}`;

// localStorage puede no existir o fallar (modo privado, iframes)
export const storage = {
  get(k) { try { return window.localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { window.localStorage.setItem(k, v); } catch { /* ignorar */ } },
};
