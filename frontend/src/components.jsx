import { daysLeft } from './api'

// Shared chip base: mono, pill (99px), outline hairline — the RFQ/instrument chip
// treatment from the pipeline spec. Chips carrying codes/counts are mono.
const CHIP = 'inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-mono tracking-[0.8px] border'

export function TierBadge({ tier }) {
  if (tier === 'tier1')
    return <span className={`${CHIP} border-ink/35 text-ink`} title="FAR 52.219-14 not detected">TIER 1 · no 50% clause detected</span>
  if (tier === 'tier2')
    return <span className={`${CHIP} border-accent/50 text-accent`} title="FAR 52.219-14 present — SSE compliance required">TIER 2 · 52.219-14 present</span>
  return <span className={`${CHIP} border-ink/16 text-ink-dim`} title="Manual review needed">TIER ?</span>
}

// Docs pipeline status for a pipeline card: parsed (SOW parse cached) beats
// has_files (docs fetched but not yet parsed); renders nothing if neither.
export function DocsBadge({ hasFiles, parsed }) {
  if (parsed)
    return <span className={`${CHIP} border-ink/22 text-ink-mute`} title="SOW parsed">✓ Parsed</span>
  if (hasFiles)
    return <span className={`${CHIP} border-ink/16 text-ink-dim`} title="Contract files fetched, not yet parsed">Docs fetched</span>
  return null
}

const FLAG_LABELS = {
  davis_bacon_suspect: 'Davis-Bacon?',
  bonding_required: 'Bond',
  cmmc: 'CMMC',
}
// site_visit is rendered by <SiteVisitChip> (with the date/RSVP), not the generic
// chips. wd_present is deliberately hidden: an SCA wage determination is standard
// on these contracts — a pricing input for the sub, not something to badge.
const FLAG_SKIP = new Set(['site_visit', 'site_visit_mandatory', 'wd_present'])

export function FlagChips({ flags }) {
  const active = Object.entries(flags || {}).filter(([k, v]) => v === true && !FLAG_SKIP.has(k))
  if (!active.length) return null
  return (
    <div className="flex flex-wrap gap-1">
      {active.map(([k]) => (
        <span key={k} className={`${CHIP} border-ink/16 text-ink-dim`}>{FLAG_LABELS[k] || k}</span>
      ))}
    </div>
  )
}

// Best-effort "days until this free-text date". Handles "26 June 2026",
// "30 June 2026 at 9:00 am" (strips the time), "June 30, 2026". null if unparseable.
function svDaysLeft(s) {
  if (!s) return null
  const cleaned = s.replace(/\s+(?:at|@)\s+.*/i, '').replace(/(\d)(?:st|nd|rd|th)/gi, '$1').trim()
  const t = Date.parse(cleaned)
  if (isNaN(t)) return null
  return Math.ceil((t - Date.now()) / 86400000)
}

// Site-visit chip: shows the visit date + the RSVP/notify-by deadline. When the
// RSVP is passed or imminent it becomes the red-tinted hairline warning box from
// the pipeline spec; otherwise it's a quiet outline chip.
export function SiteVisitChip({ visit }) {
  if (!visit || visit.status !== 'found') return null
  const kind = visit.mandatory ? 'Mandatory site visit' : 'Site visit'
  const date = visit.date || 'see notice'
  let danger = false
  let rsvp = ''
  if (visit.rsvp_by) {
    const d = svDaysLeft(visit.rsvp_by)
    if (d != null && d < 0) { danger = true; rsvp = ` — RSVP passed (${visit.rsvp_by})` }
    else if (d != null && d <= 3) { danger = true; rsvp = ` · RSVP by ${visit.rsvp_by}` }
    else rsvp = ` · RSVP by ${visit.rsvp_by}`
  } else if (visit.mandatory) {
    danger = true
  }
  const src = visit.source === 'docs' ? ' (from docs)' : ''
  // Red-tinted hairline box for warnings (spec dc-tpl 289); quiet outline chip otherwise.
  if (danger) {
    return (
      <div className="text-[9.5px] leading-[1.55] px-2.5 py-1.5 rounded-md border border-danger/45 text-danger-ink" title={visit.text || ''}>
        {kind}: {date}{rsvp}{src}
      </div>
    )
  }
  return (
    <span className={`${CHIP} border-ink/22 text-ink-mute`} title={visit.text || ''}>
      {kind}: {date}{rsvp}{src}
    </span>
  )
}

export function InstrumentBadge({ type }) {
  if (!type || type === 'unknown') return null
  return <span className={`${CHIP} border-ink/22 text-ink-mute uppercase`}>{type}</span>
}

export function Countdown({ deadline }) {
  const d = daysLeft(deadline)
  if (d == null) return <span className="text-ink-faint text-xs font-mono">no deadline</span>
  // Amber only when urgent (<5d). Otherwise ink-dim — no rainbow tiers.
  const cls = d < 0 ? 'text-ink-faint' : d < 5 ? 'text-accent font-semibold' : 'text-ink-dim'
  return <span className={`text-xs font-mono ${cls}`}>{d < 0 ? 'closed' : `${d}d left`}</span>
}

const TIMER_LABELS = { sub_price_hold: 'Sub hold', offer_valid: 'Offer valid' }

export function TimerChip({ timer }) {
  const label = TIMER_LABELS[timer.key] || timer.key
  // Amber when expired or in the warn window; quiet ink otherwise.
  const urgent = timer.status === 'expired' || timer.status === 'warn' || timer.status === 'stale'
  const cls = urgent ? 'border-accent/50 text-accent' : 'border-ink/16 text-ink-dim'
  const txt = timer.status === 'expired' ? 'EXPIRED' : `${timer.days_left}d`
  return (
    <span className={`${CHIP} ${cls}`} title={`${label} — ${timer.date}`}>
      {label}: {txt}
    </span>
  )
}

export function AwardBadge({ detected }) {
  if (!detected) return null
  return <span className={`${CHIP} border-accent bg-accent text-accent-ink font-semibold animate-pulse`}>AWARD POSTED</span>
}

export function OutcomeBadge({ outcome }) {
  // won = filled ink pill (spec dc-tpl 320); lost = red-tinted hairline; pending = quiet outline.
  if (outcome === 'won') return <span className="inline-flex items-center px-3 py-[5px] rounded-full text-[10.5px] font-semibold bg-ink text-paper">won</span>
  if (outcome === 'lost') return <span className="inline-flex items-center px-3 py-[5px] rounded-full text-[10.5px] font-medium border border-danger/50 text-danger-ink">lost</span>
  return <span className="inline-flex items-center px-3 py-[5px] rounded-full text-[10.5px] border border-ink/16 text-ink-faint">pending</span>
}

export function Card({ children, className = '' }) {
  return <div className={`bg-panel border border-ink/10 rounded-[10px] ${className}`}>{children}</div>
}

export function Toast({ toast, onClose }) {
  if (!toast) return null
  return (
    <div className={`fixed bottom-6 right-6 z-50 max-w-md px-4 py-3 rounded-[10px] border shadow-2xl text-sm bg-panel ${
      toast.error ? 'border-danger/50 text-danger-ink' : 'border-ink/10 text-ink'
    }`}>
      <div className="flex items-start gap-3">
        <div className="whitespace-pre-line">{toast.msg}</div>
        <button onClick={onClose} className="text-ink-faint hover:text-ink transition-colors">✕</button>
      </div>
    </div>
  )
}
