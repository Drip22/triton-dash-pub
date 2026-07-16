import { useEffect, useMemo, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiGet, apiPatch, apiPost } from '../api'
import { Card, Countdown, DocsBadge, FlagChips, InstrumentBadge, SiteVisitChip, Toast } from '../components'
import { useScan, ScanFilters } from '../components/scan'

const ACTIVE = ['new', 'triage', 'bid', 'drafting', 'submitted']
const CLOSED = ['won', 'lost', 'dq']
const ALL = [...ACTIVE, ...CLOSED]
// Fixed card-area height (~8 cards tall) so every column has a uniform cutoff
// distance; columns with more cards scroll within this height.
const COLUMN_MAX_H = 'max-h-[1900px]'

// Grade badge — mono outline pill, border alpha by tier (A = ink/35, else ink/20).
function FitBadge({ grade, score, reasons }) {
  if (score == null) return null
  const border = grade === 'A' ? 'border-ink/35 text-ink' : 'border-ink/20 text-ink-mute'
  return (
    <span
      className={`shrink-0 text-[10px] font-semibold font-mono px-[7px] py-0.5 rounded-full border whitespace-nowrap ${border}`}
      title={`Fit ${score}/100\n${(reasons || []).join(' · ')}`}
    >
      {grade} · {score}
    </span>
  )
}

// Star toggle — the spec's SVG star (dc-tpl 157): hollow ink-ghost when unset,
// filled ink when starred. Same click behavior (incl. stopPropagation upstream).
function StarToggle({ starred, onClick }) {
  return (
    <button
      onClick={onClick}
      title={starred ? 'Unstar' : 'Star'}
      className={`shrink-0 leading-none mt-[1px] transition-colors ${starred ? 'text-ink' : 'text-ink-ghost hover:text-ink-dim'}`}
    >
      <svg width="13" height="13" viewBox="0 0 24 24" fill={starred ? 'currentColor' : 'none'} stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" aria-hidden="true">
        <path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z" />
      </svg>
    </button>
  )
}

// Small chevron-right glyph used inside the next-stage / back-stage pills.
function ChevronRight() {
  return (
    <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <path d="M9 18l6-6-6-6" />
    </svg>
  )
}
function ChevronLeft() {
  return (
    <svg width="10" height="10" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
      <path d="M15 18l-6-6 6-6" />
    </svg>
  )
}

function OppCard({ opp, onMove, onToggleStar, busy, busyLabel }) {
  const idx = ALL.indexOf(opp.stage)
  const prev = idx > 0 && ACTIVE.includes(ALL[idx - 1]) ? ALL[idx - 1] : null
  const next = idx >= 0 && idx < ACTIVE.length - 1 ? ACTIVE[idx + 1] : null

  return (
    <Card className={`p-[14px_16px]${busy ? ' ring-1 ring-ink/30' : ''}`}>
      <div className="flex items-start gap-2">
        <Link to={`/bid/${opp.notice_id}`} className="block flex-1 min-w-0 break-words text-[13.5px] font-[500] leading-[1.35] text-ink hover:text-ink-mute">
          {opp.title || '(untitled)'}
        </Link>
        {busy && (
          <span title={busyLabel || 'Working…'}
            className="shrink-0 mt-0.5 inline-block w-3.5 h-3.5 border-2 border-ink/50 border-t-transparent rounded-full animate-spin" />
        )}
        <FitBadge grade={opp.fit_grade} score={opp.fit_score} reasons={opp.fit_reasons} />
        <StarToggle starred={opp.starred} onClick={(e) => { e.stopPropagation(); onToggleStar(opp) }} />
      </div>
      <div className="mt-[6px] text-[9.5px] tracking-[0.5px] text-ink-faint uppercase truncate" title={opp.agency}>{opp.agency}</div>
      <div className="mt-[10px] flex items-center gap-2 font-mono">
        <span className="text-[11px] text-ink-dim">{opp.naics}</span>
        <InstrumentBadge type={opp.instrument_type} />
        <Countdown deadline={opp.response_deadline} />
      </div>
      <div className="mt-[9px] empty:hidden">
        <DocsBadge hasFiles={opp.has_files} parsed={opp.parsed} />
      </div>
      <div className="mt-[9px] flex flex-wrap gap-1 empty:hidden">
        <SiteVisitChip visit={opp.site_visit} />
        <FlagChips flags={opp.flags} />
      </div>
      {opp.stage === 'dq' && opp.dq_reason && (
        <div className="mt-[9px] text-[10.5px] text-danger-ink">DQ: {opp.dq_reason}</div>
      )}
      <div className="mt-3 flex gap-[8px] items-center flex-wrap">
        {prev && (
          <button onClick={() => onMove(opp, prev)}
            className="inline-flex items-center gap-1 text-[10.5px] font-medium px-[11px] py-[5px] rounded-full border border-ink/16 text-ink-dim"
            title={`Back to ${prev}`}>
            <ChevronLeft />{prev}
          </button>
        )}
        {next && (
          <button onClick={() => onMove(opp, next)}
            className="inline-flex items-center gap-1 text-[11px] font-semibold px-3 py-[5px] rounded-full bg-ink text-paper"
            title={`Advance to ${next}`}>
            {next}<ChevronRight />
          </button>
        )}
        {opp.stage === 'submitted' && (
          <>
            <button onClick={() => onMove(opp, 'won')} className="text-[11px] font-semibold px-3 py-[5px] rounded-full bg-ink text-paper">won</button>
            <button onClick={() => onMove(opp, 'lost')} className="text-[10.5px] font-medium px-3 py-[5px] rounded-full border border-danger/50 text-danger-ink">lost</button>
          </>
        )}
        {CLOSED.includes(opp.stage) && (
          <select
            value=""
            onChange={(e) => e.target.value && onMove(opp, e.target.value)}
            title="Restore to an active stage"
            className="px-2 py-[5px] text-[10.5px] rounded-full bg-transparent border border-ink/16 text-ink-dim cursor-pointer"
          >
            <option value="">↩ restore to…</option>
            {ACTIVE.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        )}
        {!CLOSED.includes(opp.stage) && (
          <span className="flex-1" />
        )}
        {!CLOSED.includes(opp.stage) && (
          <button onClick={() => onMove(opp, 'dq')} className="text-[10.5px] font-medium px-[11px] py-[5px] rounded-full border border-ink/16 text-ink-dim hover:text-danger-ink hover:border-danger/45">DQ</button>
        )}
      </div>
    </Card>
  )
}

const EMPTY_FORM = { title: '', agency: '', naics: '', response_deadline: '', place_of_performance: '', sam_url: '' }

function AddOppForm({ onAdded, onError }) {
  const [form, setForm] = useState(EMPTY_FORM)
  const set = (f) => (e) => setForm({ ...form, [f]: e.target.value })

  const save = async () => {
    if (!form.title.trim()) return
    try {
      await apiPost('/opportunities', form)
      setForm(EMPTY_FORM)
      onAdded()
    } catch (e) {
      onError(e)
    }
  }

  const inputCls = 'mt-1 w-full bg-panel border border-ink/16 rounded-[8px] px-2.5 py-1.5 text-[13px] text-ink placeholder-ink-faint focus:border-ink/35 outline-none'
  const labelCls = 'text-[11px] text-ink-dim'

  return (
    <Card className="p-[14px_16px]">
      <div className="grid grid-cols-6 gap-2 items-end">
        <label className={`${labelCls} col-span-2`}>Title *
          <input value={form.title} onChange={set('title')} placeholder="e.g. Grounds maintenance, Beale AFB" className={inputCls} />
        </label>
        <label className={labelCls}>Agency
          <input value={form.agency} onChange={set('agency')} className={inputCls} />
        </label>
        <label className={labelCls}>NAICS
          <input value={form.naics} onChange={set('naics')} className={`${inputCls} font-mono`} />
        </label>
        <label className={labelCls}>Deadline
          <input type="date" value={form.response_deadline} onChange={set('response_deadline')} className={`${inputCls} font-mono [color-scheme:dark]`} />
        </label>
        <label className={labelCls}>Place of performance
          <input value={form.place_of_performance} onChange={set('place_of_performance')} placeholder="City, ST" className={inputCls} />
        </label>
        <label className={`${labelCls} col-span-5`}>Link (SAM / eBuy / Unison / email subject)
          <input value={form.sam_url} onChange={set('sam_url')} className={inputCls} />
        </label>
        <button onClick={save} disabled={!form.title.trim()}
          className="inline-flex items-center justify-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold disabled:opacity-40">
          Add to triage
        </button>
      </div>
    </Card>
  )
}

// Search pill with inline magnifier icon.
function SearchIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
      <circle cx="11" cy="11" r="7" />
      <line x1="21" y1="21" x2="16.5" y2="16.5" />
    </svg>
  )
}
function SlidersIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
      <line x1="21" y1="6" x2="14" y2="6" /><line x1="10" y1="6" x2="3" y2="6" />
      <line x1="21" y1="12" x2="12" y2="12" /><line x1="8" y1="12" x2="3" y2="12" />
      <line x1="21" y1="18" x2="16" y2="18" /><line x1="12" y1="18" x2="3" y2="18" />
      <circle cx="12" cy="6" r="2" /><circle cx="10" cy="12" r="2" /><circle cx="14" cy="18" r="2" />
    </svg>
  )
}

// Native select dressed as a spec dropdown pill (hairline outline + ▾ affordance).
// Module scope so re-renders (4s task poll) don't remount an open dropdown.
function PillSelect({ value, onChange, children }) {
  return (
    <span className="relative inline-flex">
      <select value={value} onChange={onChange}
        className="appearance-none h-[38px] pl-4 pr-8 rounded-full border border-ink/14 bg-transparent text-[12px] text-ink-dim outline-none cursor-pointer hover:border-ink/30 focus:border-ink/35">
        {children}
      </select>
      <span className="pointer-events-none absolute right-[14px] top-1/2 -translate-y-1/2 text-[9px] text-ink-dim">▾</span>
    </span>
  )
}

export default function Pipeline() {
  const [opps, setOpps] = useState([])
  const [showClosed, setShowClosed] = useState(false)
  const [adding, setAdding] = useState(false)
  const [toast, setToast] = useState(null)
  const [query, setQuery] = useState('')
  const [fNaics, setFNaics] = useState('')
  const [fTier, setFTier] = useState('')
  const [fInstr, setFInstr] = useState('')
  const [sortMode, setSortMode] = useState('fit')
  const [busyNotices, setBusyNotices] = useState({})  // notice_id -> running task label

  const load = () => apiGet('/opportunities').then(setOpps).catch((e) => setToast({ msg: e.message, error: true }))
  useEffect(() => { load() }, [])

  // Poll the task feed and light up any card with a running task (parse, find-subs, …).
  useEffect(() => {
    const poll = () => apiGet('/tasks').then((d) => {
      const m = {}
      for (const t of (d.running || [])) {
        if (t.link && t.link.startsWith('/bid/')) m[t.link.slice(5)] = t.label
      }
      setBusyNotices(m)
    }).catch(() => {})
    poll()
    const iv = setInterval(poll, 4000)
    return () => clearInterval(iv)
  }, [])

  const scan = useScan(load, setToast)

  const onMove = async (opp, stage) => {
    const body = { stage }
    if (stage === 'dq') {
      const reason = window.prompt('DQ reason?')
      if (reason === null) return
      body.dq_reason = reason
    }
    try {
      await apiPatch(`/opportunities/${opp.notice_id}`, body)
      load()
    } catch (e) {
      setToast({ msg: e.message, error: true })
    }
  }

  const onToggleStar = async (opp) => {
    const starred = !opp.starred
    // Optimistic update so the star (and its re-sort to the top) is instant.
    setOpps((prev) => prev.map((o) => (o.notice_id === opp.notice_id ? { ...o, starred } : o)))
    try {
      await apiPatch(`/opportunities/${opp.notice_id}`, { starred })
    } catch (e) {
      setOpps((prev) => prev.map((o) => (o.notice_id === opp.notice_id ? { ...o, starred: !starred } : o)))
      setToast({ msg: e.message, error: true })
    }
  }

  const naicsOptions = useMemo(
    () => [...new Set(opps.map((o) => o.naics).filter(Boolean))].sort(),
    [opps],
  )
  const q = query.trim().toLowerCase()
  const filtersActive = q || fNaics || fTier || fInstr
  const matches = (o) => {
    if (q) {
      const hay = `${o.title || ''} ${o.agency || ''} ${o.naics || ''} ${o.notice_id || ''} ${o.place_of_performance || ''}`.toLowerCase()
      if (!hay.includes(q)) return false
    }
    if (fNaics && o.naics !== fNaics) return false
    if (fTier && o.tier !== fTier) return false
    if (fInstr && o.instrument_type !== fInstr) return false
    return true
  }
  const clearFilters = () => { setQuery(''); setFNaics(''); setFTier(''); setFInstr('') }

  const byStage = (s) => opps.filter((o) => o.stage === s && matches(o))
  // Every column sorts by best-fit grade by default; toggle to deadline order.
  // Starred cards always sort first within their column in both modes.
  const stageCards = (s) => {
    const cards = byStage(s)
    const starredKey = (o) => (o.starred ? 0 : 1)
    if (sortMode === 'fit') {
      return [...cards].sort((a, b) => starredKey(a) - starredKey(b) || (b.fit_score ?? -1) - (a.fit_score ?? -1))
    }
    return [...cards].sort((a, b) => starredKey(a) - starredKey(b))
  }
  const closedCount = CLOSED.reduce((n, s) => n + byStage(s).length, 0)
  const matchedCount = ALL.reduce((n, s) => n + byStage(s).length, 0)

  const pillCls = 'inline-flex items-center gap-2 h-[38px] px-4 rounded-full border border-ink/14 text-[12px] text-ink-dim bg-transparent'

  return (
    <div className="px-11 pb-12">
      <div className="pt-[34px] flex items-end justify-between">
        <h1 className="text-[30px] font-[350] tracking-[-0.5px] leading-none text-ink">Pipeline</h1>
        <div className="flex gap-[10px]">
          {/* Same useScan state/actions ScanButtons wires up — restyled inline as
              the spec's Filters pill + primary ink Run Scan pill. */}
          <button
            onClick={() => scan.setShowFilters(!scan.showFilters)}
            className="inline-flex items-center gap-[7px] h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink hover:border-ink/40"
          >
            <SlidersIcon />
            {scan.showFilters ? '× Filters' : 'Filters'}{scan.estCalls != null && ` (≈${scan.estCalls})`}
          </button>
          <button
            onClick={scan.runScan}
            disabled={scan.scanning}
            className="inline-flex items-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold disabled:opacity-50"
          >
            {scan.scanning ? 'Scanning…' : 'Run Scan'}
          </button>
          <button onClick={() => setAdding(!adding)}
            className="inline-flex items-center h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink hover:border-ink/40">
            {adding ? '× Close' : '+ Add manually'}
          </button>
        </div>
      </div>

      {scan.showFilters && (
        <div className="mt-4">
          <ScanFilters onApplied={(est) => scan.setEstCalls(est)} onToast={setToast} />
        </div>
      )}
      {adding && (
        <div className="mt-4">
          <AddOppForm
            onAdded={() => { setAdding(false); setToast({ msg: 'Added to triage' }); load() }}
            onError={(e) => setToast({ msg: e.message, error: true })}
          />
        </div>
      )}

      {/* Search + filter the opportunities already in the pipeline */}
      <div className="flex flex-wrap items-center gap-[10px] mt-6">
        <div className="flex-1 min-w-56 flex items-center gap-[9px] h-[38px] px-[18px] rounded-full border border-ink/14 text-[12.5px] text-ink-faint focus-within:border-ink/30">
          <SearchIcon />
          <input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="Search title, agency, NAICS, place…"
            className="flex-1 bg-transparent text-ink placeholder-ink-faint outline-none"
          />
        </div>
        <PillSelect value={fNaics} onChange={(e) => setFNaics(e.target.value)}>
          <option value="">All NAICS</option>
          {naicsOptions.map((n) => <option key={n} value={n}>{n}</option>)}
        </PillSelect>
        <PillSelect value={fTier} onChange={(e) => setFTier(e.target.value)}>
          <option value="">All tiers</option>
          <option value="tier1">Tier 1 (no 50% clause)</option>
          <option value="tier2">Tier 2 (52.219-14)</option>
          <option value="unknown">Tier unknown</option>
        </PillSelect>
        <PillSelect value={fInstr} onChange={(e) => setFInstr(e.target.value)}>
          <option value="">All types</option>
          <option value="rfq">RFQ</option>
          <option value="rfp">RFP</option>
          <option value="combined">Combined</option>
          <option value="unknown">Unknown</option>
        </PillSelect>
        {filtersActive && (
          <>
            <span className="text-[11px] font-mono text-ink-faint">{matchedCount} of {opps.length}</span>
            <button onClick={clearFilters} className="inline-flex items-center h-9 px-4 rounded-full border border-ink/22 text-[12px] font-medium text-ink-dim">Clear</button>
          </>
        )}
        <button
          onClick={() => setSortMode(sortMode === 'fit' ? 'deadline' : 'fit')}
          title="Sort every column by best-fit grade or by deadline"
          className={`ml-auto ${pillCls} text-ink`}
        >
          Sort: {sortMode === 'fit' ? '↓ grade' : '↓ deadline'}
        </button>
      </div>

      <div className="grid grid-cols-5 gap-[18px] items-start mt-[26px]">
        {ACTIVE.map((s) => {
          const cards = stageCards(s)
          return (
          <div key={s}>
            <div className="flex items-baseline justify-between pb-[10px] border-b border-ink/16">
              <span className="text-[10.5px] font-semibold tracking-[2px] text-ink-dim uppercase">{s}</span>
              <span className="text-[11px] font-mono text-ink-faint">{cards.length}</span>
            </div>
            <div className={`flex flex-col gap-3 min-h-12 ${COLUMN_MAX_H} overflow-y-auto pt-[14px]`}>
              {cards.map((o) => (
                <OppCard key={o.notice_id} opp={o} onMove={onMove} onToggleStar={onToggleStar}
                  busy={!!busyNotices[o.notice_id]} busyLabel={busyNotices[o.notice_id]} />
              ))}
              {cards.length === 0 && (
                <div className="border border-dashed border-ink/14 rounded-[10px] px-6 py-6 text-center text-[11px] text-ink-ghost">empty</div>
              )}
            </div>
          </div>
          )
        })}
      </div>

      <button onClick={() => setShowClosed(!showClosed)} className="mt-6 text-[12.5px] font-medium text-ink-dim hover:text-ink">
        {showClosed ? '▾' : '▸'} Won / Lost / DQ ({closedCount})
      </button>
      {showClosed && (
        <div className="grid grid-cols-3 gap-[18px] items-start mt-4">
          {CLOSED.map((s) => (
            <div key={s}>
              <div className="flex items-baseline justify-between pb-[10px] border-b border-ink/16">
                <span className="text-[10.5px] font-semibold tracking-[2px] text-ink-dim uppercase">{s}</span>
                <span className="text-[11px] font-mono text-ink-faint">{byStage(s).length}</span>
              </div>
              <div className={`flex flex-col gap-3 ${COLUMN_MAX_H} overflow-y-auto min-h-12 pt-[14px]`}>
                {stageCards(s).map((o) => <OppCard key={o.notice_id} opp={o} onMove={onMove} onToggleStar={onToggleStar}
                  busy={!!busyNotices[o.notice_id]} busyLabel={busyNotices[o.notice_id]} />)}
                {byStage(s).length === 0 && (
                  <div className="border border-dashed border-ink/14 rounded-[10px] px-6 py-6 text-center text-[11px] text-ink-ghost">empty</div>
                )}
              </div>
            </div>
          ))}
        </div>
      )}
      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}
