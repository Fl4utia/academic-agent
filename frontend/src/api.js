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

export const figureUrl = (name) => `${BASE}/api/figures/${name}`;

// localStorage puede no existir o fallar (modo privado, iframes)
export const storage = {
  get(k) { try { return window.localStorage.getItem(k); } catch { return null; } },
  set(k, v) { try { window.localStorage.setItem(k, v); } catch { /* ignorar */ } },
};
