import { useCallback, useEffect, useRef, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { apiGet, apiPost, apiPut, apiPatch, apiDelete, fmtDate, fmtDateTime, fmtMoney } from '../api'
import { Card, Countdown, FlagChips, InstrumentBadge, SiteVisitChip, TierBadge, Toast, TimerChip, AwardBadge, OutcomeBadge } from '../components'

// Post-submission panel: award status + expiry timers + manual outcome confirm.
// Only shown once a bid reaches submitted/won/lost.
function PostSubmission({ bid, noticeId, onToast, onReload }) {
  const opp = bid.opportunity
  const [checking, setChecking] = useState(false)
  const [confirming, setConfirming] = useState(false)
  const [winPrice, setWinPrice] = useState(bid.award?.award_amount ?? '')
  if (!['submitted', 'won', 'lost'].includes(opp.stage)) return null

  const award = bid.award
  const checkAward = async () => {
    setChecking(true)
    try {
      const r = await apiPost(`/bids/${noticeId}/award-check`)
      onToast({ msg: r.award_found ? `Award found — ${r.award?.awardee_name || 'awardee n/a'}` : (r.note || 'no award found'), error: false })
      onReload()
    } catch (e) { onToast({ msg: e.message, error: true }) }
    finally { setChecking(false) }
  }
  const confirm = async (outcome) => {
    try {
      const r = await apiPost(`/bids/${noticeId}/confirm-outcome`, {
        outcome, winning_price: outcome === 'lost' && winPrice !== '' ? Number(winPrice) : null,
      })
      onToast({ msg: `Marked ${outcome.toUpperCase()}` + (r.captured_intel ? ` · captured ${fmtMoney(r.captured_intel.winning_price)} as comp intel` : '') })
      setConfirming(false); onReload()
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }

  const border = bid.award_detected ? 'border-accent/50 bg-accent/[0.06]' : 'border-ink/10'
  return (
    <Card className={`p-4 ${border}`}>
      <div className="flex items-center justify-between gap-3 mb-3">
        <h2 className="text-sm font-semibold text-ink flex items-center gap-2">
          {bid.award_detected ? <>Award posted — review</> : 'Post-submission tracking'}
          <OutcomeBadge outcome={bid.outcome} />
        </h2>
        <button onClick={checkAward} disabled={checking}
          className="inline-flex items-center h-[30px] px-[14px] rounded-full border border-ink/22 text-[11.5px] font-medium text-ink disabled:opacity-50 whitespace-nowrap">
          {checking ? 'Checking SAM…' : 'Check for award'}
        </button>
      </div>

      <div className="grid grid-cols-[120px_1fr] gap-y-1.5 text-[13px] mb-3">
        <span className="text-ink-dim">Submitted</span><span className="font-mono">{fmtDate(bid.submitted_at)} · {bid.days_outstanding != null ? `${bid.days_outstanding}d outstanding` : '—'}{bid.outstanding_status === 'stale' ? <span className="text-accent font-semibold"> (no decision)</span> : ''}</span>
        <span className="text-ink-dim">Timers</span>
        <span className="flex flex-wrap gap-1">{bid.timers?.length ? bid.timers.map((t) => <TimerChip key={t.key} timer={t} />) : <span className="text-ink-faint">—</span>}</span>
        <span className="text-ink-dim">Last checked</span><span className="text-ink-dim font-mono">{bid.award_checked_at ? fmtDateTime(bid.award_checked_at) : 'never'}</span>
      </div>

      {award && (
        <div className="text-[13px] bg-paper border border-ink/10 rounded-lg p-2.5 mb-3 space-y-0.5">
          <div className="flex items-center gap-2"><AwardBadge detected /> <span className="text-ink font-medium">{award.awardee_name || 'awardee n/a'}</span></div>
          <div className="text-ink-dim font-mono">{award.award_amount ? fmtMoney(award.award_amount) : 'amount n/a'} · {award.award_date || 'date n/a'}{award.award_number ? ` · ${award.award_number}` : ''}</div>
          {award.award_notice_link && <a href={award.award_notice_link} target="_blank" rel="noreferrer" className="text-ink hover:text-ink-mute text-xs underline underline-offset-[3px]">View award notice ↗</a>}
        </div>
      )}

      {!bid.outcome ? (
        confirming ? (
          <div className="flex flex-wrap items-center gap-2">
            <input value={winPrice} onChange={(e) => setWinPrice(e.target.value)} placeholder="winning $ (for intel)"
              className="w-36 bg-paper border border-ink/22 rounded-md px-2 py-1 text-xs font-mono text-ink outline-none focus:border-ink/40" />
            <button onClick={() => confirm('won')} className="px-2.5 py-1 rounded-full bg-ink text-paper text-xs font-semibold">Won</button>
            <button onClick={() => confirm('lost')} className="px-2.5 py-1 rounded-full border border-danger/50 text-danger-ink text-xs font-semibold">Lost</button>
            <button onClick={() => setConfirming(false)} className="text-ink-faint hover:text-ink-mute text-xs">cancel</button>
            <span className="text-[11px] text-ink-faint">On a loss, the winning price is captured as competitive intel.</span>
          </div>
        ) : (
          <button onClick={() => setConfirming(true)} className="inline-flex items-center h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink">Confirm outcome (won / lost)</button>
        )
      ) : (
        <p className="text-xs text-ink-faint">Outcome confirmed. {bid.outcome === 'lost' ? 'Winning price, if entered, was saved as comp intel.' : ''}</p>
      )}
    </Card>
  )
}

// Roster-sub status as a monochrome ink ramp (darker = colder) — no status rainbow.
const SUB_STATUS_DOT = {
  identified: 'text-ink-ghost', contacted: 'text-ink-dim',
  engaged: 'text-ink-mute', active: 'text-ink',
}

// Compact step checklist for the one-button workup. Renders under the header
// while a run is in-flight or after it finishes/gates/errors.
const WORKUP_STEP_LABEL = {
  fetch_docs: 'Fetch SAM docs', pick_doc: 'Pick SOW file(s)', parse_sow: 'Parse SOW',
  autofill_triage: 'Auto-fill triage', comps: 'Comps', find_subs: 'Find subs',
}

// Step icon: check for done, dim double-chevron for skipped ("already had it"),
// pulsing ink double-chevron while running, circle-slash for gated/error, faint
// dot when pending. Paths reused verbatim from the spec HTML.
function WorkupStepIcon({ status }) {
  if (status === 'done') {
    return <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#ECEAE4" strokeWidth="2.4" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M20 6 9 17l-5-5"></path></svg>
  }
  if (status === 'running') {
    return <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#ECEAE4" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" className="animate-pulse" aria-hidden="true"><path d="M6 17l5-5-5-5"></path><path d="M13 17l5-5-5-5"></path></svg>
  }
  if (status === 'skipped') {
    return <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#8F8C84" strokeWidth="2.2" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d="M6 17l5-5-5-5"></path><path d="M13 17l5-5-5-5"></path></svg>
  }
  if (status === 'gated' || status === 'error') {
    return <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#B0685D" strokeWidth="2" strokeLinecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"></circle><path d="M5.6 5.6l12.8 12.8"></path></svg>
  }
  return <span className="w-[5px] h-[5px] rounded-full bg-ink/20 inline-block" aria-hidden="true" />
}

function WorkupPanel({ workup, onRunAnyway, busy }) {
  if (!workup || !workup.steps?.length) return null
  const anyStarted = workup.steps.some((s) => s.status !== 'pending')
  if (!anyStarted && !workup.running) return null
  const gated = workup.gated
  const gateReason = workup.steps.find((s) => s.status === 'error')?.detail
    || (gated ? 'A disqualifier stopped the run.' : null)
  return (
    <div className={`bg-panel border rounded-xl px-[22px] py-[14px] flex flex-wrap gap-x-[28px] gap-y-[10px] items-center ${gated ? 'border-danger/45' : 'border-ink/10'}`}>
      <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">
        WORKUP · {workup.running ? 'RUNNING' : gated ? 'GATED' : 'DONE'}
      </span>
      {workup.steps.map((s) => (
        <span key={s.name} className={`inline-flex items-center gap-[7px] text-[12px] ${s.status === 'pending' ? 'text-ink-ghost' : 'text-ink-mute'}`} title={s.detail || ''}>
          <WorkupStepIcon status={s.status} />
          {WORKUP_STEP_LABEL[s.name] || s.name}
          {s.detail && (s.status === 'done' || s.status === 'skipped') && (
            <span className="text-[10px] font-mono text-ink-faint max-w-[250px] truncate inline-block align-bottom">({s.detail})</span>
          )}
        </span>
      ))}
      {gated && (
        <button onClick={onRunAnyway} disabled={busy}
          className="text-[9.5px] font-medium px-[9px] py-0.5 rounded-full border border-ink/22 text-ink-mute hover:text-ink disabled:opacity-50">
          Run anyway
        </button>
      )}
      {gated && gateReason && (
        <div className="w-full text-[12px] text-danger-ink">{gateReason}</div>
      )}
    </div>
  )
}

// Team box: link roster subs to this contract, auto-matched on NAICS + location.
function SubTeam({ noticeId, onToast, reloadNonce }) {
  const [data, setData] = useState(null)
  const [adding, setAdding] = useState(false)

  const load = () => apiGet(`/bids/${noticeId}/subs`).then(setData).catch((e) => onToast({ msg: e.message, error: true }))
  useEffect(() => { load() }, [noticeId, reloadNonce])
  if (!data) return null

  const link = async (sub_id) => {
    try { await apiPost(`/bids/${noticeId}/subs`, { sub_id }); setAdding(false); load() }
    catch (e) { onToast({ msg: e.message, error: true }) }
  }
  const unlink = async (sub_id) => {
    try { await apiDelete(`/bids/${noticeId}/subs/${sub_id}`); load() }
    catch (e) { onToast({ msg: e.message, error: true }) }
  }

  const MatchTags = ({ s }) => (
    <>
      {s.naics_match && <span className="text-[9px] font-mono px-1 rounded border border-ink/22 text-ink-mute" title="NAICS matches this contract">NAICS✓</span>}
      {s.state_match && <span className="text-[9px] font-mono px-1 rounded border border-ink/22 text-ink-mute" title="Location matches this contract">loc✓</span>}
    </>
  )

  return (
    <div>
      <div className="flex items-center justify-between">
        <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">TEAM — SUBS ON THIS BID</span>
        <button onClick={() => setAdding(!adding)} className="text-[10.5px] font-semibold px-3 py-1 rounded-full bg-ink text-paper">{adding ? '× close' : '+ add sub'}</button>
      </div>

      {data.linked.length === 0 && <p className="mt-3 text-ink-faint text-xs">No subs linked yet.</p>}
      <ul className="mt-3">
        {data.linked.map((s) => (
          <li key={s.id} className="flex items-center gap-2 text-[13px] py-[7px] border-b border-ink/8 last:border-b-0">
            <span className={SUB_STATUS_DOT[s.status]} title={s.status}>●</span>
            <Link to="/subs" className="text-ink hover:text-ink-mute">{s.company}</Link>
            <span className="font-mono text-[10px] text-ink-faint">{s.naics}</span>
            <MatchTags s={s} />
            <button onClick={() => unlink(s.id)} className="ml-auto text-ink-faint hover:text-danger-ink text-xs" title="Unlink">✕</button>
          </li>
        ))}
      </ul>

      {adding && (
        <div className="mt-3 border-t border-ink/10 pt-2 max-h-56 overflow-y-auto">
          <div className="text-[10px] tracking-[1.2px] text-ink-faint mb-1">PULL FROM ROSTER (BEST MATCHES FIRST)</div>
          {data.candidates.length === 0 && <p className="text-ink-faint text-xs">No more roster subs.</p>}
          {data.candidates.map((s) => (
            <button key={s.id} onClick={() => link(s.id)}
              className={`w-full flex items-center gap-2 text-left text-[13px] px-1.5 py-1 rounded-md hover:bg-ink/5 ${(s.naics_match || s.state_match) ? 'bg-ink/[0.04]' : ''}`}>
              <span className={SUB_STATUS_DOT[s.status]}>●</span>
              <span className="text-ink">{s.company}</span>
              <span className="font-mono text-[10px] text-ink-faint">{s.naics || '—'}</span>
              <MatchTags s={s} />
              <span className="ml-auto text-ink-mute text-xs">+ link</span>
            </button>
          ))}
        </div>
      )}
    </div>
  )
}

// The 8 Stage-1 disqualifiers from the Practice Bid Workflow
const TRIAGE_ITEMS = [
  ['notice_type', 'Notice type: Solicitation or Combined Synopsis/Solicitation'],
  ['set_aside', 'Set-aside: Total Small Business (FAR 19.5)'],
  ['naics_registered', 'NAICS in our registered list'],
  ['dollar_tier', 'Dollar tier: $15K–$100K (first-rep band)'],
  ['deadline_10d', 'Response deadline ≥ 10 days out'],
  ['no_bonding', 'No bonding requirement'],
  ['no_cmmc', 'No CMMC / facility clearance / ISO requirements'],
]

function useDebouncedSave(fn, delay = 600) {
  const t = useRef(null)
  return useCallback((...args) => {
    clearTimeout(t.current)
    t.current = setTimeout(() => fn(...args), delay)
  }, [fn, delay])
}

const FLAG_STYLE = {
  disqualifying: 'border-danger/45 text-danger-ink',
  review: 'border-accent/45 text-accent',
  // legacy severities (old parses)
  high: 'border-danger/45 text-danger-ink',
  medium: 'border-accent/45 text-accent',
  low: 'border-ink/16 text-ink-dim',
}
const fmtKB = (n) => (n == null ? '' : n < 1024 ? `${n} B` : `${Math.round(n / 1024)} KB`)

// A3: pull the leading number out of a key_numbers line (e.g. "~700 ft chain-link"
// -> 700, "21 trees" -> 21, "1,200 sq ft" -> 1200). Returns null when there's no
// clean leading quantity (skip the line). Handles ~, commas, and decimals.
function leadingQuantity(line) {
  const m = String(line).match(/^\s*[~≈]?\s*([\d,]+(?:\.\d+)?)/)
  if (!m) return null
  const n = parseFloat(m[1].replace(/,/g, ''))
  return Number.isFinite(n) && n > 0 ? n : null
}

// Site visit. A parse of only the PWS/SOW can't authoritatively say "no site
// visit" — the visit is frequently stated only in the SAM notice body or another
// attachment we didn't parse. So distinguish "a visit was found" from "nothing
// found in the parsed doc(s)" (known=false), and never render a bare "None".
function siteVisitInfo(sv) {
  if (typeof sv === 'string') {
    const t = sv.trim()
    // Old-shape strings that literally say none/n-a are also "not established".
    if (!t || /^(none|n\/?a|not\s+mentioned|no\s+site\s+visit)\b/i.test(t)) return { known: false }
    return { known: true, text: t }
  }
  if (sv && typeof sv === 'object' && sv.exists) {
    return { known: true, text: `${sv.mandatory ? 'MANDATORY' : 'Optional'}${sv.scheduled ? ` — ${sv.scheduled}` : ' — not scheduled'}` }
  }
  return { known: false }
}

// Resolve which site-visit source to show in the Send-after line. The SAM notice
// (authoritative, carries the RSVP deadline) wins; else fall back to what the
// parsed doc(s) found; else unknown -> prompt to check other docs.
function resolveSiteVisit(notice, parseSv) {
  if (notice && notice.status === 'found') {
    const m = notice.mandatory === true ? 'MANDATORY' : notice.mandatory === false ? 'Optional' : 'Site visit'
    return {
      known: true, mandatory: notice.mandatory === true, source: 'notice',
      text: `${m}${notice.date ? ` — ${notice.date}` : ''}`,
      rsvp_by: notice.rsvp_by || null,
      pasteText: `${m}${notice.date ? ` — ${notice.date}` : ''}`,
    }
  }
  const info = siteVisitInfo(parseSv)
  if (info.known) return { known: true, mandatory: /MANDATORY/.test(info.text), source: 'docs', text: info.text, rsvp_by: null, pasteText: info.text }
  return { known: false }
}

// Documents + on-demand SOW parse (Claude). Files organize into the contracts folder.
function Documents({ noticeId, onToast, reloadNonce, onSow }) {
  const [files, setFiles] = useState([])
  const [busy, setBusy] = useState(false)
  const [fetching, setFetching] = useState(false)
  const [parsing, setParsing] = useState(false)
  const [pasteOpen, setPasteOpen] = useState(false)
  const [pasteText, setPasteText] = useState('')
  const fileInput = useRef(null)

  const loadFiles = () => apiGet(`/bids/${noticeId}/files`).then(setFiles).catch(() => {})
  useEffect(() => { loadFiles() }, [noticeId, reloadNonce])

  const upload = async (e) => {
    const f = e.target.files?.[0]
    if (!f) return
    setBusy(true)
    try {
      const form = new FormData()
      form.append('file', f)
      form.append('kind', /sow|scope|statement/i.test(f.name) ? 'sow' : 'attachment')
      const res = await fetch(`/api/bids/${noticeId}/files`, { method: 'POST', body: form })
      if (!res.ok) throw new Error((await res.json()).detail || 'upload failed')
      onToast({ msg: `Uploaded ${f.name} → docs` })
      loadFiles()
    } catch (err) {
      onToast({ msg: err.message, error: true })
    } finally {
      setBusy(false)
      if (fileInput.current) fileInput.current.value = ''
    }
  }

  const removeFile = async (id, name) => {
    if (!window.confirm(`Delete "${name}" from the contracts folder?`)) return
    try { await apiDelete(`/bids/${noticeId}/files/${id}`); loadFiles() }
    catch (e) { onToast({ msg: e.message, error: true }) }
  }

  // Auto-download this notice's SAM attachments into the contracts folder (uses SAM quota).
  const fetchSamDocs = async () => {
    setFetching(true)
    try {
      const r = await apiPost(`/bids/${noticeId}/fetch-sam-docs`)
      if (r.links_found === 0) {
        onToast({ msg: 'No SAM attachments listed for this notice' })
      } else {
        const parts = [`${r.downloaded} downloaded`]
        if (r.skipped_existing) parts.push(`${r.skipped_existing} already had`)
        if (r.quota_hit) parts.push('quota hit — resume tomorrow')
        onToast({ msg: `SAM docs: ${parts.join(', ')} (${r.api_calls_used} calls)`, error: r.quota_hit })
      }
      loadFiles()
    } catch (e) {
      onToast({ msg: e.message, error: true })
    } finally {
      setFetching(false)
    }
  }

  const parse = async (body, label) => {
    setParsing(true)
    try {
      const r = await apiPost(`/bids/${noticeId}/parse-sow`, body)
      onSow(r)
      setPasteOpen(false); setPasteText('')
      onToast({ msg: `Parsed ${label} — ${r.parsed.red_flags.length} red flags` })
    } catch (e) {
      onToast({ msg: e.message, error: true })
    } finally {
      setParsing(false)
    }
  }

  return (
    <Card className="overflow-hidden">
      <div className="flex items-center justify-between px-6 py-4">
        <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">DOCUMENTS &amp; SOW PARSE</span>
        <div className="flex items-center gap-2">
          <input ref={fileInput} type="file" onChange={upload} className="hidden" id="file-up" />
          <button onClick={fetchSamDocs} disabled={fetching}
            title="Download this notice's SAM attachments into the contracts folder (uses SAM quota)"
            className="inline-flex items-center gap-[6px] text-[11px] font-medium px-[13px] py-[5px] rounded-full border border-ink/22 text-ink">
            <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3v12"></path><path d="m7 10 5 5 5-5"></path><path d="M5 21h14"></path></svg>
            {fetching ? 'Fetching…' : 'Fetch SAM docs'}
          </button>
          <button onClick={() => fileInput.current?.click()} disabled={busy}
            className="text-[11px] font-medium px-[13px] py-[5px] rounded-full border border-ink/22 text-ink">{busy ? 'Uploading…' : '+ Upload file'}</button>
          <button onClick={() => setPasteOpen(!pasteOpen)} className="text-[11px] font-medium px-[13px] py-[5px] rounded-full border border-ink/22 text-ink">Paste SOW</button>
        </div>
      </div>

      {/* File list */}
      {files.length > 0 && (
        <ul>
          {files.map((f) => (
            <li key={f.id} className="flex items-center gap-3 text-[13px] px-6 py-[9px] border-t border-ink/6">
              <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#6E6B64" strokeWidth="1.8" strokeLinejoin="round" className="shrink-0"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"></path><path d="M14 2v6h6"></path></svg>
              <a href={`/api/bids/${noticeId}/files/${f.id}/content`} target="_blank" rel="noreferrer"
                title="Preview in browser" className="text-[12.5px] font-[450] text-ink hover:text-ink-mute underline underline-offset-[3px] truncate max-w-[760px]">{f.filename}</a>
              <a href={`/api/bids/${noticeId}/files/${f.id}/content?download=true`} title="Download original file" className="shrink-0">
                <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="#6E6B64" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"><path d="M12 3v12"></path><path d="m7 10 5 5 5-5"></path><path d="M5 21h14"></path></svg>
              </a>
              <span className="text-[10.5px] font-mono text-ink-faint whitespace-nowrap">{fmtKB(f.size_bytes)}</span>
              <button onClick={() => parse({ file_ids: [f.id] }, f.filename)} disabled={parsing}
                className="inline-flex items-center gap-[5px] text-[9.5px] font-semibold tracking-[0.8px] px-[9px] py-0.5 rounded-full border border-ink/22 text-ink-mute">
                <svg width="9" height="9" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.2" strokeLinejoin="round"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"></path></svg>
                PARSE
              </button>
              <span className="flex-1" />
              <button onClick={() => removeFile(f.id, f.filename)} className="text-ink-faint hover:text-danger-ink text-xs">✕</button>
            </li>
          ))}
        </ul>
      )}
      {files.length === 0 && !pasteOpen && <p className="text-ink-faint text-xs px-6 py-3">No documents yet. Upload the SOW/attachments (PDF, DOCX, TXT) — they're saved to the contracts folder and parsed on demand.</p>}

      {pasteOpen && (
        <div className="px-6 py-3 space-y-2 border-t border-ink/6">
          <textarea value={pasteText} onChange={(e) => setPasteText(e.target.value)} rows={5} placeholder="Paste SOW text here…"
            className="w-full bg-paper border border-ink/22 rounded-md px-2 py-1.5 text-[13px] text-ink outline-none focus:border-ink/40" />
          <button onClick={() => parse({ text: pasteText }, 'pasted text')} disabled={parsing || !pasteText.trim()}
            className="text-[11px] px-3 py-1 rounded-full bg-ink text-paper disabled:opacity-40 font-semibold">{parsing ? 'Parsing…' : 'Parse pasted text'}</button>
        </div>
      )}
      {parsing && <div className="text-xs font-mono text-ink-dim animate-pulse px-6 py-2">Parsing with Claude… (a few seconds)</div>}
    </Card>
  )
}

// Parsed-brief row: ON THE CALL / SEND AFTER / (team + sub finder stacked over
// red flags). With a parse present the third column absolute-fills its cell so
// the call cards set the row height and the subs list scrolls inside it; the
// red-flags card sits beneath the subs card within that same height. Without a
// parse the subs card flows naturally on its own.
function ParsedBrief({ sow, noticeVisit, onToast, subsSlot }) {
  const p = sow?.parsed
  const pitch = p?.phone_pitch || null
  const questions = p?.capability_questions || []
  const whatItIs = p ? (p.what_it_is || p.scope_summary) : null
  const location = p ? (p.location || p.place_of_performance) : null
  const keyNumbers = p?.key_numbers?.length ? p.key_numbers : (p?.size_metrics ? [p.size_metrics] : [])
  const keyDates = p?.key_dates?.length ? p.key_dates
    : [p?.period_of_performance, p?.frequency_schedule].filter(Boolean)
  const subReq = p?.sub_requirements || null
  const sv = p ? resolveSiteVisit(noticeVisit, p.site_visit) : null
  const flags = p?.red_flags || []
  // Copy targets: the spoken call script, and the email/SMS detail.
  const callScriptText = [
    pitch,
    questions.length && '\nConfirm on the call:\n' + questions.map((q) => `• ${q}`).join('\n'),
  ].filter(Boolean).join('\n')
  const detailText = [
    location && `Location: ${location}`,
    keyNumbers.length && `Scope: ${keyNumbers.join(' · ')}`,
    keyDates.length && `Key dates: ${keyDates.join(' · ')}`,
    sv?.known && `Site visit: ${sv.pasteText}`,
    subReq && `Sub needs: ${subReq}`,
  ].filter(Boolean).join('\n')
  const Row = ({ label, children, accent }) => (
    <div className="flex gap-2 text-[12px] leading-relaxed">
      <span className="shrink-0 w-[84px] text-ink-dim">{label}</span>
      <span className={accent || 'text-ink-mute'}>{children}</span>
    </div>
  )
  return (
    <div className="grid grid-cols-1 md:grid-cols-3 gap-5 mt-5">
      {/* On the call: phone pitch + qualifying questions */}
      {p && (pitch || questions.length > 0) && (
      <Card className="p-[18px_20px]">
        <div className="flex items-center justify-between">
          <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">ON THE CALL</span>
          <button onClick={() => { navigator.clipboard?.writeText(callScriptText); onToast({ msg: 'Copied call script' }) }}
            className="text-[10.5px] font-medium px-3 py-1 rounded-full border border-ink/22 text-ink">Copy</button>
        </div>
        {pitch && (
          <blockquote className="mt-[13px] border-l-2 border-ink/25 pl-[14px] py-0.5 text-[12.5px] leading-[1.65] text-ink-mute">
            "{pitch}"
          </blockquote>
        )}
        {questions.length > 0 && (
          <>
            <div className="mt-4 text-[9.5px] font-semibold tracking-[1.8px] text-ink-dim">CAPABILITY CHECKLIST</div>
            <div className="mt-1.5">
              {questions.map((q, i) => (
                <div key={i} className="flex items-center gap-[9px] py-[5px]">
                  <span className="shrink-0 w-[13px] h-[13px] border border-ink/22 rounded-[4px]" aria-hidden="true" />
                  <span className="text-[12px] text-ink-dim">{q}</span>
                </div>
              ))}
            </div>
          </>
        )}
      </Card>
      )}

      {/* Send after the call: email/SMS reference detail */}
      {p && (
      <Card className="p-[18px_20px]">
        <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">SEND AFTER — EMAIL / SMS</span>
        {!pitch && whatItIs && <p className="mt-[14px] text-[13px] text-ink leading-snug">{whatItIs}</p>}
        <div className="mt-[14px] flex gap-[10px] items-start">
          <span className="shrink-0 text-[8.5px] font-semibold tracking-[1px] font-mono px-2 py-0.5 rounded-full border border-ink/20 text-ink-mute mt-0.5">EMAIL</span>
          <div className="flex-1 text-[12px] leading-[1.6] text-ink-dim">
            {location && <Row label="Location">{location}</Row>}
            {keyNumbers.length > 0 && <Row label="Scope">{keyNumbers.join(' · ')}</Row>}
            {keyDates.length > 0 && <Row label="Dates">{keyDates.join(' · ')}</Row>}
            <Row label="Site visit"
              accent={!sv.known ? 'text-accent font-semibold' : sv.mandatory ? 'text-accent font-semibold' : 'text-ink-mute'}>
              {sv.known
                ? <>{sv.text}{sv.rsvp_by ? <span className="text-accent"> · RSVP by {sv.rsvp_by}</span> : null}</>
                : 'Not mentioned — check other docs'}</Row>
            {subReq && <Row label="Sub needs">{subReq}</Row>}
            <button onClick={() => { navigator.clipboard?.writeText(detailText); onToast({ msg: 'Copied details' }) }}
              className="mt-1 text-ink underline underline-offset-[3px]">Copy</button>
          </div>
        </div>
      </Card>
      )}

      {/* Team + sub finder (scrolls) stacked over red flags, sharing the row height */}
      <div className={p ? 'relative min-h-[440px]' : ''}>
        <div className={p ? 'absolute inset-0 flex flex-col gap-5' : 'flex flex-col gap-5'}>
          <Card className="p-[18px_20px] flex-1 min-h-0 overflow-y-auto">
            {subsSlot}
          </Card>
          {p && (
          <Card className="p-[18px_20px] shrink-0 max-h-[45%] overflow-y-auto">
            <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">RED FLAGS ({flags.length})</span>
            {flags.length === 0 ? (
              <div className="mt-[15px] flex gap-[11px] items-start">
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#ECEAE4" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="shrink-0 mt-0.5"><circle cx="12" cy="12" r="9"></circle><path d="M8.5 12.5l2.5 2.5 4.5-5"></path></svg>
                <div>
                  <div className="text-[13px] font-medium text-ink">Clear to bid</div>
                  <div className="mt-1 text-[11.5px] leading-[1.55] text-ink-faint">No red flags detected in the SOW parse.</div>
                </div>
              </div>
            ) : (
              <ul className="mt-3 space-y-1.5">
                {flags.map((f, i) => {
                  const level = f.level || f.severity || 'review'
                  const issue = f.issue || f.category || ''
                  const why = f.why || f.detail || ''
                  return (
                    <li key={i} className={`text-[12px] rounded-md px-2 py-1.5 border ${FLAG_STYLE[level] || FLAG_STYLE.review}`}>
                      <span className="font-semibold uppercase text-[10px] mr-1.5">{level}{issue ? ` · ${issue}` : ''}</span>{why}
                    </li>
                  )
                })}
              </ul>
            )}
            <div className="mt-4 text-[10px] font-mono text-ink-faint">parsed {sow.source_file} · {fmtDateTime(sow.parsed_at)}</div>
          </Card>
          )}
        </div>
      </div>
    </div>
  )
}

// AI subcontractor finder — Google Places discovery + Claude fit-rank + SAM vet.
// Sources LOCAL non-federal firms to cold-call; phone-first (pairs with phone_pitch).
function SubFinder({ noticeId, naics, onToast, reloadNonce }) {
  const [cands, setCands] = useState(null)   // null = loading, [] = none yet
  const [busy, setBusy] = useState(false)
  const [moreBusy, setMoreBusy] = useState(false)
  const [done, setDone] = useState({})       // candidate id (or index fallback) -> 'added' | 'linked'
  const [loc, setLoc] = useState('')         // location override (when SAM has none)
  const [note, setNote] = useState(null)     // needs-location prompt

  useEffect(() => {
    apiGet(`/bids/${noticeId}/find-subs`).then((r) => setCands(r.candidates || [])).catch(() => setCands([]))
  }, [noticeId, reloadNonce])

  const search = async (refresh) => {
    setBusy(true); setNote(null)
    try {
      const params = new URLSearchParams()
      if (refresh) params.set('refresh', 'true')
      if (loc.trim()) params.set('location', loc.trim())
      const qs = params.toString()
      const r = await apiPost(`/bids/${noticeId}/find-subs${qs ? `?${qs}` : ''}`)
      if (r.needs_location) { setNote(r.message); setCands([]); return }
      setCands(r.candidates || [])
      setDone({})
      if (!r.cached) onToast({ msg: `Found ${r.candidates.length} near ${r.location || loc.trim()}${r.ranked_by_ai ? ' · AI-ranked' : ''}` })
    } catch (e) { onToast({ msg: e.message, error: true }) }
    finally { setBusy(false) }
  }

  // "Find 5 more" — APPENDS beyond the cached list (keeps existing rows/ranks),
  // deduped server-side by company name. Does not disturb `done`/existing rows.
  const findMore = async () => {
    setMoreBusy(true); setNote(null)
    try {
      const params = new URLSearchParams({ more: 'true' })
      if (loc.trim()) params.set('location', loc.trim())
      const r = await apiPost(`/bids/${noticeId}/find-subs?${params.toString()}`)
      if (r.needs_location) { setNote(r.message); return }
      setCands(r.candidates || [])
      onToast({ msg: r.added ? `Found ${r.added} more near ${r.location || loc.trim()}` : 'No new candidates found beyond the current list' })
    } catch (e) { onToast({ msg: e.message, error: true }) }
    finally { setMoreBusy(false) }
  }

  const addSub = async (c, key, alsoLink) => {
    try {
      const sub = await apiPost('/subs', {
        company: c.name, naics: naics || null, phone: c.phone,
        location: [c.city, c.state].filter(Boolean).join(', ') || null,
        state: c.state || null, status: 'identified',
        notes: c.why_fit ? `Found via Places finder: ${c.why_fit}` : 'Found via Places finder',
      })
      if (alsoLink) {
        await apiPost(`/bids/${noticeId}/subs`, { sub_id: sub.id })
        setDone((s) => ({ ...s, [key]: 'linked' }))
        onToast({ msg: `Added ${c.name} + linked to this bid` })
      } else {
        setDone((s) => ({ ...s, [key]: 'added' }))
        onToast({ msg: `Added ${c.name} to subs` })
      }
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }

  // "Contacted" check-off — dims the row + notes the date so the operator never double-calls.
  const toggleContacted = async (c, key) => {
    try {
      const updated = await apiPatch(`/bids/${noticeId}/sub-candidates/${c.id}`, { contacted: !c.contacted_at })
      setCands((prev) => (prev || []).map((x) => (x.id === c.id ? updated : x)))
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }

  return (
    <div className="mt-4 pt-4 border-t border-ink/10">
      <span className="text-[9.5px] font-semibold tracking-[1.8px] text-ink-faint"
        title="AI subcontractor finder — Google Places discovery, Claude fit-rank, SAM vetting">AI SUB FINDER</span>
      <div className="mt-[11px] mb-3 flex gap-2">
        <input value={loc} onChange={(e) => setLoc(e.target.value)}
          onKeyDown={(e) => { if (e.key === 'Enter') search(true) }}
          placeholder="location e.g. Roanoke, VA"
          title="Override the search location (use when SAM has no place of performance)"
          className="flex-1 min-w-0 h-8 px-[13px] rounded-full border border-ink/14 text-[11.5px] font-mono text-ink-mute bg-transparent outline-none focus:border-ink/30 placeholder:text-ink-ghost" />
        <button onClick={() => search(cands && cands.length > 0)} disabled={busy || moreBusy}
          className="inline-flex items-center h-8 px-[15px] rounded-full bg-ink text-paper text-[11px] font-semibold disabled:opacity-40 shrink-0">
          {busy ? 'Searching…' : (cands && cands.length > 0 ? 'Re-search' : 'Search')}
        </button>
      </div>
      {note && <p className="text-accent text-xs mb-2">{note}</p>}
      {cands === null && <p className="text-ink-faint text-xs">Loading…</p>}
      {cands && cands.length === 0 && !busy && (
        <p className="text-ink-faint text-xs">No candidates yet — click "Search" to find local companies for this contract's trade + place of performance.</p>
      )}
      <ul>
        {(cands || []).map((c, i) => {
          const key = c.id ?? i
          const contacted = !!c.contacted_at
          return (
          <li key={key} className={`flex items-center gap-3 py-[11px] border-b border-ink/6 ${contacted ? 'opacity-50' : ''}`}>
            <div className="flex-1 min-w-0">
              <div className="text-[12.5px] font-medium text-ink flex items-center gap-2 flex-wrap">
                {c.name}
                {c.city && <span className="text-ink-faint font-normal text-[11px]">{c.city}{c.state ? `, ${c.state}` : ''}</span>}
                {c.excluded === true && <span className="text-[10px] font-mono px-1.5 rounded-full border border-danger/45 text-danger-ink" title="On the SAM exclusions list — do not use">EXCLUDED</span>}
                {c.in_sam === true && c.excluded === false && <span className="text-[10px] font-mono px-1.5 rounded-full border border-ink/22 text-ink-mute" title="Federally registered in SAM, not excluded">SAM ✓</span>}
                {c.in_sam === false && <span className="text-[10px] font-mono px-1.5 rounded-full border border-ink/16 text-ink-faint" title="Not federally registered (typical for a local firm)">not in SAM</span>}
              </div>
              <div className="mt-[3px] text-[10px] font-mono text-ink-faint flex items-center gap-2 flex-wrap">
                {c.phone && <a href={`tel:${c.phone}`} className="text-ink-mute hover:text-ink">{c.phone}</a>}
                {c.rating != null && <span>{c.rating} ★ ({c.rating_count || 0})</span>}
                {c.website && <a href={c.website} target="_blank" rel="noreferrer" className="hover:text-ink-mute">website ↗</a>}
                {contacted && <span>contacted {fmtDate(c.contacted_at)}</span>}
              </div>
              {c.why_fit && <div className="text-ink-dim text-[12px] mt-1">{c.why_fit}</div>}
              <div className="flex items-center gap-2 mt-[7px]">
                {done[key] ? (
                  <span className="text-[11px] text-ink-mute">{done[key] === 'linked' ? '✓ added + linked to bid' : '✓ added to subs'}</span>
                ) : (
                  <>
                    <button onClick={() => addSub(c, key, false)} className="text-[10px] font-medium px-2 py-0.5 rounded-full border border-ink/22 text-ink-mute">+ Add to subs</button>
                    <button onClick={() => addSub(c, key, true)} disabled={c.excluded === true}
                      className="text-[10px] font-medium px-2 py-0.5 rounded-full border border-ink/22 text-ink disabled:opacity-40">+ Add &amp; link to bid</button>
                  </>
                )}
              </div>
            </div>
            <div className="flex flex-col items-center gap-[3px] shrink-0">
              <button onClick={() => toggleContacted(c, key)}
                title={contacted ? 'Mark as not contacted' : 'Mark as contacted'}
                className={`w-4 h-4 rounded-full border flex items-center justify-center text-[9px] font-bold ${contacted ? 'border-ink/30 bg-ink text-paper' : 'border-ink/30 bg-transparent text-transparent'}`}>
                ✓
              </button>
              <span className="text-[8px] tracking-[0.8px] text-ink-faint">CONTACTED</span>
            </div>
          </li>
          )
        })}
      </ul>
      {cands && cands.length > 0 && (
        <button onClick={findMore} disabled={busy || moreBusy}
          className="mt-3 text-[11.5px] font-medium text-ink-mute underline underline-offset-[3px] hover:text-ink disabled:opacity-40">
          {moreBusy ? 'Finding more…' : 'Find 5 more'}
        </button>
      )}
    </div>
  )
}

export default function BidWorkspace() {
  const { noticeId } = useParams()
  const [bid, setBid] = useState(null)
  const [triage, setTriage] = useState({})
  const [pricingIn, setPricingIn] = useState({ sub_quote: '', insurance_pct: 1.5, unison_fee_pct: 0, margin_pct: 20 })
  const [calc, setCalc] = useState(null)
  const [notes, setNotes] = useState('')
  const [comps, setComps] = useState(null)
  const [fetchingComps, setFetchingComps] = useState(false)
  const [toast, setToast] = useState(null)
  const [saved, setSaved] = useState(true)

  const loadBid = useCallback((hydrate = false) => {
    return apiGet(`/bids/${noticeId}`).then((b) => {
      setBid(b)
      if (hydrate) {
        setTriage(b.triage || {})
        const p = b.pricing || {}
        setPricingIn({
          sub_quote: p.sub_quote ?? '',
          insurance_pct: p.insurance_pct ?? 1.5,
          unison_fee_pct: p.unison_fee_pct ?? 0,
          margin_pct: p.margin_pct ?? 20,
        })
        setNotes(p.notes ?? '')
        if (b.comps && b.comps.comps) setComps(b.comps)
      }
    }).catch((e) => setToast({ msg: e.message, error: true }))
  }, [noticeId])

  useEffect(() => { loadBid(true) }, [loadBid])

  // SOW parse (for pricing scope-quantity hints); refetched on workup completion.
  const [parse, setParse] = useState(null)

  const save = useCallback((patch) => {
    setSaved(false)
    apiPut(`/bids/${noticeId}`, patch).then(() => setSaved(true)).catch((e) => setToast({ msg: e.message, error: true }))
  }, [noticeId])
  const debouncedSave = useDebouncedSave(save)

  // live pricing recompute
  useEffect(() => {
    const q = parseFloat(pricingIn.sub_quote)
    if (!q || q <= 0) { setCalc(null); return }
    const body = {
      sub_quote: q,
      insurance_pct: parseFloat(pricingIn.insurance_pct) || 0,
      unison_fee_pct: parseFloat(pricingIn.unison_fee_pct) || 0,
      margin_pct: parseFloat(pricingIn.margin_pct) || 0,
      notice_id: noticeId,
    }
    const t = setTimeout(() => apiPost('/pricing/calc', body).then(setCalc).catch(() => {}), 350)
    return () => clearTimeout(t)
  }, [pricingIn, noticeId])

  const setTriageItem = (key, val) => {
    const next = { ...triage, [key]: val }
    setTriage(next)
    save({ triage: next })
  }

  const setPricingField = (key, val) => {
    const next = { ...pricingIn, [key]: val }
    setPricingIn(next)
    debouncedSave({ pricing: { ...next, notes, sub_quote: parseFloat(next.sub_quote) || null } })
  }

  const setNotesVal = (val) => {
    setNotes(val)
    debouncedSave({ pricing: { ...pricingIn, sub_quote: parseFloat(pricingIn.sub_quote) || null, notes: val } })
  }

  const fetchComps = async () => {
    setFetchingComps(true)
    try {
      const r = await apiPost(`/bids/${noticeId}/comps`)
      setComps(r)
      if (r.errors?.length) setToast({ msg: `Comps fetched with warnings:\n${r.errors.join('\n')}` })
    } catch (e) {
      setToast({ msg: e.message, error: true })
    } finally {
      setFetchingComps(false)
    }
  }

  // ---- One-button workup: fire, poll every 2s, refresh everything when done ----
  const [workup, setWorkup] = useState(null)      // last run state {steps, running, gated, ...}
  const [workupBusy, setWorkupBusy] = useState(false)
  const [reloadNonce, setReloadNonce] = useState(0)  // bump -> children re-fetch
  const pollRef = useRef(null)

  // Full sow envelope {parsed, source_file, parsed_at} — drives the parsed-brief
  // row; `parse` (just the parsed dict) drives pricing hints. Both update together,
  // from this fetch and from a manual PARSE in Documents (via onSow, no refetch lag).
  const [sow, setSow] = useState(null)
  useEffect(() => {
    apiGet(`/bids/${noticeId}/sow`)
      .then((d) => { setParse(d.parsed || null); setSow(d.parsed ? d : null) })
      .catch(() => {})
  }, [noticeId, reloadNonce])
  const onSow = useCallback((r) => { setSow(r?.parsed ? r : null); setParse(r?.parsed || null) }, [])

  useEffect(() => {
    // Load any prior run once, and resume polling if it's still running.
    apiGet(`/bids/${noticeId}/workup`).then((r) => {
      setWorkup(r)
      if (r.running) startPolling()
    }).catch(() => {})
    return () => clearTimeout(pollRef.current)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [noticeId])

  const refreshAll = useCallback(() => {
    loadBid(true)              // parse card feeds off bid? no — reload bid (triage/comps)
    setReloadNonce((n) => n + 1)  // Documents (parse), SubFinder, SubTeam re-fetch
  }, [loadBid])

  const startPolling = useCallback(() => {
    clearTimeout(pollRef.current)
    const tick = async () => {
      try {
        const r = await apiGet(`/bids/${noticeId}/workup`)
        setWorkup(r)
        if (r.running) {
          pollRef.current = setTimeout(tick, 2000)
        } else {
          setWorkupBusy(false)
          refreshAll()
          const errored = (r.steps || []).find((s) => s.status === 'error')
          if (r.gated) setToast({ msg: 'Workup gated — a disqualifier stopped the run. Review, then Run anyway if you still want to proceed.', error: true })
          else if (errored) setToast({ msg: `Workup stopped at ${errored.name}: ${errored.detail || 'error'}`, error: true })
          else setToast({ msg: 'Full workup complete ✓' })
        }
      } catch {
        pollRef.current = setTimeout(tick, 2000)
      }
    }
    pollRef.current = setTimeout(tick, 2000)
  }, [noticeId, refreshAll])

  const runWorkup = async (opts = {}) => {
    setWorkupBusy(true)
    try {
      const r = await apiPost(`/bids/${noticeId}/workup`, {
        force: !!opts.force, force_past_gate: !!opts.forcePastGate,
      })
      setWorkup(r)
      if (r.running) startPolling()
      else { setWorkupBusy(false); refreshAll() }
    } catch (e) {
      setWorkupBusy(false)
      setToast({ msg: e.message, error: true })
    }
  }

  if (!bid) return <div className="px-11 pt-[34px] text-ink-dim text-sm">Loading…</div>
  const opp = bid.opportunity
  const passCount = TRIAGE_ITEMS.filter(([k]) => triage[k] === true).length
  const failCount = TRIAGE_ITEMS.filter(([k]) => triage[k] === false).length
  const autoKeys = new Set(Array.isArray(triage._auto) ? triage._auto : [])
  const anchor = comps?.anchor

  // Manual DQ — available unless the contract already left the active pipeline.
  const canDq = !['dq', 'won', 'lost'].includes(opp.stage)
  const moveToDq = async () => {
    if (!window.confirm(`Move "${opp.title}" to DQ?`)) return
    const reason = window.prompt('Reason for DQ (optional):', '') || 'manual DQ from workspace'
    try {
      const updated = await apiPatch(`/opportunities/${noticeId}`, { stage: 'dq', dq_reason: reason })
      setBid((b) => ({ ...b, opportunity: updated }))
      setToast({ msg: `Moved to DQ — ${reason}` })
    } catch (e) { setToast({ msg: e.message, error: true }) }
  }

  return (
    <div className="px-11 pb-12">
      <div className="flex items-end justify-between gap-6 pt-8">
        <div className="min-w-0">
          <div className="text-[26px] font-[400] tracking-[-0.4px] leading-[1.2]">{opp.title}</div>
          <div className="mt-2 text-[10px] font-mono tracking-[0.4px] text-ink-faint">{opp.agency}</div>
        </div>
        <div className="flex items-center gap-[10px] shrink-0">
          <button onClick={() => runWorkup()} disabled={workupBusy || workup?.running}
            title="Run the whole workup: fetch docs → parse SOW → auto-fill triage → comps → find subs"
            className="inline-flex items-center gap-[7px] h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold disabled:opacity-50">
            <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinejoin="round"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"></path></svg>
            {(workupBusy || workup?.running) ? 'Working…' : 'Full workup'}
          </button>
          {canDq && (
            <button onClick={moveToDq}
              title="Disqualify this contract — moves it out of the active pipeline"
              className="inline-flex items-center gap-[7px] h-9 px-[17px] rounded-full border border-danger/50 text-[12.5px] font-medium text-danger-ink">
              <svg width="11" height="11" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round"><path d="M18 6 6 18"></path><path d="m6 6 12 12"></path></svg>
              Move to DQ
            </button>
          )}
          <span className={`text-[11px] font-mono ${saved ? 'text-ink-ghost' : 'text-ink-dim'}`}>{saved ? 'saved' : 'saving…'}</span>
        </div>
      </div>

      <div className="mt-6">
        <WorkupPanel workup={workup} onRunAnyway={() => runWorkup({ forcePastGate: true })} busy={workupBusy} />
      </div>

      {['submitted', 'won', 'lost'].includes(opp.stage) && (
        <div className="mt-5">
          <PostSubmission bid={bid} noticeId={noticeId} onToast={setToast} onReload={() => loadBid(false)} />
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-[360px_minmax(0,1fr)_400px] gap-5 mt-5 items-start">
        {/* Column A: facts + triage */}
        <div className="space-y-5">
          <Card className="p-[18px_20px]">
            <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">OPPORTUNITY FACTS</span>
            <div className="grid grid-cols-[92px_1fr] gap-x-3 gap-y-[11px] mt-[15px] text-[12.5px] items-baseline">
              <span className="text-ink-faint text-[11.5px]">NAICS</span><span className="font-mono text-xs">{opp.naics || '—'} {opp.psc ? `· PSC ${opp.psc}` : ''}</span>
              <span className="text-ink-faint text-[11.5px]">Set-aside</span><span className="text-ink">{opp.set_aside || '—'}</span>
              <span className="text-ink-faint text-[11.5px]">Notice type</span><span className="flex items-center gap-2 text-ink">{opp.notice_type || '—'} <InstrumentBadge type={opp.instrument_type} /></span>
              <span className="text-ink-faint text-[11.5px]">Posted</span><span className="font-mono text-xs">{fmtDate(opp.posted_date)}</span>
              <span className="text-ink-faint text-[11.5px]">Deadline</span><span className="flex items-center gap-2 font-mono text-xs">{fmtDateTime(opp.response_deadline)} <Countdown deadline={opp.response_deadline} /></span>
              <span className="text-ink-faint text-[11.5px]">PoP</span><span className="text-ink">{opp.place_of_performance || '—'}</span>
              <span className="text-ink-faint text-[11.5px]">Tier</span><span><TierBadge tier={opp.tier} /></span>
              <span className="text-ink-faint text-[11.5px]">Stage</span><span className="font-mono text-xs font-semibold text-ink">{opp.stage?.toUpperCase()}{opp.dq_reason ? ` — ${opp.dq_reason}` : ''}</span>
            </div>
            <div className="mt-[13px] flex flex-wrap gap-[7px]">
              <SiteVisitChip visit={opp.site_visit} />
              <FlagChips flags={opp.flags} />
            </div>
            <a href={opp.sam_url} target="_blank" rel="noreferrer" className="inline-block text-[12px] font-medium text-ink hover:text-ink-mute underline underline-offset-[3px] mt-[14px]">Open on SAM.gov ↗</a>
          </Card>

          <Card className="p-[18px_20px]">
            <div className="flex items-baseline justify-between">
              <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">TRIAGE — {TRIAGE_ITEMS.length} DISQUALIFIERS</span>
              <span className="text-[10px] font-mono text-ink-faint">{passCount} pass · {failCount} fail</span>
            </div>
            <div className="mt-2">
              {TRIAGE_ITEMS.map(([key, label]) => (
                <div key={key} className="flex gap-[9px] items-start py-2 border-b border-ink/6 last:border-b-0">
                  <button
                    onClick={() => setTriageItem(key, triage[key] === true ? null : true)}
                    className={`shrink-0 w-4 h-4 rounded-[4px] border flex items-center justify-center text-[10px] font-bold mt-px ${triage[key] === true ? 'bg-ink border-ink text-paper' : 'border-ink/25 bg-transparent text-transparent'}`}
                  >✓</button>
                  <button
                    onClick={() => setTriageItem(key, triage[key] === false ? null : false)}
                    className={`shrink-0 w-4 h-4 rounded-[4px] border flex items-center justify-center text-[9px] mt-px ${triage[key] === false ? 'border-danger/60 text-danger-ink' : 'border-ink/14 text-ink-faint'}`}
                  >✕</button>
                  <span className={`flex-1 text-[12px] leading-[1.45] ${triage[key] === false ? 'text-danger-ink' : triage[key] === true ? 'text-ink-mute' : 'text-ink-dim'}`}>{label}</span>
                  {autoKeys.has(key) && (
                    <span className="shrink-0 text-[8.5px] font-semibold tracking-[1px] font-mono px-[7px] py-0.5 rounded-full border border-ink/16 text-ink-faint mt-0.5">AUTO</span>
                  )}
                </div>
              ))}
            </div>
            {failCount > 0 && <div className="mt-3 text-xs text-danger-ink">{failCount} disqualifier(s) failing — DQ candidate.</div>}
          </Card>

        </div>

        {/* Column B: pricing */}
        <Card className="p-[20px_22px] min-w-0">
          <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">PRICING WATERFALL</span>
          <label className="block text-[13px] mt-4">
            <span className="text-ink-dim">Sub quote ($)</span>
            <input
              type="number" value={pricingIn.sub_quote}
              onChange={(e) => setPricingField('sub_quote', e.target.value)}
              placeholder="e.g. 40000"
              className="mt-2 w-full bg-transparent border border-ink/14 rounded-lg px-[14px] py-[10px] text-[12px] font-mono text-ink outline-none focus:border-ink/40 placeholder:text-ink-ghost"
            />
          </label>
          {[
            ['insurance_pct', 'Insurance %', 0, 10, 0.1],
            ['unison_fee_pct', 'Unison/FedBid fee %', 0, 6, 0.5],
            ['margin_pct', 'Triton margin %', 0, 40, 1],
          ].map(([key, label, min, max, step]) => {
            // Filled-track minimal slider per the spec: 3px hairline track, the
            // covered portion in ink, 12px round ink thumb. Purely presentational.
            const pct = Math.min(100, Math.max(0, (((parseFloat(pricingIn[key]) || 0) - min) / (max - min)) * 100))
            return (
              <label key={key} className="block text-[13px] mt-[18px]">
                <span className="flex justify-between items-baseline"><span className="text-[12.5px] text-ink-dim">{label}</span><span className="text-[12.5px] font-mono text-ink">{pricingIn[key]}%</span></span>
                <input
                  type="range" min={min} max={max} step={step} value={pricingIn[key]}
                  onChange={(e) => setPricingField(key, e.target.value)}
                  style={{ background: `linear-gradient(to right, #ECEAE4 ${pct}%, rgba(236,234,228,0.12) ${pct}%)` }}
                  className="w-full mt-[11px] h-[3px] rounded-full appearance-none cursor-pointer outline-none
                    [&::-webkit-slider-thumb]:appearance-none [&::-webkit-slider-thumb]:w-3 [&::-webkit-slider-thumb]:h-3 [&::-webkit-slider-thumb]:rounded-full [&::-webkit-slider-thumb]:bg-ink
                    [&::-moz-range-thumb]:w-3 [&::-moz-range-thumb]:h-3 [&::-moz-range-thumb]:rounded-full [&::-moz-range-thumb]:bg-ink [&::-moz-range-thumb]:border-0"
                />
              </label>
            )
          })}

          {calc && (
            <div className="mt-5 border-t border-ink/10 pt-4 space-y-[7px]">
              {calc.waterfall.map((l, i) => (
                <div key={i} className="flex justify-between text-[13px]">
                  <span className="text-ink-dim">{l.label}</span>
                  <span className="font-mono text-ink-mute">{fmtMoney(l.running)}</span>
                </div>
              ))}
              <div className="flex justify-between pt-2 border-t border-ink/10 font-semibold">
                <span className="text-ink">Bid price</span>
                <span className="font-mono text-ink text-lg">{fmtMoney(calc.bid_price)}</span>
              </div>
              <div className="flex justify-between text-[12px] text-ink-faint">
                <span>Gross margin</span><span className="font-mono">{fmtMoney(calc.gross_margin)}</span>
              </div>
              {calc.warnings.map((w, i) => (
                <div key={i} className="text-[11px] leading-[1.5] text-accent border border-accent/40 rounded-md px-2.5 py-1.5">{w}</div>
              ))}
            </div>
          )}

          {anchor?.anchor && (
            <div className="mt-5 border-t border-ink/10 pt-4 text-[13px] space-y-1.5">
              <div className="flex justify-between items-baseline">
                <span className="text-ink-dim">Comp anchor ({anchor.basis})</span>
                <span className="font-mono font-semibold text-[13px] text-ink">{fmtMoney(anchor.anchor)}</span>
              </div>
              {anchor.low != null && (
                <div className="flex justify-between items-baseline text-[11px] text-ink-faint">
                  <span>range of the {anchor.n}</span>
                  <span className="font-mono">{fmtMoney(anchor.low)} – {fmtMoney(anchor.high)}</span>
                </div>
              )}
              <div className="flex justify-between items-baseline pt-1"><span className="text-[13.5px] font-semibold text-ink">Suggested bid (95%)</span><span className="font-mono font-semibold text-[21px] tracking-[-0.5px] text-ink">{fmtMoney(anchor.suggested_bid)}</span></div>
              {anchor.confidence && (
                <div className="text-[10.5px] text-ink-faint">
                  match confidence: <span className={anchor.confidence === 'high' ? 'text-ink font-semibold' : anchor.confidence === 'medium' ? 'text-ink-mute font-semibold' : 'text-ink-faint'}>{anchor.confidence}</span>
                  {' '}· ★ rows below fed the average
                </div>
              )}
            </div>
          )}

          {/* A3: scope quantities from the SOW parse + implied unit prices */}
          {(() => {
            const kn = parse?.key_numbers?.length ? parse.key_numbers
              : (parse?.size_metrics ? [parse.size_metrics] : [])
            const lines = kn
              .map((line) => ({ line, qty: leadingQuantity(line) }))
              .filter((x) => x.qty != null)
            if (lines.length === 0) return null
            const quote = parseFloat(pricingIn.sub_quote)
            const haveQuote = quote > 0
            return (
              <div className="mt-5 border-t border-ink/10 pt-4">
                <div className="text-[9.5px] font-semibold tracking-[1.8px] text-ink-dim">SCOPE QUANTITIES</div>
                <div className="mt-2">
                  {lines.map(({ line, qty }, i) => (
                    <div key={i} className="flex justify-between items-baseline gap-2 text-[12px] py-[2.5px] min-w-0">
                      <span className="text-ink-mute truncate min-w-0" title={line}>{line}</span>
                      {haveQuote && (
                        <span className="font-mono text-ink whitespace-nowrap shrink-0">
                          ≈ {fmtMoney(quote / qty)}/unit
                        </span>
                      )}
                    </div>
                  ))}
                </div>
                {!haveQuote && (
                  <div className="mt-2 text-[11px] text-ink-faint">Enter a sub quote to see implied unit prices.</div>
                )}
              </div>
            )
          })()}
        </Card>

        {/* Column C: comps + notes */}
        <div className="space-y-5">
          <Card className="p-[18px_20px]">
            <div className="flex items-center justify-between">
              <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">COMPARABLE AWARDS</span>
              <button
                onClick={fetchComps} disabled={fetchingComps}
                className="text-[10.5px] font-medium px-3 py-1 rounded-full border border-ink/22 text-ink disabled:opacity-50"
              >
                {fetchingComps ? 'Fetching…' : 'Fetch comps'}
              </button>
            </div>
            {!comps && <p className="mt-3 text-ink-faint text-xs">No comps yet — pulls USAspending + FPDS by NAICS/state, persists to the benchmark DB.</p>}
            {comps && (
              <div className="mt-1 max-h-96 overflow-y-auto">
                {comps.comps.map((c, i) => {
                  const isContrib = c.is_contributor
                  return (
                    <div key={i} className="flex gap-3 py-[13px] border-b border-ink/6 last:border-b-0">
                      <div className="flex-1 min-w-0">
                        <div className="text-[12.5px] font-semibold text-ink">
                          {isContrib && <span className="mr-1" title={(c.sim_reasons || []).join(', ')}>★</span>}
                          {c.url
                            ? <a href={c.url} target="_blank" rel="noreferrer" className="hover:text-ink-mute underline underline-offset-[3px] decoration-ink/30" title="Open award record">{c.recipient || '(award)'}</a>
                            : (c.recipient || '—')}
                        </div>
                        {isContrib && c.sim_reasons?.length > 0 && (
                          <div className="mt-1 text-[10px] leading-[1.55] text-ink-faint">{c.sim_reasons.join(', ')}</div>
                        )}
                        <div className="mt-1 text-[10.5px] text-ink-dim truncate" title={c.agency}>{c.agency || '—'}</div>
                      </div>
                      <div className="flex flex-col items-end gap-1.5 shrink-0">
                        <span className="text-[13px] font-semibold font-mono text-ink">{fmtMoney(c.amount)}</span>
                        <span className="text-[8.5px] font-semibold tracking-[0.8px] font-mono px-[7px] py-0.5 rounded-full border border-ink/20 text-ink-dim">{c.source === 'usaspending' ? 'USAsp' : 'FPDS'}</span>
                        {c.url && <a href={c.url} target="_blank" rel="noreferrer" className="text-ink-faint hover:text-ink-mute text-[10px]" title="Open award record">↗</a>}
                      </div>
                    </div>
                  )
                })}
              </div>
            )}
          </Card>

          <Card className="p-[18px_20px]">
            <span className="text-[10px] font-semibold tracking-[1.8px] text-ink-dim">NOTES</span>
            <textarea
              value={notes}
              onChange={(e) => setNotesVal(e.target.value)}
              rows={6}
              placeholder="Sub conversations, pricing rationale, CO contact notes…"
              className="mt-3 w-full bg-transparent border border-ink/14 rounded-lg px-[14px] py-3 text-[12px] text-ink outline-none focus:border-ink/40 resize-y placeholder:text-ink-ghost"
            />
          </Card>
        </div>
      </div>

      <ParsedBrief sow={sow} noticeVisit={opp.site_visit} onToast={setToast}
        subsSlot={(
          <>
            <SubTeam noticeId={noticeId} onToast={setToast} reloadNonce={reloadNonce} />
            <SubFinder noticeId={noticeId} naics={bid?.opportunity?.naics} onToast={setToast} reloadNonce={reloadNonce} />
          </>
        )} />

      <div className="mt-5">
        <Documents noticeId={noticeId} onToast={setToast} reloadNonce={reloadNonce} onSow={onSow} />
      </div>

      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}
