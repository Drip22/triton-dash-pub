import { useEffect, useState } from 'react'
import { apiGet, apiPost, apiPut, apiDelete } from '../api'
import { Card } from '../components'

const NAICS_PRESETS = [
  ['561720', 'Janitorial'],
  ['561730', 'Landscaping'],
  ['561210', 'Facilities Support'],
  ['561499', 'Business Support'],
  ['561990', 'Other Support Svcs'],
  ['541611', 'Mgmt Consulting'],
  ['562112', 'Haz Waste'],
  ['722310', 'Food Service'],
]
const STATE_PRESETS = ['CA', 'NV', 'AZ', 'OR', 'WA']
const SET_ASIDES = [
  ['SBA', 'Total Small Business'],
  ['', 'Any (incl. unrestricted)'],
  ['8A', '8(a)'],
  ['SDVOSBC', 'SDVOSB'],
  ['WOSB', 'WOSB'],
  ['HZC', 'HUBZone'],
]

const estimate = (cfg) =>
  cfg.naics_codes.length * cfg.notice_types.length * Math.max(cfg.states.length, 1)

// Shared scan state + actions. onScanned() refreshes the parent page after a scan.
export function useScan(onScanned, setToast) {
  const [showFilters, setShowFilters] = useState(false)
  const [scanning, setScanning] = useState(false)
  const [estCalls, setEstCalls] = useState(null)

  useEffect(() => { apiGet('/scan-config').then((c) => setEstCalls(c.estimated_calls)).catch(() => {}) }, [])

  const runScan = async () => {
    setScanning(true)
    try {
      const r = await apiPost('/scan')
      setToast({
        msg: `Scan complete: ${r.new} new (${r.fetched} fetched, ${r.filtered_out} filtered out, ${r.classified} classified) · ${r.api_calls_used} API calls` +
          (r.warnings.length ? `\n! ${r.warnings.join('\n! ')}` : ''),
      })
      onScanned?.()
    } catch (e) {
      setToast({ msg: `Scan failed: ${e.message}`, error: true })
    } finally {
      setScanning(false)
    }
  }

  return { showFilters, setShowFilters, scanning, runScan, estCalls, setEstCalls }
}

export function ScanButtons({ showFilters, setShowFilters, scanning, runScan, estCalls }) {
  return (
    <>
      <button
        onClick={() => setShowFilters(!showFilters)}
        className="inline-flex items-center gap-[7px] h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink"
      >
        <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round">
          <line x1="21" y1="6" x2="14" y2="6" />
          <line x1="10" y1="6" x2="3" y2="6" />
          <line x1="21" y1="12" x2="12" y2="12" />
          <line x1="8" y1="12" x2="3" y2="12" />
          <line x1="21" y1="18" x2="16" y2="18" />
          <line x1="12" y1="18" x2="3" y2="18" />
          <circle cx="12" cy="6" r="2" />
          <circle cx="10" cy="12" r="2" />
          <circle cx="14" cy="18" r="2" />
        </svg>
        {showFilters ? '× Filters' : 'Filters'}{estCalls != null && ` (≈${estCalls})`}
      </button>
      <button
        onClick={runScan}
        disabled={scanning}
        className="inline-flex items-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold disabled:opacity-50"
      >
        {scanning ? 'Scanning…' : 'Run Scan'}
      </button>
    </>
  )
}

function Chip({ active, onClick, children, title }) {
  return (
    <button onClick={onClick} title={title}
      className={`inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-mono tracking-[0.8px] border transition-colors ${active
        ? 'border-accent/50 text-accent'
        : 'border-ink/22 text-ink-mute hover:border-ink/35'}`}>
      {children}
    </button>
  )
}

// onApplied(estimatedCalls) lets the parent refresh its ≈calls badge.
export function ScanFilters({ onApplied, onToast }) {
  const [cfg, setCfg] = useState(null)
  const [searches, setSearches] = useState([])
  const [activeId, setActiveId] = useState(null)
  const [custom, setCustom] = useState({ naics: '', state: '' })
  const [busy, setBusy] = useState(false)

  const loadSearches = () => apiGet('/saved-searches').then((d) => {
    setSearches(d.searches); setActiveId(d.active_id)
  })

  useEffect(() => {
    apiGet('/scan-config').then(setCfg).catch((e) => onToast({ msg: e.message, error: true }))
    loadSearches().catch(() => {})
  }, [])

  if (!cfg) return <Card className="p-4 text-ink-faint text-sm">Loading filters…</Card>

  const toggle = (field, value) => setCfg((c) => ({
    ...c,
    [field]: c[field].includes(value) ? c[field].filter((v) => v !== value) : [...c[field], value],
  }))
  const setField = (field) => (e) => setCfg((c) => ({ ...c, [field]: e.target.value }))
  const csv = (field) => (e) => setCfg((c) => ({
    ...c, [field]: e.target.value.split(',').map((s) => s.trim()).filter(Boolean),
  }))

  const estCalls = estimate(cfg)
  const quotaTone = estCalls > 9 ? 'text-danger-ink' : estCalls > 6 ? 'text-accent' : 'text-ink'
  const activeName = searches.find((s) => s.id === activeId)?.name

  const payload = () => ({
    ...cfg,
    min_award: cfg.min_award === '' ? null : Number(cfg.min_award),
    max_award: cfg.max_award === '' ? null : Number(cfg.max_award),
    posted_days_back: Number(cfg.posted_days_back),
    min_response_days: Number(cfg.min_response_days),
    estimated_calls: undefined,
  })

  // Apply current editor filters to the working config (used by next scan).
  const apply = async () => {
    setBusy(true)
    try {
      const saved = await apiPut('/scan-config', payload())
      setCfg(saved); setActiveId(null)
      onApplied?.(saved.estimated_calls)
      onToast({ msg: 'Filters applied to next scan' })
    } catch (e) { onToast({ msg: e.message, error: true }) } finally { setBusy(false) }
  }

  const loadSearch = async (id) => {
    if (!id) return
    setBusy(true)
    try {
      const c = await apiPost(`/saved-searches/${id}/activate`)
      setCfg(c); setActiveId(c.active_id)
      onApplied?.(c.estimated_calls)
      onToast({ msg: `Loaded “${searches.find((s) => s.id === id)?.name}” — next scan uses it` })
    } catch (e) { onToast({ msg: e.message, error: true }) } finally { setBusy(false) }
  }

  const saveAsNew = async () => {
    const name = window.prompt('Name this saved search:')
    if (!name?.trim()) return
    setBusy(true)
    try {
      const s = await apiPost('/saved-searches', { name: name.trim(), config: payload() })
      await loadSearches()
      await loadSearch(s.id)
      onToast({ msg: `Saved “${s.name}”` })
    } catch (e) { onToast({ msg: e.message, error: true }) } finally { setBusy(false) }
  }

  const updateActive = async () => {
    if (!activeId) return
    setBusy(true)
    try {
      const s = await apiPut(`/saved-searches/${activeId}`, { config: payload() })
      await loadSearches()
      onApplied?.(s.estimated_calls)
      onToast({ msg: `Updated “${s.name}”` })
    } catch (e) { onToast({ msg: e.message, error: true }) } finally { setBusy(false) }
  }

  const renameActive = async () => {
    if (!activeId) return
    const name = window.prompt('Rename saved search:', activeName)
    if (!name?.trim() || name.trim() === activeName) return
    try {
      await apiPut(`/saved-searches/${activeId}`, { name: name.trim() })
      await loadSearches()
      onToast({ msg: `Renamed to “${name.trim()}”` })
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }

  const deleteActive = async () => {
    if (!activeId || !window.confirm(`Delete saved search “${activeName}”?`)) return
    try {
      await apiDelete(`/saved-searches/${activeId}`)
      setActiveId(null)
      await loadSearches()
      onToast({ msg: 'Saved search deleted' })
    } catch (e) { onToast({ msg: e.message, error: true }) }
  }

  return (
    <Card className="p-4 space-y-4">
      {/* Saved-search bar */}
      <div className="flex flex-wrap items-center gap-2 pb-3 border-b border-ink/8">
        <span className="text-[11px] uppercase tracking-wider text-ink-dim">Saved searches</span>
        <select value={activeId || ''} onChange={(e) => loadSearch(Number(e.target.value) || null)}
          className="bg-paper border border-ink/22 rounded px-2 py-1 text-xs text-ink-mute min-w-44">
          <option value="">{searches.length ? 'Load a saved search…' : 'No saved searches yet'}</option>
          {searches.map((s) => <option key={s.id} value={s.id}>{s.name} (≈{s.estimated_calls})</option>)}
        </select>
        <button onClick={saveAsNew} disabled={busy}
          className="px-2 py-1 rounded-full text-xs border border-ink/22 text-ink disabled:opacity-40">+ Save as new</button>
        {activeId && (
          <>
            <button onClick={updateActive} disabled={busy}
              className="px-2 py-1 rounded-full text-xs border border-ink/16 text-ink-dim">Update “{activeName}”</button>
            <button onClick={renameActive} className="px-2 py-1 rounded-full text-xs border border-ink/16 text-ink-dim">Rename</button>
            <button onClick={deleteActive} className="px-2 py-1 rounded-full text-xs border border-danger/45 text-ink-dim hover:text-danger-ink">Delete</button>
          </>
        )}
        <span className="ml-auto text-xs text-ink-faint">
          {activeId ? <span className="text-ink-mute">● {activeName}</span> : <span className="text-ink-ghost">○ unsaved working filters</span>}
        </span>
      </div>

      <div className="flex items-center justify-between">
        <h2 className="text-[11px] font-semibold tracking-[1.8px] text-ink-dim uppercase">Scan filters</h2>
        <span className={`text-xs font-semibold font-mono ${quotaTone}`} title="NAICS × notice types × states. Each pursued opportunity adds 1 more call for clause/flag classification. Personal key = 10/day total.">
          ≈ {estCalls} API calls per scan
        </span>
      </div>

      <div>
        <div className="text-[11px] uppercase tracking-wider text-ink-dim mb-1.5">NAICS codes</div>
        <div className="flex flex-wrap gap-1.5">
          {NAICS_PRESETS.map(([code, label]) => (
            <Chip key={code} active={cfg.naics_codes.includes(code)} onClick={() => toggle('naics_codes', code)} title={label}>
              {code} {label}
            </Chip>
          ))}
          {cfg.naics_codes.filter((n) => !NAICS_PRESETS.some(([c]) => c === n)).map((n) => (
            <Chip key={n} active onClick={() => toggle('naics_codes', n)} title="custom — click to remove">{n} ✕</Chip>
          ))}
          <input
            value={custom.naics}
            onChange={(e) => setCustom({ ...custom, naics: e.target.value })}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && /^\d{6}$/.test(custom.naics)) {
                toggle('naics_codes', custom.naics); setCustom({ ...custom, naics: '' })
              }
            }}
            placeholder="+ custom, Enter"
            className="w-28 bg-paper border border-ink/16 rounded px-2 py-1 text-[11px] font-mono text-ink-mute focus:border-ink/35 outline-none"
          />
        </div>
      </div>

      <div className="grid md:grid-cols-3 gap-4">
        <div>
          <div className="text-[11px] uppercase tracking-wider text-ink-dim mb-1.5">States (PoP)</div>
          <div className="flex flex-wrap gap-1.5">
            {STATE_PRESETS.map((s) => (
              <Chip key={s} active={cfg.states.includes(s)} onClick={() => toggle('states', s)}>{s}</Chip>
            ))}
            {cfg.states.filter((s) => !STATE_PRESETS.includes(s)).map((s) => (
              <Chip key={s} active onClick={() => toggle('states', s)}>{s} ✕</Chip>
            ))}
            <input
              value={custom.state}
              onChange={(e) => setCustom({ ...custom, state: e.target.value.toUpperCase() })}
              onKeyDown={(e) => {
                if (e.key === 'Enter' && /^[A-Z]{2}$/.test(custom.state)) {
                  toggle('states', custom.state); setCustom({ ...custom, state: '' })
                }
              }}
              placeholder="+ ST"
              className="w-12 bg-paper border border-ink/16 rounded px-1.5 py-1 text-[11px] font-mono text-ink-mute focus:border-ink/35 outline-none"
            />
          </div>
          <div className="text-[10px] text-ink-faint mt-1">None selected = nationwide</div>
        </div>
        <div>
          <div className="text-[11px] uppercase tracking-wider text-ink-dim mb-1.5">Set-aside</div>
          <select value={cfg.set_aside} onChange={setField('set_aside')}
            className="w-full bg-paper border border-ink/22 rounded px-2 py-1.5 text-xs text-ink-mute">
            {SET_ASIDES.map(([v, label]) => <option key={v} value={v}>{label}</option>)}
          </select>
          <div className="text-[11px] uppercase tracking-wider text-ink-dim mb-1.5 mt-3">Notice types</div>
          <div className="flex gap-1.5">
            <Chip active={cfg.notice_types.includes('o')} onClick={() => toggle('notice_types', 'o')}>Solicitation</Chip>
            <Chip active={cfg.notice_types.includes('k')} onClick={() => toggle('notice_types', 'k')}>Combined Synopsis</Chip>
          </div>
        </div>
        <div className="grid grid-cols-2 gap-2">
          {[['posted_days_back', 'Posted within (days)'], ['min_response_days', 'Min days to respond'],
            ['min_award', 'Min $ (if shown)'], ['max_award', 'Max $ (if shown)']].map(([f, label]) => (
            <label key={f} className="text-[11px] text-ink-faint">
              {label}
              <input type="number" value={cfg[f] ?? ''} onChange={setField(f)}
                className="mt-0.5 w-full bg-paper border border-ink/22 rounded px-2 py-1 text-xs font-mono text-ink-mute focus:border-ink/35 outline-none" />
            </label>
          ))}
        </div>
      </div>

      <div className="grid md:grid-cols-3 gap-3">
        <label className="text-[11px] text-ink-faint">
          Title must contain one of (comma-sep)
          <input defaultValue={cfg.include_keywords.join(', ')} key={`inc-${activeId}`} onBlur={csv('include_keywords')}
            placeholder="e.g. janitorial, custodial"
            className="mt-0.5 w-full bg-paper border border-ink/22 rounded px-2 py-1.5 text-xs text-ink-mute focus:border-ink/35 outline-none" />
        </label>
        <label className="text-[11px] text-ink-faint">
          Exclude if title contains (comma-sep)
          <input defaultValue={cfg.exclude_keywords.join(', ')} key={`exc-${activeId}`} onBlur={csv('exclude_keywords')}
            placeholder="e.g. construction, snow removal"
            className="mt-0.5 w-full bg-paper border border-ink/22 rounded px-2 py-1.5 text-xs text-ink-mute focus:border-ink/35 outline-none" />
        </label>
        <label className="text-[11px] text-ink-faint">
          Agency contains
          <input defaultValue={cfg.agency_contains} key={`ag-${activeId}`} onBlur={setField('agency_contains')}
            placeholder="e.g. forest service"
            className="mt-0.5 w-full bg-paper border border-ink/22 rounded px-2 py-1.5 text-xs text-ink-mute focus:border-ink/35 outline-none" />
        </label>
      </div>

      <div className="flex items-center justify-between pt-1 border-t border-ink/8">
        <span className="text-[11px] text-ink-faint">Keyword/agency/$ filters are free (applied after fetch). NAICS, states, set-aside and notice types change the API queries.</span>
        <button onClick={apply} disabled={busy || !cfg.naics_codes.length || !cfg.notice_types.length}
          className="inline-flex items-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold disabled:opacity-40">
          Apply to next scan
        </button>
      </div>
    </Card>
  )
}
