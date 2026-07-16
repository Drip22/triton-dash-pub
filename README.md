# Triton Platform

Local-first dashboard for running a federal-contracting (govcon) brokerage:
scan SAM.gov for opportunities, triage them through a kanban pipeline, work up
bids (SOW parsing, comparable-award pricing, subcontractor sourcing), and track
submitted bids through award with automated amendment/award watching and
Discord alerts. Single user, no auth, no cloud, no docker.

Built end-to-end with [Claude Code](https://claude.com/claude-code) as the
development environment, including multi-agent parallel builds (git-worktree
lanes) and an adversarially-verified multi-agent audit.

## Stack

- **Backend:** Python 3 + FastAPI + SQLite (`triton.db`), port **8200**
- **Frontend:** React 19 + Vite + Tailwind v4, dev server on 5173 with `/api` proxied to 8200
- **External APIs:** SAM.gov Opportunities v2 (key required, quota-limited),
  USAspending `spending_by_award` (free, no auth), FPDS public ATOM feed (free),
  Claude API / Claude subscription OAuth (SOW parsing + doc picking),
  Google Places API (subcontractor finder)

## Features

- **Dashboard** — stage counts, deadline list, sub funnel, one-click scan
- **Pipeline** — kanban: new → triage → bid → drafting → submitted (+ won/lost/dq),
  set-aside tier detection (FAR 52.219-14), red-flag chips (Davis-Bacon, bonds,
  site visits, wage determinations, CMMC), star/pin, inline DQ with reason
- **Bid workspace** — triage checklist with auto-fill from parsed docs, one-button
  full workup (fetch docs → AI doc-picker → SOW parse → triage auto-fill →
  gate on disqualifiers → comparable awards → sub search), pricing calculator
  with margin math, document preview (PDF/DOCX/XLSX inline)
- **Comps engine** — USAspending comparable-award search with scope-term
  extraction, fit-ranked scoring, annualization, and outlier trimming
- **Sub CRM** — subcontractor roster + AI candidate finder (Google Places),
  SAM entity enrichment, exclusion screening, outreach tracking
- **Award watch** — daily poll of SAM + FPDS backstop for award notices on
  submitted bids, bid-validity expiry timers, Discord notifications
- **Autonomy** — launchd daily job: scan → amendment (SF30) watch → award poll
  → DQ retention cleanup, all with Discord alerts

## Setup

```bash
git clone <this repo> && cd triton-dash-pub

# backend
python3 -m venv venv
venv/bin/pip install -r requirements.txt
cp .env.example .env   # add your SAM_API_KEY (and optional Claude/Places keys)

# frontend
cd frontend && npm install && cd ..
```

Edit `backend/config.yaml` with the NAICS codes and filters you want to scan.

## Run

```bash
./run.sh
# UI:  http://localhost:5173
# API: http://localhost:8200/api/dashboard
```

## Tests

```bash
venv/bin/python -m backend.test_offline   # offline suite, no API keys needed
```

## Daily automation (macOS, optional)

`run_daily.sh` runs scan → amendment watch → award poll → DQ cleanup. Schedule
it via launchd with `deploy/com.triton.opsdash.daily.plist` (edit paths first).
On macOS 14+ launchd cannot read TCC-protected folders through `/bin/bash`;
compile the tiny launcher in `deploy/triton_runner.c` and grant it Full Disk
Access instead (instructions in the file header).
