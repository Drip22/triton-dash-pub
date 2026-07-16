import { useEffect, useState } from 'react'
import { Link } from 'react-router-dom'
import { apiGet, fmtDateTime } from '../api'
import { Countdown, Toast } from '../components'

function weekKey(dateStr) {
  const d = new Date(dateStr)
  if (isNaN(d)) return 'Unscheduled'
  // Monday of that week
  const monday = new Date(d)
  monday.setDate(d.getDate() - ((d.getDay() + 6) % 7))
  return monday.toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' })
}

export default function Calendar() {
  const [items, setItems] = useState(null)
  const [toast, setToast] = useState(null)

  useEffect(() => {
    apiGet('/calendar').then(setItems).catch((e) => setToast({ msg: e.message, error: true }))
  }, [])

  if (!items) return <div className="px-11 pt-11 text-ink-faint text-sm">Loading…</div>

  const groups = items.reduce((acc, it) => {
    const k = weekKey(it.deadline)
    ;(acc[k] = acc[k] || []).push(it)
    return acc
  }, {})

  return (
    <div className="px-11 pb-14">
      <div className="pt-[34px]">
        <div className="text-[30px] font-[350] tracking-[-0.5px] leading-none">Deadline Calendar</div>
        <p className="mt-3 max-w-[820px] text-[12.5px] leading-[1.65] text-ink-dim">
          Active pursuits (triage / bid / drafting) plus submitted-bid expiry timers (
          <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="#8F8C84" strokeWidth="2" strokeLinecap="round" className="inline-block align-[-1.5px]">
            <circle cx="12" cy="13" r="8" />
            <path d="M12 9v4l2.5 2.5" />
            <path d="M5 3 2 6" />
            <path d="m22 6-3-3" />
          </svg>{' '}
          sub price-hold &amp; offer validity). Submit-by = deadline − 24h ("late is late" — submit a day early).
        </p>
      </div>

      {items.length === 0 && (
        <p className="mt-8 text-ink-ghost text-sm">No active pursuits with deadlines. Move opportunities into triage from the Pipeline.</p>
      )}

      <div className="mt-[30px] max-w-[960px]">
        {Object.entries(groups).map(([week, group]) => (
          <div key={week} className="mt-7 first:mt-0">
            <div className="text-[10px] font-semibold tracking-[2px] text-ink-faint pb-[10px] border-b border-ink/16 uppercase">Week of {week}</div>
            {group.map((it) => (
              <div key={`${it.kind}-${it.timer_key || ''}-${it.notice_id}`} className="flex items-center gap-[18px] py-[14px] border-b border-ink/8">
                <div className="flex-1 min-w-0">
                  {it.kind === 'bid_expiry' ? (
                    <div className="flex items-center gap-2 text-[15px] font-[450]">
                      <svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="#8F8C84" strokeWidth="2" strokeLinecap="round" className="shrink-0">
                        <circle cx="12" cy="13" r="8" />
                        <path d="M12 9v4l2.5 2.5" />
                        <path d="M5 3 2 6" />
                        <path d="m22 6-3-3" />
                      </svg>
                      <Link to="/bids" className="hover:text-ink-mute truncate">{it.title}</Link>
                    </div>
                  ) : (
                    <Link to={`/bid/${it.notice_id}`} className="text-[15px] font-[450] hover:text-ink-mute truncate block">{it.title}</Link>
                  )}
                  <div className="mt-1 flex items-center gap-2 text-[10px] tracking-[0.5px] text-ink-faint">
                    <span className="truncate">{it.agency}</span>
                    {it.kind === 'bid_expiry' ? (
                      <span className="shrink-0 text-[8.5px] font-semibold tracking-[1px] font-mono px-[7px] py-[1.5px] rounded-full border border-ink/20 text-ink-dim">BID TIMER</span>
                    ) : (
                      <span className="uppercase">{it.stage}</span>
                    )}
                  </div>
                </div>
                <div className="text-right shrink-0 whitespace-nowrap">
                  {it.kind === 'bid_expiry' ? (
                    <div className="text-[12px] font-mono text-ink-mute">
                      {fmtDateTime(it.deadline)}{' '}
                      <span className={`font-semibold ${it.status === 'expired' ? 'text-danger-ink' : it.status === 'warn' ? 'text-accent' : 'text-ink-dim'}`}>
                        {it.status === 'expired' ? 'expired' : `${it.days_left}d left`}
                      </span>
                    </div>
                  ) : (
                    <>
                      <div className="text-[12px] font-mono text-ink-mute">
                        due {fmtDateTime(it.deadline)} <Countdown deadline={it.deadline} />
                      </div>
                      <div className="mt-[3px] text-[11px] font-mono text-accent">submit by {fmtDateTime(it.submit_by)}</div>
                    </>
                  )}
                </div>
              </div>
            ))}
          </div>
        ))}
      </div>

      <Toast toast={toast} onClose={() => setToast(null)} />
    </div>
  )
}
