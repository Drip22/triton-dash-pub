import { useEffect, useRef, useState } from 'react'
import { useNavigate } from 'react-router-dom'
import { apiGet, apiPost } from '../api'

function timeAgo(iso) {
  if (!iso) return ''
  const s = Math.max(0, Math.floor((Date.now() - new Date(iso).getTime()) / 1000))
  if (s < 60) return `${s}s ago`
  if (s < 3600) return `${Math.floor(s / 60)}m ago`
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`
  return `${Math.floor(s / 86400)}d ago`
}

const Spinner = ({ cls = 'w-3 h-3' }) => (
  <span className={`inline-block ${cls} border-2 border-ink-dim border-t-transparent rounded-full animate-spin shrink-0`} />
)

// App-level notification bell: polls the task feed, shows running tasks (spinner),
// an amber unread counter on completed ones, and a transient toast when one lands.
export default function NotificationBell() {
  const [running, setRunning] = useState([])
  const [recent, setRecent] = useState([])
  const [unread, setUnread] = useState(0)
  const [open, setOpen] = useState(false)
  const [toast, setToast] = useState(null)
  const seen = useRef(null)            // ids of completed tasks already toasted (null until first poll)
  const toastTimer = useRef(null)
  const navigate = useNavigate()

  const poll = async () => {
    try {
      const d = await apiGet('/tasks')
      setRunning(d.running || [])
      setRecent(d.recent || [])
      setUnread(d.unread_count || 0)
      const doneRows = (d.recent || [])
      if (seen.current === null) {
        seen.current = new Set(doneRows.map((t) => t.id))   // seed: don't toast pre-existing history
      } else {
        const fresh = doneRows.filter((t) => !seen.current.has(t.id) && !t.read_at)
        fresh.forEach((t) => seen.current.add(t.id))
        if (fresh.length) {
          setToast({ ...fresh[0], extra: fresh.length - 1 })
          clearTimeout(toastTimer.current)
          toastTimer.current = setTimeout(() => setToast(null), 5000)
        }
      }
    } catch { /* ignore transient poll errors */ }
  }

  useEffect(() => {
    poll()
    const iv = setInterval(poll, 5000)
    return () => { clearInterval(iv); clearTimeout(toastTimer.current) }
  }, [])

  const markAllRead = async () => {
    try { await apiPost('/tasks/read', {}); setUnread(0); poll() } catch { /* noop */ }
  }

  const openItem = async (t) => {
    setOpen(false); setToast(null)
    if (!t.read_at) { try { await apiPost('/tasks/read', { ids: [t.id] }) } catch { /* noop */ } }
    if (t.link) navigate(t.link)
    poll()
  }

  const icon = (t) => (t.status === 'error' ? '!' : '•')

  return (
    <div className="relative">
      <button onClick={() => setOpen(!open)} title="Activity & notifications"
        className="relative flex items-center gap-1.5 text-ink-dim hover:text-ink transition-colors">
        {running.length > 0 && (
          <span className="flex items-center gap-1 text-[11px] font-mono text-ink-mute"><Spinner />{running.length}</span>
        )}
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8"
          strokeLinecap="round" strokeLinejoin="round" className="w-5 h-5" aria-hidden="true">
          <path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9" />
          <path d="M10.3 21a1.94 1.94 0 0 0 3.4 0" />
        </svg>
        {unread > 0 && (
          <span className="absolute -top-1.5 -right-2 bg-accent text-accent-ink text-[9.5px] font-mono font-bold rounded-full px-[5px] py-[1.5px] leading-tight">
            {unread > 99 ? '99+' : unread}
          </span>
        )}
      </button>

      {open && (
        <>
          <div className="fixed inset-0 z-40" onClick={() => setOpen(false)} />
          <div className="absolute right-0 mt-3 w-80 max-h-[70vh] overflow-y-auto bg-panel border border-ink/10 rounded-[10px] shadow-2xl z-50">
            <div className="flex items-center justify-between px-4 py-2.5 border-b border-ink/10 sticky top-0 bg-panel">
              <span className="text-[11px] font-semibold tracking-[1.8px] text-ink-dim">ACTIVITY</span>
              {unread > 0 && <button onClick={markAllRead} className="text-[11px] text-ink-mute hover:text-ink transition-colors">mark all read</button>}
            </div>
            {running.map((t) => (
              <div key={`run-${t.id}`} className="flex items-start gap-2.5 px-4 py-2.5 border-b border-ink/8">
                <Spinner cls="w-3 h-3 mt-1" />
                <div className="min-w-0">
                  <div className="text-ink text-[13px] truncate">{t.label}</div>
                  <div className="text-[11px] text-ink-faint">running…</div>
                </div>
              </div>
            ))}
            {recent.length === 0 && running.length === 0 && (
              <div className="px-4 py-6 text-center text-ink-ghost text-xs">No activity yet.</div>
            )}
            {recent.map((t) => (
              <button key={t.id} onClick={() => openItem(t)}
                className={`w-full text-left flex items-start gap-2.5 px-4 py-2.5 border-b border-ink/8 hover:bg-ink/[0.04] transition-colors ${t.read_at ? '' : 'bg-ink/[0.03]'}`}>
                <span className="shrink-0 text-ink-dim">{icon(t)}</span>
                <div className="min-w-0 flex-1">
                  <div className="text-ink text-[13px] truncate">{t.label}</div>
                  {t.summary && <div className={`text-[12px] truncate ${t.status === 'error' ? 'text-danger-ink' : 'text-ink-dim'}`}>{t.summary}</div>}
                  <div className="text-[10px] font-mono text-ink-faint">{timeAgo(t.finished_at)}</div>
                </div>
                {!t.read_at && <span className="w-1.5 h-1.5 rounded-full bg-accent shrink-0 mt-1.5" />}
              </button>
            ))}
          </div>
        </>
      )}

      {toast && (
        <div onClick={() => openItem(toast)}
          className="fixed top-[72px] right-4 z-[60] w-72 bg-panel border border-ink/10 rounded-[10px] shadow-2xl px-4 py-3 cursor-pointer">
          <div className="flex items-start gap-2.5">
            <span className="text-ink-dim">{icon(toast)}</span>
            <div className="min-w-0">
              <div className="text-ink text-[13px] truncate">{toast.label}</div>
              {toast.summary && <div className="text-ink-dim text-[12px] truncate">{toast.summary}</div>}
              {toast.extra > 0 && <div className="text-[11px] font-mono text-ink-faint">+{toast.extra} more</div>}
            </div>
          </div>
        </div>
      )}
    </div>
  )
}
