import { NavLink, Route, Routes } from 'react-router-dom'
import NotificationBell from './components/NotificationBell'
import Dashboard from './pages/Dashboard'
import Pipeline from './pages/Pipeline'
import BidWorkspace from './pages/BidWorkspace'
import Subs from './pages/Subs'
import Bids from './pages/Bids'
import Calendar from './pages/Calendar'

// Nav item: uppercase 11px letterspaced. Active = full-height ink underline
// (border-bottom on the item, pulled onto the header's own bottom rule via -mb-px).
const navCls = ({ isActive }) =>
  `flex items-center h-full text-[11px] tracking-[1.6px] transition-colors border-b -mb-px ${
    isActive
      ? 'font-semibold text-ink border-ink'
      : 'font-medium text-ink-dim border-transparent hover:text-ink-mute'
  }`

export default function App() {
  return (
    <div className="min-h-screen bg-paper text-ink">
      <header className="sticky top-0 z-40 bg-paper/95 backdrop-blur border-b border-ink/10">
        <div className="h-16 px-11 flex items-center gap-[30px]">
          <div className="flex items-center gap-[9px]">
            <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="#ECEAE4" strokeWidth="2" aria-hidden="true">
              <path d="M12 2 L20.5 7 V17 L12 22 L3.5 17 V7 Z" />
            </svg>
            <span className="font-bold text-[14px] tracking-[2.5px]">TRITON</span>
            <span className="text-[9.5px] tracking-[1.8px] font-medium text-ink-faint">OPS PLATFORM</span>
          </div>
          <nav className="flex gap-[26px] self-stretch items-stretch">
            <NavLink to="/" end className={navCls}>DASHBOARD</NavLink>
            <NavLink to="/pipeline" className={navCls}>PIPELINE</NavLink>
            <NavLink to="/bids" className={navCls}>BIDS</NavLink>
            <NavLink to="/subs" className={navCls}>SUBS</NavLink>
            <NavLink to="/calendar" className={navCls}>CALENDAR</NavLink>
          </nav>
          <div className="flex-1" />
          <NotificationBell />
        </div>
      </header>
      <main>
        <Routes>
          <Route path="/" element={<Dashboard />} />
          <Route path="/pipeline" element={<Pipeline />} />
          <Route path="/bid/:noticeId" element={<BidWorkspace />} />
          <Route path="/subs" element={<Subs />} />
          <Route path="/bids" element={<Bids />} />
          <Route path="/calendar" element={<Calendar />} />
        </Routes>
      </main>
    </div>
  )
}
