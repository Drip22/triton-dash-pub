import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiGet, apiPost, apiPut, apiPatch, fmtMoney, fmtDate, fmtDateTime } from '../api'
import { Card, Toast, TimerChip, AwardBadge, OutcomeBadge } from '../components'

function SolnumCell({ bid, onDone, onToast }) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState(bid.solicitation_number || '')
  const save = async () => {
    try {
      await apiPatch(`/opportunities/${bid.notice_id}`, { solicitation_number: val.trim() })
      onToast({ msg: val.trim() ? `Solicitation # set to ${val.trim()}` : 'Solicitation # cleared' })
      setEditing(false); onDone()
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }
  if (editing) {
    return (
      <span className="flex items-center gap-1.5">
        <input autoFocus value={val} onChange={(e) => setVal(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') save(); if (e.key === 'Escape') setEditing(false) }}
          placeholder="e.g. FA999926Q0001"
          className="w-32 bg-paper border border-ink/22 rounded-md px-1.5 py-0.5 text-[10px] font-mono text-ink outline-none focus:border-ink/40" />
        <button onClick={save} className="text-ink-mute hover:text-ink text-[11px]">✓</button>
        <button onClick={() => setEditing(false)} className="text-ink-faint hover:text-ink-mute text-[11px]">✕</button>
      </span>
    )
  }
  return (
    <button onClick={() => setEditing(true)} title="Set the solicitation number used to poll SAM for an award"
      className="mt-[3px] text-[10px] font-mono tracking-[0.5px] text-ink-faint hover:text-ink-mute group">
      {bid.solicitation_number
        ? <span>{bid.solicitation_number} <span className="opacity-0 group-hover:opacity-100">✎</span></span>
        : <span className="text-accent">+ add solicitation #</span>}
    </button>
  )
}

function NotifySettings({ onToast }) {
  const [cfg, setCfg] = useState(null)
  const [open, setOpen] = useState(false)
  const load = () => apiGet('/settings/notifications').then(setCfg).catch((e) => onToast({ msg: e.message, error: true }))
  useEffect(() => { load() }, [])
  if (!cfg) return null

  const save = async () => {
    try {
      await apiPut('/settings/notifications', {
        notify_discord_webhook: cfg.notify_discord_webhook || '',
        notify_email_enabled: !!cfg.email_enabled,
        notify_smtp_host: cfg.notify_smtp_host || '',
        notify_smtp_port: cfg.notify_smtp_port || '',
        notify_smtp_user: cfg.notify_smtp_user || '',
        notify_smtp_from: cfg.notify_smtp_from || '',
        notify_smtp_to: cfg.notify_smtp_to || '',
        ...(cfg.notify_smtp_pass && cfg.notify_smtp_pass !== '********' ? { notify_smtp_pass: cfg.notify_smtp_pass } : {}),
      })
      onToast({ msg: 'Notification settings saved' })
      load()
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }
  const test = async () => {
    try {
      const r = await apiPost('/settings/notifications/test')
      onToast({ msg: r.skipped ? `No channel configured — ${r.skipped}` : `Sent via: ${r.sent.join(', ') || 'none'}${r.errors.length ? ' · errors: ' + r.errors.join('; ') : ''}`, error: !!r.errors.length })
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }
  const set = (k, v) => setCfg({ ...cfg, [k]: v })

  return (
    <Card className="p-4">
      <button onClick={() => setOpen(!open)} className="w-full flex items-center">
        <h2 className="text-[13.5px] font-medium text-ink">Award &amp; expiry notifications</h2>
        <span className="flex-1" />
        {cfg.any_enabled ? (
          <span className="inline-flex items-center gap-[7px] text-xs text-ink">
            <span className="w-1.5 h-1.5 rounded-full bg-ink" />enabled
          </span>
        ) : (
          <span className="text-xs text-ink-dim">in-dashboard only</span>
        )}
        <span className="ml-2 text-xs text-ink-dim">· <span className="underline underline-offset-[3px]">{open ? 'hide' : 'configure'}</span></span>
      </button>
      {open && (
        <div className="mt-4 space-y-4">
          <p className="text-[11px] text-ink-faint">SAM has no push/webhook — Triton polls daily then notifies. Leave blank for dashboard-only alerts.</p>
          <div>
            <label className="text-xs text-ink-dim block mb-1">Discord webhook URL</label>
            <input value={cfg.notify_discord_webhook || ''} onChange={(e) => set('notify_discord_webhook', e.target.value)}
              placeholder="https://discord.com/api/webhooks/…" className="w-full bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-sm text-ink outline-none focus:border-ink/40" />
          </div>
          <div className="border-t border-ink/10 pt-3">
            <label className="flex items-center gap-2 text-xs text-ink-dim mb-2">
              <input type="checkbox" checked={!!cfg.email_enabled} onChange={(e) => set('email_enabled', e.target.checked)} />
              Email (SMTP)
            </label>
            <div className="grid grid-cols-2 gap-2">
              <input value={cfg.notify_smtp_host || ''} onChange={(e) => set('notify_smtp_host', e.target.value)} placeholder="smtp host" className="bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-sm text-ink outline-none focus:border-ink/40" />
              <input value={cfg.notify_smtp_port || ''} onChange={(e) => set('notify_smtp_port', e.target.value)} placeholder="port (587/465)" className="bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-sm text-ink outline-none focus:border-ink/40" />
              <input value={cfg.notify_smtp_user || ''} onChange={(e) => set('notify_smtp_user', e.target.value)} placeholder="username" className="bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-sm text-ink outline-none focus:border-ink/40" />
              <input type="password" value={cfg.notify_smtp_pass || ''} onChange={(e) => set('notify_smtp_pass', e.target.value)} placeholder="password" className="bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-sm text-ink outline-none focus:border-ink/40" />
              <input value={cfg.notify_smtp_from || ''} onChange={(e) => set('notify_smtp_from', e.target.value)} placeholder="from address" className="bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-sm text-ink outline-none focus:border-ink/40" />
              <input value={cfg.notify_smtp_to || ''} onChange={(e) => set('notify_smtp_to', e.target.value)} placeholder="to address" className="bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-sm text-ink outline-none focus:border-ink/40" />
            </div>
          </div>
          <div className="flex gap-2">
            <button onClick={save} className="inline-flex items-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold">Save</button>
            <button onClick={test} className="inline-flex items-center h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink">Send test</button>
          </div>
        </div>
      )}
    </Card>
  )
}

function ConfirmOutcome({ bid, onDone, onToast }) {
  const [open, setOpen] = useState(false)
  const [winPrice, setWinPrice] = useState(bid.award?.award_amount ?? '')
  const confirm = async (outcome) => {
    try {
      const r = await apiPost(`/bids/${bid.notice_id}/confirm-outcome`, {
        outcome,
        winning_price: outcome === 'lost' && winPrice !== '' ? Number(winPrice) : null,
      })
      onToast({ msg: `Marked ${outcome.toUpperCase()}` + (r.captured_intel ? ` · captured winning price ${fmtMoney(r.captured_intel.winning_price)} as comp intel` : ''), })
      setOpen(false); onDone()
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }
  if (bid.outcome) return <OutcomeBadge outcome={bid.outcome} />
  if (!open) return (
    <button onClick={() => setOpen(true)}
      className="inline-flex items-center h-[30px] px-[14px] rounded-full border border-ink/22 text-[11.5px] font-medium text-ink whitespace-nowrap">
      Confirm outcome
    </button>
  )
  return (
    <div className="flex items-center gap-1.5">
      <input value={winPrice} onChange={(e) => setWinPrice(e.target.value)} placeholder="winning $" title="Winning price (captured as comp intel on a loss)"
        className="w-24 bg-paper border border-ink/22 rounded-md px-1.5 py-1 text-[11px] font-mono text-ink outline-none focus:border-ink/40" />
      <button onClick={() => confirm('won')} className="px-2 py-1 rounded-full bg-ink text-paper text-[11px] font-semibold">Won</button>
      <button onClick={() => confirm('lost')} className="px-2 py-1 rounded-full border border-danger/50 text-danger-ink text-[11px] font-semibold">Lost</button>
      <button onClick={() => setOpen(false)} className="text-ink-faint hover:text-ink-mute text-[11px]">✕</button>
    </div>
  )
}

export default function Bids() {
  const [data, setData] = useState(null)
  const [toast, setToast] = useState(null)
  const [checking, setChecking] = useState(false)

  const load = () => apiGet('/bids').then(setData).catch((e) => setToast({ msg: e.message, error: true }))
  useEffect(() => { load() }, [])

  const runAwardCheck = async () => {
    setChecking(true)
    try {
      const r = await apiPost('/bids/award-check')
      setToast({
        msg: `Checked ${r.checked}/${r.submitted_bids} submitted bids · ${r.awards_detected} award(s) found` +
          (r.newly_detected ? ` · ${r.newly_detected} new` : '') +
          (r.missing_solnum ? ` · ${r.missing_solnum} missing solicitation #` : '') +
          ` · ${r.api_calls_used} SAM call(s)` +
          (r.quota_hit ? `\n${r.quota_note}` : ''),
        error: r.quota_hit,
      })
      load()
    } catch (e) { setToast({ msg: `Award check failed: ${e.message}`, error: true }) }
    finally { setChecking(false) }
  }

  if (!data) return <div className="px-11 pt-[34px] text-ink-dim text-sm">Loading…</div>
  const bids = data.bids || []

  return (
    <div className="px-11 pb-12">
      <div className="flex items-end justify-between gap-6 pt-[34px]">
        <div>
          <div className="text-[30px] font-[350] tracking-[-0.5px] leading-none">Bids</div>
          <p className="mt-[10px] text-[12px] text-ink-dim">
            Submitted / won / lost · <span className="font-mono text-[11px]">Last award check: {data.last_award_check_at ? fmtDateTime(data.last_award_check_at) : 'never'}</span>
          </p>
        </div>
        <button onClick={runAwardCheck} disabled={checking}
          title="Poll SAM for an Award Notice on each submitted bid (1 SAM call per bid)"
          className="inline-flex items-center gap-2 h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold disabled:opacity-50 shrink-0">
          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1z"></path><line x1="4" y1="22" x2="4" y2="15"></line></svg>
          {checking ? 'Checking SAM…' : 'Check for awards'}
        </button>
      </div>

      <Card className="mt-[26px] overflow-hidden">
        <div className="overflow-x-auto">
          <table className="w-full text-sm min-w-[980px]">
            <thead>
              <tr className="text-left text-[9.5px] font-semibold tracking-[1.4px] text-ink-faint">
                <th className="px-6 py-[13px] font-semibold">SOLICITATION</th>
                <th className="px-1 py-[13px] font-semibold">AGENCY</th>
                <th className="px-1 py-[13px] font-semibold text-right">BID</th>
                <th className="px-1 py-[13px] font-semibold text-right">SUB COST</th>
                <th className="px-1 py-[13px] font-semibold text-right">MARGIN</th>
                <th className="px-1 py-[13px] font-semibold">SUBMITTED</th>
                <th className="px-1 py-[13px] font-semibold text-right">DAYS OUT</th>
                <th className="px-1 py-[13px] font-semibold">EXPIRY</th>
                <th className="px-1 py-[13px] font-semibold">AWARD</th>
                <th className="px-6 py-[13px] font-semibold text-right">OUTCOME</th>
              </tr>
            </thead>
            <tbody>
              {bids.length === 0 && (
                <tr><td colSpan={10} className="px-6 py-6 text-center text-ink-ghost border-t border-ink/8">No submitted bids yet. Move an opportunity to the <span className="text-ink-dim">submitted</span> stage from its workspace.</td></tr>
              )}
              {bids.map((b) => (
                <tr key={b.notice_id} className={`border-t border-ink/8 align-center ${b.award_detected ? 'bg-accent/5' : 'hover:bg-ink/[0.03]'}`}>
                  <td className="px-6 py-[14px] min-w-0">
                    <Link to={`/bid/${b.notice_id}`} className="text-[13.5px] font-medium text-ink hover:text-ink-mute block truncate max-w-[220px]" title={b.title}>{b.title}</Link>
                    <SolnumCell bid={b} onDone={load} onToast={setToast} />
                  </td>
                  <td className="px-1 py-[14px] text-[11px] text-ink-dim max-w-[160px] truncate" title={b.agency}>{b.agency}</td>
                  <td className="px-1 py-[14px] text-right text-[13px] font-semibold font-mono whitespace-nowrap">{fmtMoney(b.bid_amount)}</td>
                  <td className="px-1 py-[14px] text-right text-[13px] font-mono text-ink-mute whitespace-nowrap">{fmtMoney(b.sub_cost)}</td>
                  <td className="px-1 py-[14px] text-right text-[13px] font-mono whitespace-nowrap">{b.margin_pct != null ? `${b.margin_pct}%` : '—'}</td>
                  <td className="px-1 py-[14px] text-[12px] font-mono text-ink-dim whitespace-nowrap">{fmtDate(b.submitted_at)}</td>
                  <td className={`px-1 py-[14px] text-right text-[13px] font-mono whitespace-nowrap ${b.outstanding_status === 'stale' ? 'text-accent font-semibold' : ''}`}>{b.days_outstanding ?? '—'}</td>
                  <td className="px-1 py-[14px]">
                    <div className="flex flex-wrap gap-1.5">
                      {b.timers.length === 0 && <span className="text-ink-ghost text-[11.5px]">—</span>}
                      {b.timers.map((t) => <TimerChip key={t.key} timer={t} />)}
                    </div>
                  </td>
                  <td className="px-1 py-[14px]">
                    {b.award_detected
                      ? <div className="space-y-1"><AwardBadge detected /><div className="text-[10px] text-ink-dim">{b.award?.awardee_name || 'awardee n/a'}{b.award?.award_amount ? ` · ${fmtMoney(b.award.award_amount)}` : ''}</div>{b.award?.award_notice_link && <a href={b.award.award_notice_link} target="_blank" rel="noreferrer" className="text-[10px] underline underline-offset-[3px] text-ink hover:text-ink-mute">view notice ↗</a>}</div>
                      : <span className="text-ink-ghost text-[11.5px]">none</span>}
                  </td>
                  <td className="px-6 py-[14px] text-right"><ConfirmOutcome bid={b} onDone={load} onToast={setToast} /></td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </Card>

      <div className="mt-[18px]">
        <NotifySettings onToast={setToast} />
      </div>

      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}
