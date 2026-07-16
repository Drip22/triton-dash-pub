const json = async (r) => {
  if (!r.ok) {
    // Error bodies may be JSON ({detail}) or plain text (e.g. "Internal Server
    // Error"). Try JSON first, fall back to text, so the toast is always readable.
    let detail = r.statusText
    try {
      const b = await r.clone().json()
      detail = b.detail || detail
    } catch {
      try { detail = (await r.text()) || detail } catch { /* keep statusText */ }
    }
    throw new Error(detail)
  }
  return r.json()
}

export const apiGet = (path) => fetch(`/api${path}`).then(json)
export const apiPost = (path, body) =>
  fetch(`/api${path}`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: body ? JSON.stringify(body) : undefined,
  }).then(json)
export const apiPatch = (path, body) =>
  fetch(`/api${path}`, {
    method: 'PATCH',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then(json)
export const apiPut = (path, body) =>
  fetch(`/api${path}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  }).then(json)
export const apiDelete = (path) =>
  fetch(`/api${path}`, { method: 'DELETE' }).then(json)

export const fmtMoney = (n) =>
  n == null ? '—' : n.toLocaleString('en-US', { style: 'currency', currency: 'USD', maximumFractionDigits: 0 })

export const daysLeft = (deadline) => {
  if (!deadline) return null
  const d = new Date(deadline)
  if (isNaN(d)) return null
  return Math.floor((d - new Date()) / 86400000)
}

export const fmtDate = (s) => {
  if (!s) return '—'
  const d = new Date(s)
  if (isNaN(d)) return s
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
}

export const fmtDateTime = (s) => {
  if (!s) return '—'
  const d = new Date(s)
  if (isNaN(d)) return s
  return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' })
}
