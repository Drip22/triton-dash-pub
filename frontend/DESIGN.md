# Triton "Monochrome Ledger" — Page-Restyle Cheat Sheet

Warm ink on near-black. Hairline rules, not boxed cards. Geist for UI, Geist Mono
for every number/date/code. A single amber accent, reserved for urgency. This is
the foundation; you are restyling one page on top of it. Do NOT edit `index.css`,
`App.jsx`, `components/NotificationBell.jsx`, or `components.jsx` — they are done.

## Tokens (Tailwind v4 @theme, defined in `index.css`)

Use them as Tailwind classes. Hairlines are `border-ink` + an opacity modifier.

| Token          | Class prefix        | Hex / use |
|----------------|---------------------|-----------|
| Page bg        | `bg-paper`          | `#0A0A09` |
| Panel/well/card| `bg-panel`          | `#0F0F0E` — grouping wells, pipeline cards |
| Primary ink    | `text-ink`          | `#ECEAE4` — titles, active values |
| Muted ink      | `text-ink-mute`     | `#B7B4AC` — chip text, secondary |
| Dim ink        | `text-ink-dim`      | `#8F8C84` — labels, agency lines, most numerals |
| Faint ink      | `text-ink-faint`    | `#6E6B64` — captions, mono timestamps, "+N more" |
| Ghost ink      | `text-ink-ghost`    | `#55524B` — empty-state text, decorative star icons |
| Zero-state     | `text-ink-zero`     | `#403E38` — a stat numeral that is 0 |
| Accent (amber) | `text-accent` / `bg-accent` | `#E8B33C` — URGENCY ONLY |
| On-amber text  | `text-accent-ink`   | `#171102` — near-black text on filled amber |
| Danger tint    | `border-danger` / `text-danger-ink` | `#C4574A` / `#D98A7F` — site-visit/RSVP warnings |
| UI font        | `font-sans`         | Geist (default on body) |
| Mono font      | `font-mono`         | Geist Mono — **all** numbers/dates/money/NAICS/solicitation#/counts |

### Hairline alphas (memorize these four)
- `border-ink/8`  — row dividers (list rows)
- `border-ink/10` — card / panel borders, header rule
- `border-ink/16` — section rules (under section labels), quiet chips
- `border-ink/22` — pill button borders, outline chips

## Page layout
`<main>` has NO padding/max-width — each page owns its shell. Match the specs:
page padding is `px-11` (44px); page title block `pt-[42px]` (Dashboard) / `pt-[34px]`
(Pipeline). Title = `text-[34px] font-[350] tracking-[-0.5px]` (Dashboard) or
`text-[30px]` (Pipeline). Subtitle/meta = `text-[11.5px] font-mono text-ink-dim`.

## Recipes

**Section label** (10–11px uppercase, letterspaced, dim, over a .16 rule):
```jsx
<div className="flex items-baseline justify-between border-b border-ink/16 pb-3">
  <span className="text-[11px] font-semibold tracking-[1.8px] text-ink-dim">DEADLINES — NEXT 14 DAYS</span>
  <span className="text-[10.5px] font-mono text-ink-faint">12 of 21 shown</span>
</div>
```

**List row** (hairline divider, mono for the number column):
```jsx
<div className="flex items-center gap-[18px] py-[11px] border-b border-ink/8">
  <div className="flex-1 min-w-0">
    <div className="text-[15px] font-[450] truncate">{title}</div>
    <div className="mt-[3px] text-[10px] tracking-[0.5px] text-ink-faint truncate">{agency}</div>
  </div>
  <div className="flex items-baseline gap-[9px] whitespace-nowrap">
    <span className="text-[13px] font-semibold text-accent">3d</span>{/* accent only when urgent */}
    <span className="text-[11.5px] font-mono text-ink-dim">Jul 6, 5:00 PM</span>
  </div>
</div>
```

**Pill buttons** (radius 99px = `rounded-full`, height 36px):
```jsx
// secondary — 1px ink/.22 outline, transparent
<button className="inline-flex items-center gap-[7px] h-9 px-[17px] rounded-full border border-ink/22 text-[12.5px] font-medium text-ink">…</button>
// primary — filled ink, near-black text
<button className="inline-flex items-center h-9 px-5 rounded-full bg-ink text-paper text-[12.5px] font-semibold">Run Scan</button>
```
Small card-action pills (pipeline): `px-3 py-[5px] text-[11px]`. Active/next stage =
filled `bg-ink text-paper`; back/other = outline `border-ink/16 text-ink-dim`.

**Chips** — prefer the shared components in `components.jsx` (`TierBadge`, `DocsBadge`,
`InstrumentBadge`, `SiteVisitChip`, `TimerChip`, `Countdown`, `AwardBadge`,
`OutcomeBadge`, `FlagChips`). If you need a one-off chip, the base is:
`inline-flex items-center px-2 py-0.5 rounded-full text-[10px] font-mono tracking-[0.8px] border border-ink/22 text-ink-mute`.

**Grade badge** (pipeline card, e.g. "A · 85"): mono outline pill, border alpha by tier —
`border-ink/35` for A, `border-ink/20` for B: `text-[10px] font-semibold font-mono px-[7px] py-0.5 rounded-full border`.

**Card** (grouping well): use `<Card>` from `components.jsx` (`bg-panel border-ink/10 rounded-[10px]`),
inner padding `p-[14px_16px]` on pipeline cards.

**Alert banner** (Dashboard bid-timer, urgent): filled amber block —
`bg-accent text-accent-ink rounded-[10px] px-5 py-3.5`, with the amber-on-dark inverse
for the sub-text (`text-accent-ink/72`).

**Danger box** (site-visit RSVP passed): red-tinted hairline —
`px-2.5 py-1.5 rounded-md border border-danger/45 text-danger-ink text-[9.5px]`
(already handled by `<SiteVisitChip>`).

## Color semantics (replace ALL old cyan/zinc/emerald/violet/sky)
- No status rainbow. Amber = urgency only (deadlines <5d, expired timers, award posted).
- won = filled ink pill; lost = red-tinted hairline; pending/DQ/neutral = quiet outline.
- Old `bg-zinc-*`/`text-zinc-*` → paper/panel/ink scale. `cyan` → ink (or accent if urgent).

## Icons
Inline SVG line icons ONLY — Lucide-style paths, `stroke="currentColor"`,
`fill="none"`, `strokeWidth` 1.8–2. Reuse the exact paths in the spec HTML files
(`triton-redesign-refs/spec-hydrated-*.html`): bell, lightning/zap, sliders,
search, chevron, star, chevron-left/right. NEVER emoji.

## Density
- **Dashboard** — airy. Generous vertical rhythm (`pt-[42px]`, big `gap`s, 52px stat numerals).
- **Work surfaces** (Pipeline / Bids / Subs / Calendar / BidWorkspace) — dense.
  Tighter cards, smaller type (13.5px card titles, 9.5–11px chips), `gap-[12px]` columns.
