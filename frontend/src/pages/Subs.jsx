import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiGet, apiPatch, apiPost, apiDelete, fmtMoney } from '../api'
import { Card, Toast } from '../components'

const STATUSES = ['identified', 'contacted', 'engaged', 'active']
// Monochrome status ladder: quiet outline for early stages, filled ink for "active"
// (spec dc-tpl 440 / 445 — no rainbow, just a single ink chip that gets bolder).
const STATUS_STYLE = {
  identified: 'border-ink/16 text-ink-dim bg-transparent',
  contacted: 'border-ink/20 text-ink-mute bg-transparent',
  engaged: 'border-ink/38 text-ink bg-transparent',
  active: 'border-ink bg-ink text-paper',
}

// Refresh/enrich icon (spec dc-tpl 421-423 — same path used for "Enrich all from SAM").
function EnrichIcon() {
  return (
    <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
      <path d="M21 12a9 9 0 1 1-2.64-6.36" />
      <path d="M21 3v6h-6" />
    </svg>
  )
}

// The 10-item responsible-broker vetting checklist
const VETTING_ITEMS = [
  ['identity_w9', 'Identity verified + W-9 on file'],
  ['state_license', 'State license verified'],
  ['coi', 'COI + additional-insured endorsements'],
  ['e_verify', 'E-Verify MOU confirmed'],
  ['sca_readiness', 'SCA readiness (WD rates acknowledged)'],
  ['size_self_cert', 'Size self-certification (small under contract NAICS)'],
  ['references', 'References (3) collected'],
  ['capacity', 'Capacity confirmed (crew, equipment, job size range)'],
  ['exclusions', 'Exclusions check (SAM.gov)'],
  ['signed_msa', 'Signed Master Subcontractor Agreement'],
]

function SubRow({ sub, onUpdate, onEnrich, onDelete, selected, onToggleSelect }) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const [draft, setDraft] = useState({ company: sub.company, naics: sub.naics || '' })
  const vetted = VETTING_ITEMS.filter(([k]) => sub.vetting?.[k]).length

  const patch = (body) => onUpdate(sub.id, body)
  const today = () => new Date().toISOString().slice(0, 10)
  const sam = sub.docs?.sam

  const startEdit = (e) => {
    e.stopPropagation()
    setDraft({ company: sub.company, naics: sub.naics || '' })
    setEditing(true)
  }
  const saveEdit = () => {
    const body = {}
    const company = draft.company.trim()
    const naics = draft.naics.trim()
    if (company && company !== sub.company) body.company = company
    if (naics !== (sub.naics || '')) body.naics = naics
    if (Object.keys(body).length) patch(body)
    setEditing(false)
  }
  const onEditKey = (e) => {
    if (e.key === 'Enter') saveEdit()
    if (e.key === 'Escape') setEditing(false)
  }

  return (
    <>
      <tr className={`border-t border-ink/8 hover:bg-ink/[0.03] cursor-pointer ${selected ? 'bg-ink/[0.06]' : ''}`} onClick={() => setOpen(!open)}>
        <td className="px-3 py-2 whitespace-nowrap" onClick={(e) => e.stopPropagation()}>
          <span className="inline-flex items-center gap-1.5">
            <input type="checkbox" checked={selected} onChange={() => onToggleSelect(sub.id)} className="accent-ink align-middle w-[14px] h-[14px] rounded-[4px] [color-scheme:dark]" />
            {editing ? (
              <>
                <button onClick={saveEdit} title="Save" className="text-ink hover:text-ink-mute text-sm">✓</button>
                <button onClick={() => setEditing(false)} title="Cancel" className="text-ink-faint hover:text-danger-ink text-sm">✕</button>
              </>
            ) : (
              <button onClick={startEdit} title="Edit this sub (name + NAICS)" className="text-ink-ghost hover:text-ink-dim text-xs">✎</button>
            )}
          </span>
        </td>
        <td className="px-3 py-2">
          <span className={`inline-flex items-center px-[10px] py-[3px] rounded-full text-[10px] font-semibold tracking-[0.6px] border capitalize ${STATUS_STYLE[sub.status]}`}>{sub.status}</span>
        </td>
        <td className="px-3 py-2 text-[13.5px] font-[500] text-ink" onClick={(e) => editing && e.stopPropagation()}>
          {editing ? (
            <input
              value={draft.company}
              autoFocus
              onClick={(e) => e.stopPropagation()}
              onChange={(e) => setDraft({ ...draft, company: e.target.value })}
              onKeyDown={onEditKey}
              className="w-full bg-panel border border-ink/35 rounded-[6px] px-1.5 py-0.5 text-[13.5px] text-ink outline-none"
            />
          ) : sub.company}
        </td>
        <td className="px-3 py-2 text-[11.5px] font-mono text-ink-mute" onClick={(e) => editing && e.stopPropagation()}>
          {editing ? (
            <input
              value={draft.naics}
              onClick={(e) => e.stopPropagation()}
              onChange={(e) => setDraft({ ...draft, naics: e.target.value })}
              onKeyDown={onEditKey}
              placeholder="561720, 561730"
              className="w-full bg-panel border border-ink/35 rounded-[6px] px-1.5 py-0.5 text-[11.5px] font-mono text-ink outline-none"
            />
          ) : (sub.naics || '—')}
        </td>
        <td className="px-3 py-2 text-[12px] text-ink-mute leading-[1.45]">{sub.location || '—'}</td>
        <td className={`px-3 py-2 text-[12px] ${sub.awards_3yr != null ? 'font-mono text-ink-mute' : 'text-ink-ghost'}`}>{sub.awards_3yr != null ? `${sub.awards_3yr} / ${fmtMoney(sub.awards_value_3yr)}` : '—'}</td>
        <td className="px-3 py-2 text-[11.5px] font-mono text-ink-mute">{vetted}/10</td>
        <td className="px-3 py-2 text-[11px] font-mono">{sub.sse_verified ? <span className="text-ink">SSE ✓ {sub.sse_verified_date || ''}</span> : <span className="text-ink-ghost">SSE —</span>}</td>
        <td className="px-3 py-2 text-ink-ghost text-xs">{open ? '▾' : '›'}</td>
      </tr>
      {open && (
        <tr className="border-t border-ink/8 bg-panel">
          <td colSpan={9} className="px-4 py-4">
            <div className="grid md:grid-cols-3 gap-5">
              {/* Vetting checklist */}
              <div>
                <h3 className="text-[11px] font-semibold uppercase tracking-[1.4px] text-ink-dim mb-2">Vetting checklist</h3>
                <ul className="space-y-1.5">
                  {VETTING_ITEMS.map(([key, label]) => (
                    <li key={key} className="flex items-start gap-2 text-[13px]">
                      <input
                        type="checkbox"
                        checked={!!sub.vetting?.[key]}
                        onChange={(e) => patch({ vetting: { [key]: e.target.checked } })}
                        className="mt-0.5 accent-ink [color-scheme:dark]"
                      />
                      <span className="text-ink-mute">{label}</span>
                      {key === 'coi' && (
                        <input
                          type="date" value={sub.coi_expiry || ''}
                          onChange={(e) => patch({ coi_expiry: e.target.value })}
                          onClick={(e) => e.stopPropagation()}
                          title="COI expiry"
                          className="ml-auto bg-panel border border-ink/16 rounded-[6px] px-1 text-[11px] font-mono text-ink-mute [color-scheme:dark]"
                        />
                      )}
                      {key === 'exclusions' && (
                        <button
                          onClick={(e) => { e.stopPropagation(); patch({ exclusions_checked_date: today(), vetting: { exclusions: true } }) }}
                          className="ml-auto px-1.5 py-0.5 rounded-full border border-ink/16 text-[11px] text-ink-mute whitespace-nowrap"
                          title={sub.exclusions_checked_date ? `Last checked ${sub.exclusions_checked_date}` : 'Never checked'}
                        >
                          {sub.exclusions_checked_date ? `✓ ${sub.exclusions_checked_date}` : 'mark checked today'}
                        </button>
                      )}
                    </li>
                  ))}
                </ul>
              </div>

              {/* Identity / SSE */}
              <div className="space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="text-[11px] font-semibold uppercase tracking-[1.4px] text-ink-dim">Entity</h3>
                  <button
                    onClick={(e) => { e.stopPropagation(); onEnrich(sub.id) }}
                    className="inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full border border-ink/22 text-[11px] text-ink hover:border-ink/40"
                    title="Pull UEI, CAGE, location, POC + exclusion status from SAM.gov"
                  ><EnrichIcon />Enrich from SAM</button>
                </div>
                {sam && (
                  <div className={`text-[11px] rounded-md px-2 py-1.5 border ${sam.excluded ? 'border-danger/45 text-danger-ink' : 'border-ink/16 text-ink-dim'}`}>
                    {sam.excluded && <span className="font-bold text-danger-ink">ON EXCLUSIONS LIST · </span>}
                    SAM: {sam.registration_status} · expires {sam.registration_expires} · {sam.registered_naics?.length || 0} NAICS registered
                    {sam.matched_name && <span className="text-ink-faint"> · matched “{sam.matched_name}”</span>}
                  </div>
                )}
                <div className="grid grid-cols-2 gap-2">
                  {[['uei', 'UEI'], ['cage', 'CAGE'], ['poc_name', 'POC'], ['email', 'Email'], ['phone', 'Phone'], ['location', 'Location (city, county)'], ['state', 'State (2-letter)']].map(([f, label]) => (
                    <label key={f} className="text-[11px] text-ink-dim">
                      {label}
                      <input
                        defaultValue={sub[f] || ''}
                        onBlur={(e) => e.target.value !== (sub[f] || '') && patch({ [f]: e.target.value })}
                        className="mt-0.5 w-full bg-panel border border-ink/16 rounded-[6px] px-1.5 py-1 text-[12px] text-ink focus:border-ink/35 outline-none"
                      />
                    </label>
                  ))}
                </div>
                <div className="flex items-center gap-2 text-[13px]">
                  <input
                    type="checkbox" checked={sub.sse_verified}
                    onChange={(e) => patch({ sse_verified: e.target.checked, sse_verified_date: e.target.checked ? today() : sub.sse_verified_date })}
                    className="accent-ink [color-scheme:dark]"
                  />
                  <span className="text-ink-mute">SSE verified (similarly situated)</span>
                  <input
                    type="date" value={sub.sse_verified_date || ''}
                    onChange={(e) => patch({ sse_verified_date: e.target.value })}
                    className="bg-panel border border-ink/16 rounded-[6px] px-1 text-[11px] font-mono text-ink-mute [color-scheme:dark]"
                  />
                </div>
              </div>

              {/* Status ladder + contracts + notes */}
              <div className="space-y-3">
                <div>
                  <h3 className="text-[11px] font-semibold uppercase tracking-[1.4px] text-ink-dim mb-1">On contracts ({sub.contracts?.length || 0})</h3>
                  {(!sub.contracts || sub.contracts.length === 0)
                    ? <p className="text-[12px] text-ink-faint">Not linked to any contract yet. Link from a bid's Team box.</p>
                    : (
                      <ul className="space-y-1">
                        {sub.contracts.map((c) => (
                          <li key={c.notice_id} className="text-[12px]">
                            <Link to={`/bid/${c.notice_id}`} onClick={(e) => e.stopPropagation()} className="text-ink hover:text-ink-mute">{c.title || '(untitled)'}</Link>
                            <span className="text-ink-faint uppercase text-[10px] ml-1 font-mono">{c.stage}{c.role ? ` · ${c.role}` : ''}</span>
                          </li>
                        ))}
                      </ul>
                    )}
                </div>
                <h3 className="text-[11px] font-semibold uppercase tracking-[1.4px] text-ink-dim">Status ladder</h3>
                <div className="flex gap-1.5">
                  {STATUSES.map((s) => (
                    <button
                      key={s}
                      onClick={() => patch({ status: s })}
                      className={`px-2 py-1 rounded-full text-[11px] font-medium border capitalize ${sub.status === s ? STATUS_STYLE[s] : 'bg-transparent text-ink-faint border-ink/16 hover:border-ink/30 hover:text-ink-dim'}`}
                    >{s}</button>
                  ))}
                </div>
                <h3 className="text-[11px] font-semibold uppercase tracking-[1.4px] text-ink-dim">Notes</h3>
                <textarea
                  defaultValue={sub.notes || ''}
                  onBlur={(e) => e.target.value !== (sub.notes || '') && patch({ notes: e.target.value })}
                  rows={5}
                  className="w-full bg-panel border border-ink/16 rounded-[8px] px-2 py-1.5 text-[13px] text-ink focus:border-ink/35 outline-none resize-y"
                />
                <button
                  onClick={(e) => { e.stopPropagation(); onDelete(sub.id, sub.company) }}
                  className="text-[11px] px-2 py-1 rounded-full border border-ink/16 text-ink-dim hover:text-danger-ink hover:border-danger/45"
                >✕ Delete this sub</button>
              </div>
            </div>
          </td>
        </tr>
      )}
    </>
  )
}

export default function Subs() {
  const [subs, setSubs] = useState([])
  const [filter, setFilter] = useState('')
  const [toast, setToast] = useState(null)
  const [adding, setAdding] = useState(false)
  const [enriching, setEnriching] = useState(false)
  const [newSub, setNewSub] = useState({ company: '', naics: '' })
  const [selected, setSelected] = useState(new Set())

  const load = () => apiGet('/subs').then(setSubs).catch((e) => setToast({ msg: e.message, error: true }))
  useEffect(() => { load() }, [])

  const toggleSelect = (id) => setSelected((prev) => {
    const next = new Set(prev)
    next.has(id) ? next.delete(id) : next.add(id)
    return next
  })
  const clearSelection = () => setSelected(new Set())

  const onUpdate = async (id, body) => {
    try {
      const updated = await apiPatch(`/subs/${id}`, body)
      setSubs((prev) => prev.map((s) => (s.id === id ? updated : s)))
    } catch (e) {
      setToast({ msg: e.message, error: true })
    }
  }

  const enrichOne = async (id) => {
    try {
      const res = await apiPost(`/subs/${id}/enrich`)
      if (res.result === 'found') {
        setSubs((prev) => prev.map((s) => (s.id === id ? res.sub : s)))
        setToast(res.excluded
          ? { msg: 'This sub is on the SAM exclusions list', error: true }
          : { msg: 'Enriched from SAM' })
      } else {
        setToast({ msg: `SAM lookup: ${res.result.replace('_', ' ')} — fill manually or add UEI`, error: true })
      }
    } catch (e) {
      setToast({ msg: e.message, error: true })
    }
  }

  const enrichAll = async () => {
    setEnriching(true)
    try {
      const s = await apiPost('/subs/enrich-all')
      const parts = [`${s.enriched} enriched`]
      if (s.not_found.length) parts.push(`${s.not_found.length} not found`)
      if (s.ambiguous.length) parts.push(`${s.ambiguous.length} ambiguous`)
      if (s.excluded.length) parts.push(`${s.excluded.length} EXCLUDED`)
      if (s.quota_hit) parts.push('quota hit — rerun tomorrow to finish')
      setToast({ msg: parts.join(' · '), error: s.excluded.length > 0 || s.quota_hit })
      load()
    } catch (e) {
      setToast({ msg: e.message, error: true })
    } finally {
      setEnriching(false)
    }
  }

  const addSub = async () => {
    if (!newSub.company.trim()) return
    try {
      await apiPost('/subs', newSub)
      setNewSub({ company: '', naics: '' })
      setAdding(false)
      load()
    } catch (e) {
      setToast({ msg: e.message, error: true })
    }
  }

  const deleteOne = async (id, name) => {
    if (!window.confirm(`Delete “${name}”? This can't be undone.`)) return
    try {
      await apiDelete(`/subs/${id}`)
      setSelected((prev) => { const n = new Set(prev); n.delete(id); return n })
      setToast({ msg: `Deleted “${name}”` })
      load()
    } catch (e) {
      setToast({ msg: e.message, error: true })
    }
  }

  const bulkStatus = async (status) => {
    if (!status || selected.size === 0) return
    try {
      const r = await apiPost('/subs/bulk', { ids: [...selected], action: 'status', status })
      setToast({ msg: `Set ${r.affected} sub${r.affected === 1 ? '' : 's'} → ${status}` })
      clearSelection()
      load()
    } catch (e) {
      setToast({ msg: e.message, error: true })
    }
  }

  const bulkDelete = async () => {
    if (selected.size === 0) return
    if (!window.confirm(`Delete ${selected.size} selected sub${selected.size === 1 ? '' : 's'}? This can't be undone.`)) return
    try {
      const r = await apiPost('/subs/bulk', { ids: [...selected], action: 'delete' })
      setToast({ msg: `Deleted ${r.affected} sub${r.affected === 1 ? '' : 's'}` })
      clearSelection()
      load()
    } catch (e) {
      setToast({ msg: e.message, error: true })
    }
  }

  const shown = filter ? subs.filter((s) => s.status === filter) : subs
  const allShownSelected = shown.length > 0 && shown.every((s) => selected.has(s.id))
  const toggleSelectAll = () => setSelected((prev) => {
    if (allShownSelected) {
      const n = new Set(prev); shown.forEach((s) => n.delete(s.id)); return n
    }
    const n = new Set(prev); shown.forEach((s) => n.add(s.id)); return n
  })

  const pillCls = 'inline-flex items-center gap-2 h-9 px-4 rounded-full border border-ink/14 text-[12px] text-ink-dim bg-transparent'

  return (
    <div className="px-11 pb-12">
      <div className="pt-[34px] flex items-end justify-between">
        <h1 className="text-[30px] font-[350] tracking-[-0.5px] leading-none text-ink">
          Subcontractors <span className="text-[16px] text-ink-faint">({subs.length})</span>
        </h1>
        <div className="flex gap-[10px]">
          <span className="relative inline-flex">
            <select value={filter} onChange={(e) => setFilter(e.target.value)}
              className={`${pillCls} appearance-none pr-8 outline-none cursor-pointer hover:border-ink/30 focus:border-ink/35`}>
              <option value="">All statuses</option>
              {STATUSES.map((s) => <option key={s} value={s}>{s}</option>)}
            </select>
            <span className="pointer-events-none absolute right-[14px] top-1/2 -translate-y-1/2 text-[9px] text-ink-dim">▾</span>
          </span>
          <button onClick={enrichAll} disabled={enriching}
            className="inline-flex items-center gap-[7px] h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink disabled:opacity-50"
            title="Pull UEI, CAGE, location, POC + exclusion status from SAM.gov for all subs without a UEI">
            <EnrichIcon />{enriching ? 'Enriching…' : 'Enrich all from SAM'}
          </button>
          <button onClick={() => setAdding(!adding)}
            className="inline-flex items-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold">
            + Add sub
          </button>
        </div>
      </div>

      {adding && (
        <Card className="mt-6 p-[14px_16px] flex gap-2 items-end">
          <label className="text-[11px] text-ink-dim flex-1">Company
            <input value={newSub.company} onChange={(e) => setNewSub({ ...newSub, company: e.target.value })}
              className="mt-1 w-full bg-panel border border-ink/16 rounded-[8px] px-2.5 py-1.5 text-[13px] text-ink placeholder-ink-faint focus:border-ink/35 outline-none" />
          </label>
          <label className="text-[11px] text-ink-dim w-40">NAICS (comma list)
            <input value={newSub.naics} onChange={(e) => setNewSub({ ...newSub, naics: e.target.value })}
              className="mt-1 w-full bg-panel border border-ink/16 rounded-[8px] px-2.5 py-1.5 text-[13px] font-mono text-ink placeholder-ink-faint focus:border-ink/35 outline-none" />
          </label>
          <button onClick={addSub}
            className="inline-flex items-center justify-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold">Save</button>
        </Card>
      )}

      {selected.size > 0 && (
        <Card className="mt-6 p-[10px_14px] flex flex-wrap items-center gap-2">
          <span className="text-[13px] text-ink font-semibold">{selected.size} selected</span>
          <span className="text-[11px] text-ink-faint">· set status:</span>
          {STATUSES.map((s) => (
            <button key={s} onClick={() => bulkStatus(s)}
              className={`px-[10px] py-[3px] rounded-full text-[10px] font-semibold tracking-[0.6px] border capitalize ${STATUS_STYLE[s]}`}>{s}</button>
          ))}
          <button onClick={bulkDelete} className="ml-2 px-[11px] py-[5px] rounded-full text-[10.5px] font-medium border border-danger/50 text-danger-ink">✕ Delete selected</button>
          <button onClick={clearSelection} className="ml-auto px-4 py-[5px] rounded-full text-[10.5px] font-medium border border-ink/16 text-ink-dim">Clear</button>
        </Card>
      )}

      <div className="mt-6 bg-panel border border-ink/10 rounded-[12px] overflow-hidden">
        <table className="w-full">
          <thead>
            <tr className="text-left text-[9.5px] font-semibold uppercase tracking-[1.4px] text-ink-faint">
              <th className="px-3 py-[13px]"><input type="checkbox" checked={allShownSelected} onChange={toggleSelectAll} className="accent-ink align-middle w-[14px] h-[14px] rounded-[4px] [color-scheme:dark]" title="Select all shown" /></th>
              <th className="px-3 py-[13px]">Status</th>
              <th className="px-3 py-[13px]">Company</th>
              <th className="px-3 py-[13px]">NAICS</th>
              <th className="px-3 py-[13px]">Location</th>
              <th className="px-3 py-[13px]">Awards / 3yr</th>
              <th className="px-3 py-[13px]">Vetting</th>
              <th className="px-3 py-[13px]">SSE</th>
              <th className="px-3 py-[13px]"></th>
            </tr>
          </thead>
          <tbody>
            {shown.map((s) => (
              <SubRow key={s.id} sub={s} onUpdate={onUpdate} onEnrich={enrichOne}
                onDelete={deleteOne} selected={selected.has(s.id)} onToggleSelect={toggleSelect} />
            ))}
          </tbody>
        </table>
      </div>
      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}
