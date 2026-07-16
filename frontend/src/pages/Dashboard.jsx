import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiGet, apiPost, fmtDateTime, fmtMoney } from '../api'
import { Toast, TimerChip } from '../components'
import { useScan, ScanButtons, ScanFilters } from '../components/scan'

const STAGE_ORDER = ['new', 'triage', 'bid', 'drafting', 'submitted', 'won', 'lost', 'dq']
const SUB_ORDER = ['identified', 'contacted', 'engaged', 'active']

export default function Dashboard() {
  const [data, setData] = useState(null)
  const [toast, setToast] = useState(null)
  const [backfilling, setBackfilling] = useState(false)

  const backfill = async () => {
    setBackfilling(true)
    try {
      const r = await apiPost('/opportunities/backfill-descriptions')
      setToast({
        msg: `Classified ${r.classified} opportunities (tier + flags) · ${r.api_calls_used} API calls` +
          (r.remaining ? `\n${r.remaining} still pending` : '') +
          (r.quota_hit ? ' · quota hit, rerun tomorrow' : ''),
        error: r.quota_hit,
      })
      load()
    } catch (e) {
      setToast({ msg: `Backfill failed: ${e.message}`, error: true })
    } finally {
      setBackfilling(false)
    }
  }

  const load = () => apiGet('/dashboard').then(setData).catch((e) => setToast({ msg: e.message, error: true }))
  useEffect(() => { load() }, [])

  const scan = useScan(load, setToast)

  if (!data) return <div className="px-11 pt-11 text-ink-faint text-sm">Loading…</div>

  const totalSubs = Object.values(data.subs_by_status).reduce((a, b) => a + b, 0) || 1

  return (
    <div className="px-11 pb-14">
      {/* Title + actions */}
      <div className="flex items-end justify-between pt-[42px]">
        <div>
          <div className="text-[34px] font-[350] tracking-[-0.5px] leading-none">Dashboard</div>
          <div className="mt-[10px] text-[11.5px] font-mono text-ink-dim">
            Last scan: {data.last_scan_at ? fmtDateTime(data.last_scan_at) : 'never'}
          </div>
        </div>
        <div className="flex gap-[10px]">
          <button
            onClick={backfill}
            disabled={backfilling}
            title="Fetch SAM notice descriptions to auto-classify tier + flags for opportunities missing them (uses SAM quota)"
            className="inline-flex items-center gap-[7px] h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink disabled:opacity-50"
          >
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round">
              <path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z" />
            </svg>
            {backfilling ? 'Classifying…' : 'Backfill tiers'}
          </button>
          <ScanButtons {...scan} />
        </div>
      </div>

      {scan.showFilters && (
        <div className="mt-[20px]">
          <ScanFilters
            onApplied={(est) => scan.setEstCalls(est)}
            onToast={setToast}
          />
        </div>
      )}

      {/* Award posted — review (do NOT auto-close; the operator confirms outcome) */}
      {(data.award_alerts?.length > 0) && (
        <div className="mt-[28px] flex flex-col gap-[10px] px-5 py-3.5 rounded-[10px] bg-accent text-accent-ink">
          {data.award_alerts.map((a) => (
            <Link key={a.notice_id} to="/bids" className="flex items-center gap-3.5">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#171102" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="shrink-0">
                <path d="M12 2 L20.5 7 V17 L12 22 L3.5 17 V7 Z" />
                <path d="M9 12l2 2 4-4" />
              </svg>
              <span className="text-[14px] font-[650]">Award posted — {a.title}</span>
              <span className="text-[13px] text-accent-ink/72 truncate">
                {a.award?.awardee_name || 'awardee n/a'}{a.award?.award_amount ? ` · ${fmtMoney(a.award.award_amount)}` : ''} · {a.agency}
              </span>
              <span className="flex-1" />
              <span className="text-[13px] font-[650] underline underline-offset-[3px] whitespace-nowrap">Confirm won/lost →</span>
            </Link>
          ))}
        </div>
      )}

      {/* Submitted-bid expiry warnings */}
      {(data.expiry_alerts?.length > 0) && (
        <div className="mt-[28px] flex flex-col gap-[10px]">
          {data.expiry_alerts.map((a) => (
            <div key={a.notice_id} className="flex items-center gap-[14px] px-5 py-3.5 rounded-[10px] bg-accent text-accent-ink">
              <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="#171102" strokeWidth="2" strokeLinecap="round" className="shrink-0">
                <circle cx="12" cy="13" r="8" />
                <path d="M12 9v4l2.5 2.5" />
                <path d="M5 3 2 6" />
                <path d="m22 6-3-3" />
              </svg>
              <span className="text-[14px] font-[650]">Bid timer — {a.title}</span>
              <span className="text-[13px] text-accent-ink/72 truncate">
                {a.timers.map((t) => `${t.key === 'sub_price_hold' ? 'Sub price-hold' : t.key === 'offer_valid' ? 'Offer validity' : t.key} ${t.status === 'expired' ? 'EXPIRED' : `${t.date} (${t.days_left}d left)`}`).join(' · ')}
                {a.outstanding_status === 'stale' ? ` · ${a.days_outstanding}d, no decision` : ''}
              </span>
              <span className="flex-1" />
              <Link to="/bids" className="text-[13px] font-[650] underline underline-offset-[3px] whitespace-nowrap">Review bid →</Link>
            </div>
          ))}
        </div>
      )}

      {/* Stage counts */}
      <div className="grid grid-cols-4 lg:grid-cols-8 gap-5 mt-9">
        {STAGE_ORDER.map((s) => {
          const n = data.stage_counts[s] ?? 0
          return (
            <Link key={s} to="/pipeline" className="border-t border-ink/16 pt-4 block">
              <div className={`text-[52px] font-[275] tracking-[-1px] leading-none ${n === 0 ? 'text-ink-zero' : 'text-ink'}`}>{n}</div>
              <div className="mt-[10px] text-[10px] font-medium tracking-[2px] text-ink-dim uppercase">{s}</div>
            </Link>
          )
        })}
      </div>

      <div className="grid grid-cols-[1fr_380px] gap-14 mt-10 items-start">
        {/* Deadlines */}
        <div>
          <div className="flex items-baseline justify-between border-b border-ink/16 pb-3">
            <span className="text-[11px] font-semibold tracking-[1.8px] text-ink-dim">DEADLINES — NEXT 14 DAYS</span>
            <span className="text-[10.5px] font-mono text-ink-faint">{data.upcoming_deadlines.length} shown</span>
          </div>
          {data.upcoming_deadlines.length === 0 && (
            <p className="text-ink-ghost text-sm mt-3">Nothing due in the next two weeks.</p>
          )}
          {data.upcoming_deadlines.map((d) => (
            <Link key={d.notice_id} to={`/bid/${d.notice_id}`} className="flex items-center gap-[18px] py-[11px] border-b border-ink/8">
              <div className="flex-1 min-w-0">
                <div className="text-[15px] font-[450] truncate">{d.title}</div>
                <div className="mt-[3px] text-[10px] tracking-[0.5px] text-ink-faint truncate">{d.agency}</div>
              </div>
              <div className="flex items-baseline gap-[9px] whitespace-nowrap">
                <span className={`text-[13px] font-semibold ${d.days_left < 5 ? 'text-accent' : 'text-ink-dim'}`}>{d.days_left}d</span>
                <span className="text-[11.5px] font-mono text-ink-dim">{fmtDateTime(d.deadline)}</span>
              </div>
            </Link>
          ))}
        </div>

        {/* Subs funnel */}
        <div>
          <div className="flex items-baseline justify-between border-b border-ink/16 pb-3">
            <span className="text-[11px] font-semibold tracking-[1.8px] text-ink-dim">SUB FUNNEL</span>
          </div>
          {SUB_ORDER.map((s) => {
            const n = data.subs_by_status[s] ?? 0
            return (
              <div key={s} className="flex items-center gap-[14px] py-[13px] border-b border-ink/8">
                <span className="w-[82px] text-[12.5px] text-ink-dim capitalize">{s}</span>
                <span className="flex-1 h-[3px] bg-ink/10 overflow-hidden block">
                  <span className="block h-full bg-ink" style={{ width: `${(n / totalSubs) * 100}%` }} />
                </span>
                <span className="w-[22px] text-right text-[12.5px] font-mono font-medium">{n}</span>
              </div>
            )
          })}
          <Link to="/subs" className="inline-block mt-[14px] text-[12.5px] font-medium text-ink underline underline-offset-[3px]">Manage roster →</Link>
        </div>
      </div>

      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}
